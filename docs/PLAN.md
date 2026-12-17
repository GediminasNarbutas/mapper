# Mapper — Execution Plan (v1)

> **Release candidate (M10, 2026-11-10).** All milestones M0-M10 are implemented on `feat/v1`; unit
> (621), e2e (19) and fixture checks are green, `pip-audit` is clean, the container checks and a
> clean end-to-end run in Docker passed. Not tagged `m10` yet (pending the final review gate).
> **Open user actions:** (1) deploy on Unraid by hand following `docs/DEPLOYMENT.md` (webhook,
> `PUBLIC_BASE_URL`, secrets files); (2) real CAPTCHA solve for aruodas.lt / skelbiu.lt and the
> first live scrape of those parsers (M8 item, `docs/TESTING.md` section 6); (3) refine the search
> polygon in the UI; (4) review, tag `m10` and merge `feat/v1` to master.

Guidelines and conventions: `CLAUDE.md` + `.claude/rules/*.md`. This file covers **what** and **in which order**.
Resume: follow "Resume procedure" in `.claude/rules/workflow.md`. Gate = commit + tag `mN` + push.

## Goal
A dockerized, LAN-only service that scrapes real estate **sale** listings (apartments, houses/cottages,
land plots) from 9 Lithuanian sites once a day. It keeps listings inside an editable polygon (per region;
a new install starts on Kaunas), stores them in SQLite with price history, and shows them on a
Leaflet map with hover cards, filters, clustering, list view and a status panel. Alerts go to Discord.

## Decisions log (confirmed with user, 2026-11-10)
| Topic | Decision |
|---|---|
| Sources | domoplius.lt, pajuriobustai.lt, kurortont.lt, capital.lt, ntpulsas.lt, skelbiu.lt, rinka.lt, kampas.lt, aruodas.lt |
| Listing types | Sale only: apartments, houses/cottages, land plots |
| Anti-bot | Polite scraping + manual CAPTCHA solve via noVNC (behind app auth, on demand) |
| Schedule | Daily (+ manual "Scrape now" button) |
| Stack | Python 3.12 + FastAPI + Playwright + SQLite + vanilla JS/Leaflet |
| History | Price history, removed-listing tracking, cross-site dedupe, local thumbnails |
| Geocoding | Site coords → Nominatim (cached) → settlement centroid (flagged approx) |
| Access | Port bound to LAN IP only + HTTP Basic auth |
| Notifications | Discord webhook (same URL Unraid uses), triggers: new listing in polygon, price drop, CAPTCHA needed, run failure |
| UI extras | Filters, marker clustering, list view, scrape status panel |
| Default polygon | Drafted by Claude (below), refined by user in UI |
| Models | Opus plan/review, Sonnet implement, Haiku chores |
| Git | Branch `feat/v1`, commit + tag per milestone, push at each gate |
| Tests | HTML fixtures (offline) + one live smoke test per source |
| Deployment | `bash scripts/build.sh` (= `docker compose up -d --build` plus the version) on Unraid (Compose Manager), data in `/mnt/user/appdata/mapper` |
| Local dev | uv-managed Python 3.12 venv |
| GateGuard | Kept enabled. Agents answer its fact prompts and retry |
| Permissions | Project allowlist in `.claude/settings.json` + auto mode |

## Palanga polygon seed (approximate — user refines in UI)
The app started as a Palanga-only tool, and its first polygon was the coastal strip from Nemirseta (south Palanga) to the Latvian border north of Šventoji, ~2 km inland,
slight margin over the beach. GeoJSON `[lon, lat]`:
```json
{"type":"Polygon","coordinates":[[
  [21.030,55.855],[21.036,55.920],[21.046,55.970],[21.056,56.020],[21.060,56.052],
  [21.115,56.052],[21.108,56.020],[21.100,55.970],[21.092,55.920],[21.092,55.855],
  [21.030,55.855]]]}
```

---

