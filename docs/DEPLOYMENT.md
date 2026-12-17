# Deployment

Two setups are covered: a Windows dev machine, and a manual Unraid install that you run yourself.
Everything is configured through one `.env` file next to `docker-compose.yml`; every variable is
documented in `.env.example`.

Mapper is a **LAN-only** tool. Never port-forward it, never publish it on `0.0.0.0`, never put it
behind a tunnel. See [Security notes](#security-notes).

---

## 1. Windows development machine

### Prerequisites

| Tool | Notes |
|---|---|
| Docker Desktop (WSL2 backend) | Only needed for running the container. Check: `docker compose version` |
| [uv](https://docs.astral.sh/uv/) | Manages Python and the virtualenv. Check: `uv --version` |
| Python 3.12 | Installed by uv on demand: `uv python install 3.12` |
| git | |

### Set up

```powershell
git clone <repo-url> mapper
cd mapper
copy .env.example .env          # then edit .env, see below
uv sync                         # creates .venv with the locked dependencies (dev included)
uv run playwright install chromium   # browser for local scraping and the e2e tests
```

Minimum `.env` for local use:

```
APP_USER=you
APP_PASSWORD=<at least 12 characters, not a placeholder>
LAN_BIND_IP=127.0.0.1
APP_PORT=8080
```

`DISCORD_WEBHOOK_URL` may stay empty: notifications are then only written to the log.

### Run locally (no Docker)

```powershell
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8080
```

Open <http://127.0.0.1:8080>, log in with `APP_USER` / `APP_PASSWORD`. Data goes to `./data`
(`DATA_DIR`). A CAPTCHA opens a normal Chromium window on your desktop instead of the noVNC view.

### Run in Docker

```powershell
bash scripts/build.sh          # Git Bash: prints the version, then docker compose up -d --build
docker compose ps              # STATUS should become "healthy" within ~30 s
docker compose logs -f app
docker compose down
```

If port 8080 is taken by another project, set `APP_PORT=8081` in `.env` (or per command:
`$env:APP_PORT=8081; bash scripts/build.sh`). The app is then at <http://127.0.0.1:8081>.

The container is hardened: non-root, read-only root filesystem, all capabilities dropped,
`no-new-privileges`. Only `./data` (mounted at `/app/data`) and an in-memory `/tmp` are writable.

---

## 2. Unraid (manual, step by step)

You do all of this yourself; nothing here needs anyone else to have access to the server.
Placeholders: `<SERVER_IP>` is the server's LAN IP (e.g. `192.168.1.10`).

### Install from the published image (no source, no build)

The recommended way. One folder holds everything: a compose file, `.env` and the data. No clone,
no `mapper-src`, no build. Every release tag (`vX.Y.Z`) publishes
`ghcr.io/gediminasnarbutas/mapper:X.Y.Z` (also `:X.Y` and `:latest` for stable releases; amd64 and
arm64) with a signed build-provenance attestation and an SBOM. The package must be public (the
owner sets that once); no login is needed to pull.

```bash
mkdir -p /mnt/user/appdata/mapper && cd /mnt/user/appdata/mapper
BASE=https://raw.githubusercontent.com/GediminasNarbutas/mapper/master
curl -fsSLo docker-compose.yml "$BASE/docker-compose.release.yml"
curl -fsSLo .env "$BASE/.env.example"
chmod 600 .env
nano .env        # APP_USER, APP_PASSWORD (12+ characters), LAN_BIND_IP, PUBLIC_BASE_URL, ...
mkdir data && chown 99:100 data && chmod 700 data   # nobody:users, matches PUID/PGID (create it
                                                      # yourself, or Docker makes it root-owned)
docker compose up -d
```

For a pinned version set `MAPPER_VERSION=1.0.0` in `.env` (default `latest`). The folder then
contains `docker-compose.yml`, `.env`, `data/` (database, browser profiles, thumbnails, logs) and
optionally `secrets/`; `DATA_PATH` and `SECRETS_DIR` default to `./data` and `./secrets` next to
the compose file, so nothing else needs setting. `docker-compose.release.yml` is the repository's
`docker-compose.yml` with only the image source swapped (a test keeps them identical), so the
hardening and resource limits are the same.

Verify (below, 2.6) and update with:

```bash
cd /mnt/user/appdata/mapper
docker compose pull && docker compose up -d     # not during a scrape: it recreates the container
```

The version shows in the side panel as usual. Verify an image:
`gh attestation verify oci://ghcr.io/gediminasnarbutas/mapper:X.Y.Z --owner GediminasNarbutas`.
In the Unraid Compose Manager, create a stack and point its compose file at
`/mnt/user/appdata/mapper/docker-compose.yml`; the rest of this chapter (2.1 to 2.9) describes the
build-from-source route and the settings that apply to both (`.env` values, secrets files, CAPTCHA).

### Build from source instead (2.1 to 2.9)

Only needed if you want to run unreleased code or change it.

### 2.1 Install Compose Manager

Unraid web UI -> **Apps** -> search "Compose Manager" (plugin by dcflachs) -> **Install**.
Afterwards a "Compose" section appears at the bottom of the **Docker** tab.

### 2.2 Get the code onto the server

Pick one. The code folder is separate from the data folder: the code can be deleted and re-cloned
without losing anything.

**Option A: git clone over HTTPS with a token** (best for updates)

In the Unraid terminal (or SSH):

```bash
mkdir -p /mnt/user/appdata/mapper-src
cd /mnt/user/appdata
git clone https://<user>:<personal-access-token>@github.com/<owner>/mapper.git mapper-src
cd mapper-src
git checkout feat/v1        # or master once merged
git remote set-url origin https://github.com/<owner>/mapper.git   # drop the token from .git/config
```

Use a read-only (fine-grained, "Contents: read") token. Later `git pull` will ask for the token
again, or store it with `git config credential.helper store`, which saves it in plain text in
`~/.git-credentials` (on Unraid `/root` lives in RAM and is wiped at reboot, so you will be asked
again after reboots).

**Option B: copy the folder over SMB** (no git on the server needed)

1. On the Windows machine, make a copy of the repo **without** `.env`, `data/` and `.venv/`
   (a `git archive` is the easiest way:
   `git archive --format=zip -o mapper.zip HEAD`, then unzip it).
2. In Explorer open `\\<SERVER_IP>\appdata`, create the folder `mapper-src`, and copy the files in.
3. Updating later means copying the changed files again (or the whole folder) and rebuilding.

### 2.3 Create the data folder

```bash
mkdir -p /mnt/user/appdata/mapper
chown 99:100 /mnt/user/appdata/mapper     # nobody:users, matches PUID/PGID below
chmod 700 /mnt/user/appdata/mapper
```

This folder holds the database, browser profiles (cookies!), thumbnails and logs. See
[Data folder permissions](#data-folder-permissions-and-umask).

### 2.4 Create `.env`

```bash
cd /mnt/user/appdata/mapper-src
cp .env.example .env
nano .env
chmod 600 .env
```

Values to set:

```
APP_USER=you
APP_PASSWORD=<long random password, 12+ characters>   # or use the secrets-file variant below
LAN_BIND_IP=<SERVER_IP>
APP_PORT=8080                        # pick another one if Unraid or another container uses 8080
PUBLIC_BASE_URL=http://<SERVER_IP>:8080     # the URL you type in the browser; used in Discord links
DISCORD_WEBHOOK_URL=<same webhook as Settings -> Notifications -> Discord in Unraid>
# ALLOWED_HOSTS=mapper.lan           # only if you reach it by a DNS name; see Troubleshooting
DATA_PATH=/mnt/user/appdata/mapper
PUID=99
PGID=100
TZ=Europe/Vilnius
```

`LAN_BIND_IP` makes Docker publish the port on that single address only. `PUBLIC_BASE_URL` must
use the same port as `APP_PORT`.

#### Secrets-file variant (recommended)

Why: variables passed via `env_file` end up in the app process's initial environment, which
`/proc/<pid>/environ` exposes to any process of the same uid, and Chromium (which loads hostile
web pages) runs as that same uid. Removing them from `os.environ` afterwards does **not** change
`/proc/<pid>/environ` (verified in this project), so the app does that anyway but the real fix is
to never put the secrets in the container environment:

```bash
mkdir -p /mnt/user/appdata/mapper-secrets
cd /mnt/user/appdata/mapper-secrets
printf '%s' '<the password>'    > app_password
printf '%s' '<the webhook url>' > discord_webhook_url
chown 99:100 . app_password discord_webhook_url   # the folder too, or uid 99 can't enter it
chmod 400 app_password discord_webhook_url
chmod 500 .
```

If the app then says `APP_PASSWORD_FILE ... cannot be read`, check the owner (`ls -ln`), not the
mode: never "fix" it with `chmod 755`/`777`, which would make the secrets readable to everyone.

Then in `.env`, **delete** the `APP_PASSWORD=` and `DISCORD_WEBHOOK_URL=` lines and add:

```
SECRETS_DIR=/mnt/user/appdata/mapper-secrets
APP_PASSWORD_FILE=/run/secrets/app_password
DISCORD_WEBHOOK_URL_FILE=/run/secrets/discord_webhook_url
```

`docker-compose.yml` mounts `SECRETS_DIR` read-only at `/run/secrets`. If both a plain variable
and its `_FILE` variant are set, the file wins. Trailing newlines in the file are ignored. The
files are readable only by uid 99, and the process is the only thing that reads them; they are
not visible in `docker inspect`, `docker history` or `/proc/<pid>/environ`.

Limit of this protection: a compromised Chromium renderer running as the same uid could still
open a path it knows. It protects against environment scraping, not against a full container
compromise; the LAN-only exposure and the read-only container remain the primary controls.

### 2.5 Start it

Either in the UI: **Docker** tab -> Compose -> **Add New Stack** -> name `mapper`, then open the
stack's gear icon -> **Edit Stack** -> **Compose File** and enter
`/mnt/user/appdata/mapper-src/docker-compose.yml` as the project directory
(Compose Manager versions differ; if in doubt use SSH), then **Compose Up**. The button records
the version too, as long as the folder is a git checkout; only the image labels and the extra
`mapper:<version>` tag need `bash scripts/build.sh`.

Or over SSH, which is the most predictable:

```bash
cd /mnt/user/appdata/mapper-src
bash scripts/build.sh          # needs a git checkout to know the version
docker compose ps
```

The first build downloads the Playwright base image (~1.5 GB) and takes several minutes.

### 2.6 Verify

```bash
curl -s http://<SERVER_IP>:8080/health                                  # {"status":"ok"}
curl -s -o /dev/null -w '%{http_code}\n' http://<SERVER_IP>:8080/       # 401 without a login
docker compose ps                                                        # healthy
```

Then open `http://<SERVER_IP>:8080/` in a browser on the LAN, log in, and you should see the map
with the search polygon of the default region (Kaunas on a new install).

### 2.7 First scrape

Click **Scrape now** in the UI (or wait for the daily 04:00 run). Watch progress in the status
panel, or `docker compose logs -f app`. A full first run is slow by design: 3 s + jitter between
page loads per site, up to `SCRAPE_MAX_PAGES` result pages per search and `SCRAPE_MAX_DETAILS`
detail pages per site. Detail pages are fetched only for listings that still lack coordinates, so
the map gets more precise over the first few days.

Removal tracking needs a complete crawl: when a search hits `SCRAPE_MAX_PAGES` the run is marked
incomplete and no listing of that (source, region) is marked removed. For a big city raise its
own cap, e.g. `SCRAPE_MAX_PAGES_VILNIUS=60` (names: `SCRAPE_MAX_PAGES_` + the region key in
capitals; unset regions use `SCRAPE_MAX_PAGES`). Each extra page costs 3-6 s and one more request
to the site, so only raise it where you want removals tracked.

`SCRAPE_HEADED_SOURCES` (default `aruodas,skelbiu`) lists the bot-protected sources that are scraped
in a headed browser, on a private Xvfb inside the container. Their CAPTCHA clearance is bound to the
browser identity, so a headless run would never reuse a solve. Empty means none. In dev, those sources open visible Chromium windows during runs, and a Linux dev box without DISPLAY will fail them.

`SCRAPE_UNAUTOMATED_SOURCES` (default `aruodas`) lists sources whose Chromium is started as a plain
process, without Playwright's automation flags, and attached to over CDP on 127.0.0.1 (a random free
port, never exposed). aruodas.lt rejects every Playwright-launched browser, even headed. These
sources are always headed too, for both scraping and the CAPTCHA solve window. Empty means none.

For a quick trial first, in `.env` set `SOURCES=domoplius,kampas,capital`, `SCRAPE_MAX_PAGES=1`,
`SCRAPE_MAX_DETAILS=2`, run `docker compose up -d`, scrape, and remove those lines afterwards.

### 2.8 The CAPTCHA flow (aruodas.lt and skelbiu.lt will likely need it)

aruodas.lt (PerimeterX) and skelbiu.lt (Cloudflare) usually challenge an automated headless
browser. The app never tries to defeat this; a human solves it once and the browser profile keeps
the result for a while.

1. A run reaches a challenged site. The site is marked blocked in the status panel and a Discord
   message arrives with the link `PUBLIC_BASE_URL/captcha/<site>#t=<secret>`. Other sites keep going.
2. Open that link, also on a phone: **no password is asked**. The secret after `#t=` is random,
   valid only while that solve is waiting, and dies on Done, Cancel, timeout or end of the run. It
   sits in the URL fragment, which browsers never send, so it is in no server or proxy log (it does
   stay in Discord's message history and the browser history; both are useless once the solve
   ends). The same link is on the status panel's "Solve CAPTCHA" buttons (desktop, logged in). The
   page shows the live browser window through noVNC (touch works).
3. Solve the challenge in the view (click, drag, whatever it asks for). Wait for the real listing
   page to appear.
4. Click **Done**. The run resumes that site in the same browser context. If nobody clicks within
   `CAPTCHA_TIMEOUT_MIN` (30), the site is skipped for this run.

Expect to repeat this whenever the cookie expires (for these two sites, probably every run or
every few days). To pre-solve at a time of your choosing: **Scrape now** with
`SOURCES=aruodas` (or skelbiu) in `.env`.

### 2.9 Updating

```bash
cd /mnt/user/appdata/mapper-src
git pull
bash scripts/build.sh          # prints "Building mapper <version>" and, at the end, what is running
docker image prune -f        # drop the superseded image layers
```

The version (git describe, commit, build time) is shown in `docker compose logs app | grep
event=startup` and in the UI under **Scrape now**; it is not on `/health`. Any build from a git
checkout records it, including a plain `docker compose up -d --build`. `bash scripts/build.sh`
also sets the image labels and the extra tag `mapper:<version>` (`docker images mapper`; compose
itself runs `mapper:local`). An SMB copy without `.git` builds as `unknown` (and logs a warning).
The running app reads the version from a file inside the image, so `.env` cannot change it.
Because the version comes from `.git`, `up -d --build` recreates the container after any git change
(even a bare `git fetch`), so do not run it while a scrape is going.

(SMB install: copy the new files over the old ones, then the last two commands.) Database
migrations run automatically at startup. Check `docker compose ps` and `/health` afterwards.

### 2.10 Backup and restore

Everything stateful is in `DATA_PATH` (`/mnt/user/appdata/mapper`): `mapper.db` (+ WAL files),
`browser/<site>/` (profiles), `thumbnails/`, `logs/`. Unraid's appdata backup plugin covers it if
it is enabled for this folder.

Manual backup (stop the container first so the SQLite WAL is checkpointed and consistent):

```bash
cd /mnt/user/appdata/mapper-src
docker compose stop
tar -czf /mnt/user/backups/mapper-$(date +%F).tar.gz -C /mnt/user/appdata mapper
docker compose start
```

Restore:

```bash
docker compose down
rm -rf /mnt/user/appdata/mapper
tar -xzf /mnt/user/backups/mapper-YYYY-MM-DD.tar.gz -C /mnt/user/appdata
chown -R 99:100 /mnt/user/appdata/mapper
docker compose up -d
```

The browser profiles contain **cookies** (including solved-challenge cookies). Treat backups like
passwords: keep them off shared folders. Thumbnails can be skipped from a backup; they are
re-downloaded. You can also back up only the database and let the profiles be rebuilt (you would
solve CAPTCHAs again).

### 2.10b Resource limits

`docker-compose.yml` caps the container so a stuck browser cannot take all RAM/CPU of the server.
A run keeps one Chromium open at a time (a site's browser is closed after its last job).

| Variable (`.env`) | Default | Meaning |
|---|---|---|
| `MEM_LIMIT` | `2g` | Memory cap; swap is capped to the same value (no extra swap) |
| `CPU_LIMIT` | `2.0` | CPU cores in total |
| `PIDS_LIMIT` | `2048` | Maximum processes + threads (the cgroup counts every thread; Chromium alone runs a few hundred). Too low shows as `Resource temporarily unavailable` or `pthread_create` in `data/browser/<site>.chromium.log`; check `cat /sys/fs/cgroup/pids.current` inside the container |

Raise them in `.env` (for example `MEM_LIMIT=3g`) and run `docker compose up -d`. Too little memory
shows as Chromium crashing ("Target crashed", "Target closed") or the container restarting with
`OOMKilled=true` / exit code 137 in `docker inspect mapper-app-1`. The app itself runs one uvicorn
worker (no `--workers`), so more CPU cores mostly help Chromium.

### 2.10c Behind a reverse proxy (nginx, Nginx Proxy Manager)

Optional, for opening the app by a LAN name such as `mapper.lan` through nginx. The app keeps its
own password and its own checks, so the proxy must pass requests through unchanged:

| Setting | Why |
|---|---|
| `proxy_set_header Host $host;` (NPM: *Advanced* tab) | The app compares the browser's `Origin` with `Host` on every save. nginx's default `Host` is the upstream `ip:port`, so every save would fail with `403 Cross-origin request rejected` |
| The name in `ALLOWED_HOSTS` (or as the host of `PUBLIC_BASE_URL`) | With the line above, `Host` is the name, so the name (not the IP of nginx or the server) must be on the allow-list |
| No nginx password on this host (NPM: Access List *Publicly Accessible*) | An nginx login does not reach the app, which then asks again: the prompt keeps coming back. If you want both, enable *Pass Auth to Host* and use the app's credentials |
| `Authorization` header not cleared (no `proxy_set_header Authorization "";`) | Same endless prompt |
| WebSocket upgrade on (NPM: *Websockets Support*) | The CAPTCHA viewer (noVNC) is a WebSocket |
| Proxy on a LAN address | The app only accepts LAN client IPs; nginx's own address is the client it sees |

Keep the proxy LAN-only: no router port forwarding to it.

### 2.11 Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `port is already allocated` / `address already in use` | Another container uses that port on `LAN_BIND_IP`. Change `APP_PORT` (and `PUBLIC_BASE_URL`), `docker compose up -d`. |
| Container restarts, log says `unable to open database file` or `Permission denied` | `DATA_PATH` is not writable by `PUID:PGID`. `chown -R 99:100 /mnt/user/appdata/mapper`. |
| Chromium crashes ("Target closed", "out of memory") | `/dev/shm` too small; compose sets `shm_size: 1gb`. Check you did not remove it, and that the server has free RAM. |
| `docker compose ps` shows `unhealthy` | `docker compose logs app` for the startup error. Usual causes: password shorter than 12 characters, `APP_PASSWORD_FILE` not readable by uid 99, bad `PUBLIC_BASE_URL`. |
| Browser shows `400 Host not allowed` | You opened the app with a name/IP that is not on the allow-list. `LAN_BIND_IP`, `localhost` and the host of `PUBLIC_BASE_URL` are allowed automatically; add anything else (DNS name, second IP) to `ALLOWED_HOSTS` (no port) and restart. The log shows the refused name as `event=host_rejected host=...`; a wrong password shows as `event=login_failed`. |
| Login prompt keeps coming back through a reverse proxy, but `ip:port` works | The proxy asks for its own password or drops the `Authorization` header; see 2.10c. No `event=login_failed` in the log = the app never got a password. |
| `429 Too many failed logins` | 5 wrong passwords in 5 minutes lock the source IP for 5 minutes. Behind Docker NAT every LAN client may share one source IP, so one person's typos lock out everybody; wait it out. |
| `403 Forbidden` from a LAN machine | The app saw a non-LAN client IP (e.g. through a reverse proxy or VPN with a public range). Only 10/8, 172.16/12, 192.168/16, 127/8, 169.254/16, ::1, fc00::/7 and fe80::/10 are accepted. |
| aruodas fails with `Chromium exited before opening its debugging port` | The browser profile kept a stale Chromium lock (`data/browser/<site>/Singleton*`) from a killed Chromium or a previous container (every rebuild changes the hostname). The app now removes such stale locks before launching (log: `event=stale_profile_lock_removed`). If it still happens, another Chromium really uses the profile; stop it, or delete `data/browser/<site>/Singleton*` by hand. The error quotes Chromium's own last output lines (full log: `data/browser/<site>.chromium.log`). Never run two app instances on the same `data/` folder: the app cannot tell their locks from stale ones. |
| A source fails or is blocked and you need to see what the browser got | Every fetch logs one line: `docker compose logs app \| grep "event=fetch site=aruodas"` shows the requested and final URL, the status of the first response and of the final document (`status_first`/`status_final`), how many main-frame navigations happened, settle time, HTML size, page title, block reason and `outcome` (`ok`/`blocked`/`http_error`/`not_settled`/`error`). For every blocked or failed page (except routine 404/410 of delisted listings) a snapshot is saved in `DATA_PATH/debug/<site>/<UTC time>-<reason>.html`, with a `.json` sidecar (URLs, statuses, `navigations` count, `navigation_events` with timestamps, user agent, `navigator.webdriver`, exception) and a `.png` screenshot when possible. The error shown in the UI names the snapshot. The newest 20 per site are kept. They contain the site's page only (no cookies or headers), but stay inside `data/`. |
| `page has no results list` / `no #adsBlock` / `markup changed` (job `failed`) | The parser did not recognise the page: the site changed its layout, served a block page, or showed a "no results" page for a region with zero ads in a category (rinka's is handled; aruodas's may not be yet). The page is saved as `DATA_PATH/debug/<site>/<UTC time>-parse-error.html` with a `.json` sidecar (site, requested and final URL, error, region, time); the error in the UI ends with `snapshot debug/<site>/…html`, and the log has `event=parse_failed site= url= error= snapshot=`. Open the HTML in a browser (or grep it for the results container); a block page means the CAPTCHA flow, a "nothing found" notice means the parser needs to learn that page. The newest 20 per site are kept. |
| `page kept navigating for N s (… navigations: 403 /a -> 200 /b …)` | The page kept reloading or redirecting by itself for the whole settle budget (15 s, 8 reads after the page load), e.g. a challenge page in a reload loop. Earlier versions failed on this with `Page.content: Unable to retrieve content because the page is navigating`; now the app waits for the site's own redirects and judges the final document. If the last document was a 403/429/503 the source counts as blocked, so the CAPTCHA flow can open it. Otherwise, open the named snapshot (`.json` `navigation_events` lists each hop with its time). |
| CAPTCHA window fails with `could not attach to Chromium (2 attempts, 30 s limit each)` | Chromium started and answered on its DevTools HTTP port, but Playwright's CDP attach hung or failed twice (fresh process each time). Look for `event=cdp_connect_failed` in `docker compose logs app` (one line per attempt: `alive`, the open `targets`, the full Playwright `error`). The same evidence is in `DATA_PATH/debug/<site>/cdp/<UTC time>-cdp-connect-<attempt>.json` (port, attempt, Chromium version, target list from `/json/list`, alive/exit code, full error, Chromium argv) and the matching `.log` (Chromium's own output); the newest 20 are kept (in their own `cdp/` folder, so page snapshots never prune them). The error shown in the UI names that file. |
| No Discord message | `docker compose logs app \| grep notify`. With an empty webhook the log says so (`event=notify_skipped`). A wrong URL is logged as a failed post, without the URL. |
| Where are the logs? | `docker compose logs app` (stdout), and rotating files in `DATA_PATH/logs/` (5 x 1 MB). `LOG_LEVEL=DEBUG` in `.env` for more. |
| Map tiles are grey | Your browser cannot reach `tile.openstreetmap.org`. Tiles are fetched by the browser, not the server. |

---

## Data folder permissions and umask

The app runs with `umask 077`: everything it creates in `data/` (database, browser profiles,
thumbnails, logs) is readable only by its own uid, and `data/browser/` is created `0700` because
it contains cookies.

On Unraid the container uid is 99 (`nobody`), group 100 (`users`). Shares exported over SMB
normally present files as `nobody:users` with mode 0666/0777 to clients; because `appdata` is
usually not exported (or not exported writable), this is fine, but be aware:

- Files written by the app will **not** be group- or world-readable. SMB clients (and other
  containers running as other uids) can therefore not read them. For backups run as root on the
  server (the commands above do) this is no problem.
- If you export `appdata` over SMB, set the share to **Private** or **Secure** with your user
  only, or at least do not export the `mapper` folder.
- Unraid's "New Permissions" tool (Tools -> New Permissions) resets appdata to `nobody:users`
  with open modes (0666/0777). Do not run it on `appdata/mapper` (it would undo the 0700 on the
  profiles). The app re-applies `0700` on `data/browser/` at the next start.

## Security notes

- **LAN only.** Do not forward the port on your router, do not enable UPnP for it, do not expose
  it through Cloudflare/Tailscale funnel or any public tunnel. HTTP Basic auth over plain HTTP is
  adequate on a trusted LAN and not on the internet.
- **Change the password.** Use a long random password; the app refuses anything under 12
  characters or starting with `change-me`. Generate one with `openssl rand -base64 24`.
- **Use the secrets-file variant** (section 2.4) so the password and webhook are not in the
  container's environment.
- `.env` and the secrets folder: mode 600 / 400, never committed (`.env` is gitignored), never in
  a share.
- The container runs non-root with a read-only root filesystem, no capabilities and
  `no-new-privileges`. Chromium runs with `--no-sandbox` inside it, so the container is the
  isolation boundary: do not add `privileged`, host networking, the Docker socket or extra mounts.
  Why no Chromium sandbox: it needs unprivileged user namespaces. Checked on Docker 29: with the
  default seccomp profile `unshare -U` fails ("Operation not permitted") even though the kernel
  allows it; with `seccomp=unconfined` it works. Enabling it would therefore need a custom seccomp
  profile (Playwright publishes one) that allows `clone`/`unshare` with namespace flags, which is
  a larger attack-surface trade (it also exposes the kernel's userns code to the container) than
  the sandbox buys for a LAN-only, single-user tool. Decision: not enabled; the mitigations are
  the secrets-file variant, `umask 077`, the browser's allow-listed environment (it gets no
  secrets) and the read-only container.
- Xvfb and x11vnc listen on the container's localhost only and are reachable solely through the
  `/captcha/` page, whose API calls need the password or the per-solve secret link token.
- Browser profiles in `data/browser/` contain cookies. Keep that folder private.
- Base images are pinned by digest in `docker/Dockerfile`. To update: change the tag, run
  `docker buildx imagetools inspect <image>:<tag>`, paste the new `sha256:` digest.