## M0 — Prerequisites & preparation (HUMAN gate, before autonomous run)
These need you. Claude verifies each one at the start of M1 and stops if any is missing.

- [x] **Docker Desktop** (WSL2 backend): engine 29.9.2, Compose v5.6.1. Per-user install at `%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin` (in user PATH; sessions started before the install need that folder prepended)
- [ ] Optional: `uv self update` (installed 0.5.9 is from Dec 2024; works, but newer is better)
- [x] Python 3.12 available to uv
- [x] Git remote reachable non-interactively (`git ls-remote origin` OK). `gh` CLI is **not** required.
- [x] `.env` created (gitignored) with `APP_USER`, generated `APP_PASSWORD`, `LAN_BIND_IP=127.0.0.1`, `APP_PORT`. `DISCORD_WEBHOOK_URL` is empty: you fill it in before M5 (until then notifications are only logged)
- [x] Unraid deployment is **manual, done by you**, following `docs/DEPLOYMENT.md` (M10). Claude doesn't need access to Unraid; Compose Manager readiness is checked by you at deploy time
- [x] Acknowledged by user: they're responsible for complying with each site's terms of use; the scraper is rate-limited and personal-use only
- [x] Run in auto mode from the repo root on branch `feat/v1`

**Gate:** user confirms all of the above → Claude creates branch `feat/v1`, commits these planning files, and tags `m0`.

## M1 — Skeleton, config, DB, security baseline
- [x] `pyproject.toml` via `uv init` (Python 3.12 pinned), approved deps only, dev: pytest, ruff
- [x] `.gitignore` (`.env`, `data/`, `.venv/`, `__pycache__/`, `*.db*`, `.pytest_cache/`, `.ruff_cache/`, `playwright-report/`), `.env.example`, `.dockerignore`
- [x] `app/settings.py` (env-based, validates `APP_PASSWORD` length, paths under `DATA_DIR`)
- [x] `app/db/connection.py` (WAL, foreign keys) + migration runner + `001_init.sql` (all tables from CLAUDE.md data model)
- [x] `app/main.py` + `api/health.py`; Basic-auth dependency; private-IP middleware; security headers/CSP; same-origin check for mutating routes
- [x] `docker/Dockerfile` (Playwright Python base, pinned; non-root; healthcheck), `docker-compose.yml` (LAN bind, volume, `shm_size`, `no-new-privileges`, `cap_drop`, PUID/PGID)
- [x] Tests: settings validation, auth (401 without creds, 200 with), IP filter, migrations idempotent
- **Acceptance:** `uv run pytest` green; `docker compose up -d --build` → `curl -u user:pass http://127.0.0.1:8080/health` → 200; without creds → 401
- **Review:** `ecc:security-reviewer` (auth, headers, compose exposure)

## M2 — Area polygon (storage, API, editable map)
- [x] `seed/default_area.geojson` (polygon above); loaded on first start if `areas` is empty
- [x] `core/geo.py`: polygon validation, point-in-polygon (ray casting), bbox
- [x] `api/area.py`: `GET /api/area` (current default), `PUT /api/area` (validate → new version, set default), `GET /api/area/history`, `POST /api/area/revert/{id}`
- [x] Vendor Leaflet, Leaflet-Geoman, Leaflet.markercluster into `app/web/static/vendor/` with `VERSIONS.md` (version + SHA-256)
- [x] `index.html`, `js/map.js`, `js/area.js`: show polygon; edit mode (add/move/remove vertices, draw new, merge into a single polygon); Save → PUT; Cancel → reload
- [x] Tests: geo unit tests, area API (validation errors, versioning, default switching)
- **Acceptance:** edit polygon in browser → reload → edited polygon persists; after container restart, still the default
- **Review:** `ecc:python-reviewer`; UI check with `ecc:browser-qa`

## M3 — Scraping framework + first source end-to-end (domoplius.lt)
- [x] `scraping/base.py`: `Source` protocol (`name`, `search_urls(area, types)`, `parse_list(html)`, `parse_detail(html)`), `RawListing` dataclass
- [x] `scraping/browser.py`: persistent context per site, rate limiter with jitter, block detection (status codes, challenge markers, empty page)
- [x] `scraping/geocode.py`: embedded coords → Nominatim (1 rps, cache) → centroid, precision flag
- [x] `scraping/runner.py`: run all enabled sources sequentially; upsert; price_history; removed detection (2 successful runs); thumbnail download; polygon flag; `runs`/`run_sources` log
- [x] `scheduler.py`: daily cron from `SCRAPE_CRON`; `POST /api/runs` "scrape now" (single-flight lock)
- [x] `sources/domoplius.py` + fixtures + parser tests (TDD) + live smoke test
- [x] `docs/adding-a-source.md` (the template every later source follows)
- **Acceptance:** fixture tests green; one live run stores ≥1 domoplius listing inside the polygon with coords, price and thumbnail; re-run doesn't create duplicates
- **Review:** `ecc:python-reviewer`, `ecc:code-reviewer`

## M4 — Map UI: markers, hover, filters, clustering, list, status
- [x] `api/listings.py`: `GET /api/listings` (in-polygon, filters: price min/max, type, area_m2 range, source, status new/price-dropped/removed), `GET /api/listings/{id}` with price history and dedupe group sources
- [x] `js/map.js`: clustered markers, color by type, distinct style for approx location / price drop / new
- [x] Hover tooltip: thumbnail, price, type, m²/ares, address; click → popup with link(s) to original listing(s) (opens new tab, `rel="noopener noreferrer"`)
- [x] `js/filters.js`, `js/list.js` (sortable table, synced with map selection), `js/status.js` (last run, per-site result, blocked sites with solve link)
- [x] "New since last visit" highlight (per-browser `localStorage` timestamp)
- [x] `api/runs.py`: `GET /api/runs/latest`, `GET /api/runs`
- **Acceptance:** with seeded test data (fixture-derived), hover shows card, link opens listing, filters and list stay in sync, scraped text is escaped (XSS fixture test)
- **Review:** `ecc:code-reviewer`; UI check with `ecc:browser-qa`

## M5 — Notifications + CAPTCHA manual-solve flow
- [x] `core/notify.py`: Discord webhook POST (httpx), batching (digest if >5 new listings), triggers: new-in-polygon, price drop, captcha-needed, run failure; no-op with a log line if the URL is unset
- [x] Container: Xvfb + x11vnc started on demand, bound to container localhost; no websockify, the app proxies WebSocket to VNC and serves the vendored noVNC 1.7.0 client
- [x] `api/captcha.py`: `GET /captcha/{site}` page embedding noVNC; WebSocket proxy `/captcha/ws` — **must check Basic auth + LAN IP + Origin itself**: the M1 `@app.middleware("http")` does NOT run for WebSocket scope; `POST /captcha/{site}/done` → runner resumes; timeout → skip
- [x] Runner integration: block → pause site, notify with link, continue other sites, resume on done
- [x] From M1 security review: `Host` header allow-list (`ALLOWED_HOSTS` setting: LAN_BIND_IP, localhost, optional names) against DNS rebinding; per-IP failed-auth backoff; compose `read_only: true` + `tmpfs` for /tmp and Chromium paths
- [x] Tests: notifier payloads (mock httpx), batching, captcha state machine
- **Acceptance:** simulated block (test source returning a challenge page) → Discord message received → noVNC page reachable only with auth → "Done" resumes
- **Review:** `ecc:security-reviewer` (WebSocket proxy, auth on WS upgrade)

## M6 — Sources batch A: local agencies
For each one: fixtures → parser tests → implementation → live smoke test → robots.txt note. Uses `docs/adding-a-source.md`.
- [x] pajuriobustai.lt (Estatik HTML; robots: only /wp-admin/ disallowed; detail page adds the address; no coordinates exist)
- [x] kurortont.lt (HTML cards, `/psl=N`; robots: no restrictions; sold cards skipped; no coordinates)
- [x] capital.lt (Palanga landing paths per type, `?page=N`; robots allow; detail page gives coordinates; thumbnails on capitalcrm.lt)
- [x] ntpulsas.lt (HTML cards, `/psl=N`; robots: /tmp/ and /admin/ only; no Palanga path exists, so the whole catalogue (~31 pages) is crawled and the polygon filter drops other towns)
- **Acceptance:** all fixture tests green; each source ≥1 live listing stored (or documented blocker)
- **Review:** `ecc:python-reviewer`

## M7 — Sources batch B: classifieds
- [x] skelbiu.lt: parser implemented in M8 from manually solved captures (see Blockers); production relies on the manual-solve flow when Cloudflare challenges
- [x] rinka.lt (city slug as a path prefix, `/palanga/<category path>?per_page=24`, since the site's 2026-12 rebuild ignores the `cities[]` filter; robots: no restrictions; own next-page URL built from the current one, "Pirmyn >" link as the more-pages signal; detail page gives area/rooms/plot/street, no coordinates exist)
- [x] kampas.lt (`/butai-palangoje`, `/namai-palangoje`, `/sodo-namai-palangoje`, `/sklypai-palangoje`, `?page=N`; robots forbid every other query string; detail page coordinates from the minified Nuxt state; thumbnails on i.kampas.lt)
- **Acceptance / Review:** as M6

## M8 — aruodas.lt (PerimeterX) and the skelbiu.lt parser (Cloudflare)
- [x] aruodas.lt: fixtures (redacted, from a manually solved session) + parser + tests. robots: only `/blogas-skelbimas/`, `/dalintis-skelbimu/`, `/sklypai-mieste/`, `/sklypai-kaime/`, `/u/`, `/m/` disallowed; uses `/{butai,namai,sklypai}/palangoje/` + `/puslapis/N/`, no query strings. Cards incl. "more flats in the project" rows; structure-based (works in LT and EN); detail page gives coordinates (`daddr=(lat, lon)`)
- [x] skelbiu.lt: fixtures + parser + tests. robots: only `category_id` and `cities=121` query params used (`keywords`, `orderBy`, `detailsSearch`, `mod=ajax`, `/ajax/` never); next URL rebuilt from the fixed pattern; no coordinates exist, so no detail fetch
- [x] Block markers: PerimeterX (`access to this page has been denied`, `px-captcha-wrapper`); `g-recaptcha`/`h-captcha` now count only on small pages (aruodas detail pages embed a reCAPTCHA form)
- [x] Live smoke tests (one headless load each, persistent profile): both got HTTP 403, so the runner records `blocked` and the manual-solve flow applies; the tests skip with that reason
- [x] Verify the manual-solve flow end to end on a real aruodas/skelbiu challenge in the running app (headed noVNC solve, then a scrape that stores listings). Confirmed by the owner on 2026-12-05 from a PC browser and from a phone (secret solve link), scrapes stored listings with no source errors
- **Acceptance:** fixtures green; live listings stored, or a solved CAPTCHA followed by stored listings (open: needs the real manual solve)
- **Review:** `ecc:code-reviewer`

## M9 — Cross-site dedupe
- [x] `core/dedupe.py` (rules in `.claude/rules/scraping.md`), run after each scrape; `group_id` assignment
- [x] Map: one marker per group, popup lists all source links with their prices
- [x] Tests: synthetic duplicate/non-duplicate pairs
- **Acceptance:** same property on 2 sites → 1 marker, 2 links
- **Review:** `ecc:python-reviewer`

## M10 — Hardening, docs, release candidate
- [x] Full `ecc:security-reviewer` pass over the M10 diff: GATE PASS, no CRITICAL/HIGH/MEDIUM; 2 LOW fixed (secrets-dir ownership in DEPLOYMENT.md, log hygiene); `uvx pip-audit`: done, no known vulnerabilities (2026-11-10, 40 locked requirements incl. dev)
- [x] Docker verified (2026-11-10): uid 99:100, read-only rootfs (writes to /app, /etc fail), only `/app/data` and tmpfs `/tmp` writable, cap_drop ALL + no-new-privileges, healthcheck `healthy`, image 3.86 GB on disk (1.12 GB compressed; Playwright base is ~3.6 GB), `docker history --no-trunc` and image env contain no secrets, no tests/docs/.git/.env in the image
- [x] From M1 security review: explicit LAN network list; `data/browser` 0700 re-applied at every start + process umask 077 (Unraid share implications in DEPLOYMENT.md); base images pinned by digest
- [x] From M5 security review: verified that `os.environ.pop` does NOT change `/proc/<pid>/environ` (it still shows the start environment), so `APP_PASSWORD_FILE` / `DISCORD_WEBHOOK_URL_FILE` were added (0 hits in `/proc/1/environ` with the file variant, login works) and the plain variables are popped from `os.environ` as well. Chromium sandbox evaluated, not enabled: default seccomp blocks `unshare -U`; works only with `seccomp=unconfined`/custom profile (see DEPLOYMENT.md security notes)
- [x] Logging: stdlib logging configured at startup (`LOG_LEVEL`, stdout + rotating `data/logs/mapper.log`, httpx/httpcore at WARNING); test that no secret reaches the logs
- [x] Small fixes: aruodas ad-link host check and pagination by link target; flaky test fixed (`test_ws_token_is_single_use`, see commit 7d1b578); uvicorn double app lookup fixed (found during the Docker run)
- [x] `docs/DEPLOYMENT.md`: Windows dev (uv + Docker Desktop), manual Unraid deployment step by step, secrets-file variant, update, backup/restore, troubleshooting, security notes
- [x] `docs/TESTING.md`: unit/fixture tests, e2e, live smoke tests, manual UI checklist, CAPTCHA flow test, Discord test
- [x] `README.md`: overview, screenshot (`docs/img/map.jpg`), quickstart, architecture sketch, sources table
- [x] Full end-to-end in Docker (temp data dir, port 8081): login/health, polygon, scrape `domoplius,kampas,capital` (60/55/61 found, 130 in polygon, 20 listings merged into cross-site groups), notification attempt logged (`notify_skipped`), polygon PUT shrinks the list 130 -> 34, revert restores it; simulated headed CAPTCHA block resolved with Done
- **Acceptance:** all tests green; e2e checklist passes in the container; docs reviewed
- **Review:** `ecc:code-reviewer` + `ecc:security-reviewer`; final tag `m10` → user merges `feat/v1` to master

---

## Blockers
- **skelbiu.lt (M7), Cloudflare challenge.** robots.txt allows category pages (only `/ajax/`, `/select/`, and `?keywords=`, `?orderBy=`, `?detailsSearch=` style queries are disallowed), but a first real browser load of `https://www.skelbiu.lt/skelbimai/nekilnojamas-turtas/butai/` (BrowserFetcher, 2026-11-10) returned HTTP 403 with `Cf-Mitigated: challenge`; a plain curl got the same 403 while the home page returned 200. Nothing was worked around. **Update (M8): parser implemented**, from pages the user captured after solving the challenge manually in the persistent profile (`category_id` + `cities=121` listing pages); a headless load through that profile was still HTTP 403 on 2026-11-10, so production relies on the manual-solve flow (`/captcha/skelbiu`) whenever Cloudflare challenges. Cloudflare rules may change.
- _No other blockers open._ (Resolved 2026-11-10: Docker Desktop installed; `.env` created.)
- Pending user input: `DISCORD_WEBHOOK_URL`, `PUBLIC_BASE_URL`, `ALLOWED_HOSTS` in `.env` before deploying M5 (notifications are only logged until the webhook is set).

## Post-release features
- [x] Ignore price-change alerts per property group: migration `004_price_alerts_ignored.sql`, `PUT /api/listings/{id}/price-alerts`, `ignored`/`not_ignored` Show filters, runner skips price-drop notifications for ignored groups (new-listing alerts unaffected), popup button + list-row bell + muted style; unit + e2e tests green (2026-11-10). Live Discord check of the suppression still belongs in the manual checklist.

- [x] Bulk price alerts (v1.1.0, 2026-12-07): `PUT /api/listings/price-alerts {ids, ignored}` (1-2000 ids, one transaction, groups handled like the single toggle, unknown ids skipped), list "Select all shown" + "Turn alerts off/on (N)" bar fed by the same ticks as "Mark as duplicates" (which now confirms above 5 rows); unit + e2e tests.

- [x] Multi-region support (Kaunas default for new installs since migration `010`; Palanga, Neringa, Vilnius, Kaunas, Klaipėda, Šiauliai, Panevėžys): `app/core/regions.py` registry + seed polygons in `seed/regions/`, migration `005_regions.sql` (`areas.region`, `listings.region`, `run_sources.region`, `regions`, `app_state`; existing data becomes `palanga`), `/api/regions*`, region-scoped area/listing/run APIs, `Source.search_urls(types, region)` + `regions` for all nine sources (skelbiu ids supplied by the user, rinka ids from its filter markup (replaced 2026-12-18 by path slugs, see rinka.py), domoplius/kampas/capital slugs read from live pages, aruodas slugs derived), runner iterating active regions with removal scoped per (source, region), per-region dedupe, region-tagged Discord messages, region picker + "Scrape daily" switch in the UI. Open: capital.lt Šiauliai/Panevėžys houses and land are derived from the flat pattern; aruodas region slugs are unverified (site blocks headless loads); region draft polygons are approximate by design. **Follow-up done 2026-12-06 (owner-approved live checks):** capital Neringa (`neringos-sav/{butai,namai,sklypai}`, owner link; land is an empty search), Šiauliai and Panevėžys flat pages confirmed with one load each; real redacted fixtures `list_apartments_neringa.html`, `list_houses_neringa.html`, `list_land_neringa_empty.html`.

- [x] Consistent headed browser for bot-protected sources (aruodas, skelbiu). Root cause of the endless CAPTCHA loop (verified 2026-12-02): scheduled runs used headless Chromium (user agent `HeadlessChrome/…`, SwiftShader GPU) while the solve window is headed Chromium (`Chrome/…`). PerimeterX/Cloudflare clearance cookies are bound to the user agent and device, so a solve never carried over to the next run. Fix: sources in `SCRAPE_HEADED_SOURCES` (default `aruodas,skelbiu`) are always scraped headed with the same profile, window size and display type as the solve window (Xvfb without VNC in the container, the desktop in dev), so the browser identity never changes. No user-agent override, no stealth: the automation flag stays as Playwright sets it. Tests + rule/doc updates; reviewed by Opus (`ecc:code-reviewer`)

- [x] Visible build version: every image carries the git version it was built from (`git describe --always --dirty` + commit + build time) as build args → OCI labels, image tag and `APP_VERSION` env. `scripts/build.sh` prints the version before building, and so does `docker compose up -d --build` run through it. The app logs it at startup and shows the version and short commit hash as visible text on the website (full commit + build time on hover). Since 2026-12-05 a plain compose build from a git checkout records the version too (`docker/buildinfo.sh` in a throwaway stage; the final image holds no `.git`); only a copy without `.git` shows `unknown` and logs a warning, so an unidentified image is obvious. Not exposed on the unauthenticated `/health`

Planned 2026-12-02 (Fable plan, design detail in `docs/plans/2026-12-02-scrape-menu-dedupe-location-districts.md`; user decisions recorded inline). Track A is sequential (shared files); Track B runs in parallel.

- [x] **A1. Manual scrape: choose regions and sources.** `POST /api/runs?regions=a,b&sources=x,y` (legacy `region=` = `regions=`; both → 422; unknown region/source → 422; empty job plan → 422; omitted regions → all active, so the scheduler is unchanged). User decision: an INACTIVE region may be scraped one-off from Scrape now ("Scrape daily" only drives the schedule). `runner.plan_jobs(sources, regions)` (pure, shared with the API), `start_background(..., regions, sources)`. UI: new `js/scrape-menu.js` + `<details id="scrape-menu">` with Regions (on-screen region pre-ticked; default = only that region) and Sources ("All sources" + one per enabled source covering a ticked region, from `GET /api/sources`). `status.js` polling uses the unscoped latest run. Unchosen (source, region) pairs get no run_sources row, so no misses/removals
- [x] **Stop scrape.** `POST /api/runs/stop` (202 while a run is going, 409 otherwise, idempotent) sets a cooperative flag (`runner._stop`, cleared by `start_background`) that the worker checks before every job, page load and listing; a blocked site's CAPTCHA wait is released through the normal `end_solve` path. An interrupted job is incomplete (no misses/removals); finished jobs keep their results; untouched jobs get `run_sources.status='stopped'` ("Stopped by user") and the run `status='stopped'` (no migration: no CHECK constraints). UI: "Stop scrape" button (visible only while running, `confirm()`, "Stopping… (finishes the current page)"). Unit + e2e tests
- [x] **Scrape progress bar.** `run_sources` rows are created up front as `pending` (flipped to `running`/final per job; `close_open_run_sources` fails leftovers after a crash, startup recovery already covered `pending`), in-memory `runner.progress` (total/done/current source+region+page/max_pages+listings, CAPTCHA waits) exposed as `progress` (+`stopping`) by `GET /api/runs/latest`; UI: native `<progress>` + "3 of 9 sources · now: skelbiu (Palanga) page 4/20 · 96 listings", waiting/scraping…/final badges per row, "starting…" immediately after Scrape now. Unit + e2e tests
- [x] **A2. Manual duplicates: merge and split that survive runs.** Migration `dedupe_overrides(low_id, high_id, verdict same|different)`. `POST /api/listings/duplicates {ids}` (2–50, same region; user decision: two ads of the SAME site may be merged by hand), `POST /api/listings/{id}/split`. `dedupe.group_listings(..., same, different)`: manual `same` unioned first, automatic merges blocked across a `different` pair (transitively). List checkboxes + "Mark as duplicates (N)" bar; "Not the same property" in the group popup
- [x] **A3. Manual listing location: address or drag, kept across scrapes.** Migration: `location_manual_at`, `manual_address`, `scraped_lat/lon/geo_precision`. `POST /api/geocode` (preview), `PUT/DELETE /api/listings/{id}/location`. Applies group-wide; `update_listing` and the runner never overwrite a manual position; members joining later inherit it; reset restores the scraped one. Nominatim 1 req/s clock becomes process-wide. UI: "Fix location" in the popup → `js/locate.js` bar (address Find, draggable marker, Save, Reset to scraped); `pin-manual` style
- [x] **B1. Kaunas and Vilnius include Kauno r. sav. / Vilniaus r. sav.** `Region.district_town`; `region_of_text` accepts "<stem> r./raj./rajonas" for Kaunas and Vilnius only; seed polygons grow to city + district (56 vertices each, from one Nominatim boundary fetch per municipality, rasterised, unioned and Douglas-Peucker simplified); per-source `DISTRICT_*` tables, `search_urls` city first then district. aruodas `kauno-rajone`/`vilniaus-rajone` (confirmed by the user in a browser, 2026-12-02); skelbiu district `cities=` ids Kauno r. `63`, Vilniaus r. `466` (supplied by the user 2026-12-04); kampas `-kauno-rajone`/`-vilniaus-rajone` and rinka `cities[]=22`/`3` (replaced 2026-12-18 by path slugs, see rinka.py) read from the sites' own links/markup in one live load each (2026-12-05); capital district path `.../pirkti/butai/kauno-r-sav` found through the site's own search form (`locations_1[]=63`, 2026-12-05), at first only Kauno r. apartments requested (all six since, see the end of this item); domoplius (no district landing page) has NO district URLs; ntpulsas/kurortont/pajuriobustai unchanged. User decision: a "Reset to default" button in area editing (`POST /api/area/reset`, saves the region's seed polygon as a new version). No city-vs-district dedupe veto (pinned by tests). Review fixes: district addresses keep "Kauno r." through rinka's detail page, never fall back to the city centre (`settlement_centroid`), must geocode inside the seed ring, and the Fix-location preview retries with the district town; kampas district house/land pages (`/namai-kauno-rajone`, `/sklypai-kauno-rajone`) confirmed live 2026-12-05 and added. **Follow-up done 2026-12-05 (owner-approved live checks):** real redacted district fixtures captured for capital (`list_apartments_kauno_r.html`), kampas (`list_houses_kauno_r.html`, `list_land_kauno_r.html`) and rinka (`list_apartments_kauno_r.html`). **Closed 2026-12-05:** all six capital district pages loaded and requested (house/land fixtures for Vilniaus r.); aruodas and skelbiu Kauno r. fixtures captured in a visible window
- [x] **CDP attach race fix.** Wait (plain HTTP `/json/list`) until the first window has committed its document before `connect_over_cdp` (an attach during the commit saw a frame with url "" and hung); bounded connect (30 s) with one retry on a fresh process; evidence in `debug/<site>/cdp/*-cdp-connect-<n>.json/.log` and `event=cdp_connect_failed`
- [x] **Resource safeguards.** One site browser open at a time (`BrowserFetcher.close_site` after a source's last job); compose `mem_limit`/`memswap_limit`/`cpus`/`pids_limit` from `MEM_LIMIT`/`CPU_LIMIT`/`PIDS_LIMIT` in `.env`; single uvicorn worker
- [x] **C1. Link check: dead or sold listings (backend).** After a source's last unblocked job: up to `SCRAPE_LINK_CHECKS_MISSING` (40) listings missing from a complete crawl, plus a rotation of `SCRAPE_LINK_CHECKS` (20; `SCRAPE_LINK_CHECKS_PROTECTED` 5 for headed sources) unchecked for 7 days, through the normal fetcher. Gone = 404/410, redirect off the listing page, an "ended" marker in `<title>`/first `<h1>`, or a source `listing_gone` hook (capital, id-bound; verified on a live ALIVE page 2026-12-05, the "sold" side later, see the end of this item). User decisions: gone → existing price-alert ignore (if unset) + removed; listings still in search need two gone checks ≥ 20 h apart and then stay removed until a check finds the page alive; a check-set ignore is withdrawn on restore. Migration 009; `gone_reason`/`link_checked_at` in the listings API, `links_gone` per run source, `checking_links` progress phase. **Follow-up done 2026-12-05:** full redacted live capital detail page `detail_full_alive.html` (own object has no status class, related cards do; hook returns None, `judge` finds nothing). **Closed 2026-12-05:** a live sold capital page (owner-supplied) showed the old hook missed it; it now reads the "Statusas" row and the sold sticker (`detail_gone_sold.html`)
- [x] **Mobile-friendly UI** (plan `docs/plans/2026-12-05-mobile-friendly.md`, user decisions D1–D5): bottom tab bar Map | Listings | Filters | Scrape below 900 px wide or 500 px tall, list cards with a sort menu, 44 px touch targets, no hover cards on touch, CAPTCHA page Zoom 1:1 / Move screen / typing via `rfb.sendKey` (never sent to the server), Remove points toggle; link-check UI (reason, links gone, checking-links progress). Reviewed by Opus. **Follow-up:** real-device checklist in `docs/TESTING.md`

## Out of scope
Owner decision 2026-12-05: not needed for now, Discord notifications are enough: rentals;
Telegram/email notifications; multi-polygon search areas. (Mobile layout, once on this list, is
done. GHCR images were on it too: the owner asked for a public release on 2026-12-07, so they are
now built by `.github/workflows/release.yml`.)
