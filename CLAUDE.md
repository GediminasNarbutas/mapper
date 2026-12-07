# Mapper — Project Guidelines

Local, LAN-only real estate listing monitor for Lithuania's major cities and their surroundings
(Kaunas by default; Vilnius, Klaipėda, Šiauliai, Panevėžys, Palanga and Neringa selectable).
Scrapes listings → SQLite → interactive Leaflet map with an editable search polygon.

- **What to build and in what order:** `docs/PLAN.md` (milestones, tasks, status checklist).
- **Focused rules (always apply):**
  - `.claude/rules/scraping.md`: scraping etiquette, anti-bot, CAPTCHA flow
  - `.claude/rules/security.md`: network exposure, auth, secrets, container hardening
  - `.claude/rules/workflow.md`: autonomous execution, model routing, gates, resume procedure

This file holds durable conventions. It does not track progress. Progress lives in `docs/PLAN.md`.

## Maintainer profile
Experienced programmer, **not** a web developer. Code must be readable without frontend expertise:
plain names, short modules, comments explain *why* (not what), no clever framework magic.

## Tech stack (fixed — do not substitute)
| Layer | Choice |
|---|---|
| Language | Python 3.12 (managed by `uv`; same version in container) |
| Web/API | FastAPI + uvicorn (`uvicorn[standard]`, provides websockets for noVNC proxy) |
| Scraping | Playwright (Chromium, persistent context) for fetching; BeautifulSoup4 (`html.parser`) for parsing |
| HTTP | httpx (Nominatim geocoding, Discord webhook, thumbnail download) |
| Scheduling | APScheduler (in-process, daily job) |
| Database | SQLite via stdlib `sqlite3`, WAL mode, plain SQL migrations in `app/db/migrations/` |
| Frontend | Plain HTML + vanilla JS, no build step. Vendored: Leaflet, Leaflet-Geoman, Leaflet.markercluster |
| Map tiles | OpenStreetMap standard tiles (respect tile usage policy; set attribution) |
| CAPTCHA solving | Xvfb + x11vnc + noVNC/websockify inside container, proxied through the app |
| Container | Base `mcr.microsoft.com/playwright/python:<pinned>-noble`; docker compose |

### Dependency policy
- The packages above are the **approved list**. Adding anything else requires a written justification
  in the commit message and must be in the PLAN as a task. Prefer stdlib (e.g. point-in-polygon is a
  ~15-line ray-casting function, not shapely).
- Pin exact versions (`uv.lock` committed). Vendored JS files are pinned by version in the filename
  and recorded with SHA-256 in `app/web/static/vendor/VERSIONS.md`.
- No CDN loading at runtime. The app must work with no internet except for scraping, geocoding, tiles and Discord.

## Repository layout
```
app/
  main.py                 FastAPI app factory, router wiring, startup/shutdown
  settings.py             config from env (.env, or NAME_FILE for secrets) — single source of configuration
  logging_setup.py        stdlib logging: stdout + rotating data/logs/mapper.log
  security.py             LAN/Host/auth/CSRF middleware
  api/                    HTTP routes: area.py, listings.py, runs.py, captcha.py, health.py
  core/                   domain logic: geo.py (point-in-polygon), dedupe.py, notify.py
  db/                     connection.py, migrations/NNN_*.sql, repo.py (queries)
  scraping/
    base.py               Source protocol + shared types (the ONE sanctioned abstraction)
    browser.py            Playwright persistent-context manager, rate limiter, block detection
    geocode.py            site-coords-first, Nominatim fallback, cached
    runner.py             orchestrates a run across sources, writes run log
    sources/<site>.py     one module per site, implements Source
  scheduler.py            APScheduler wiring
  web/
    static/               index.html, js/*.js, css/*.css, vendor/
data/                     (gitignored) SQLite db, browser profiles, thumbnails, logs
seed/default_area.geojson Palanga's polygon; other regions' seeds are in seed/regions/ (a new install starts on Kaunas)
tests/
  unit/                   pure logic tests
  sources/fixtures/<site>/*.html  saved pages for parser tests
  sources/test_<site>.py
  live/                   live smoke tests, marked @pytest.mark.live (not run by default)
docker/                   Dockerfile (base images pinned by digest)
scripts/check_fixtures.py fixture redaction checker (also run by pytest)
docs/                     PLAN.md, DEPLOYMENT.md, TESTING.md, adding-a-source.md, img/
README.md                 overview, architecture sketch, sources table
.claude/                  settings.json, rules/
```

## Code conventions
- Type hints everywhere; `ruff` for lint + format (dev dependency only).
- **No abstract wrappers for single-use functions.** The `Source` protocol is the only planned
  abstraction, justified by 9+ implementations. Don't add base classes, factories, or service layers
  beyond it without a second concrete user.
- Functions over classes unless state is genuinely held (browser manager, DB connection).
- SQL lives in `app/db/repo.py` as plain parameterized queries. No ORM. Never build SQL with f-strings.
- Config only via `app/settings.py` (reads env). No hardcoded paths, URLs, credentials, or LAN IPs.
- Logging via stdlib `logging`, structured as `key=value`. No `print`.
- Frontend: one JS module per concern (`map.js`, `area.js`, `filters.js`, `list.js`, `status.js`),
  no frameworks, no transpilers. Must work in current Chrome/Firefox/Edge.

## Data model (summary — authoritative SQL in migrations)
- `areas` — polygon versions (GeoJSON) per `region`, `is_default` flag; latest saved = default of
  that region (one default per region).
- `regions` (key, active, activated_at) — regions the daily run scrapes; `app_state` holds the
  selected region. Names, centres and seed polygons live in `app/core/regions.py`.
- `listings` — source, source_id, url, title, type (apartment/house/land), price, area_m2, plot_ares,
  rooms, address, lat, lon, region, geo_precision (exact/geocoded/approx), thumbnail_path, first_seen,
  last_seen, removed_at, group_id (cross-site dedupe).
- `price_history` — listing_id, price, seen_at.
- `runs` / `run_sources` — per-run, per-site status, counts, errors, blocked flag.
- `geocode_cache` — query → lat/lon.
- Unique key: (source, source_id).

## Testing
- `uv run pytest` runs unit + fixture tests (offline, must be green at every gate).
- `uv run pytest -m e2e` runs browser tests (Playwright/Chromium) against a locally started app.
- `uv run pytest -m live -k <site>` runs one rate-limited live smoke test (manual / at source gates).
- New parser = new fixtures + tests. Never update fixtures to make a failing test pass without
  confirming the site markup really changed.

## Commands
```
uv sync                              install deps (dev included)
uv run playwright install chromium   local browser for dev
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8080
uv run pytest                        unit + fixtures (~620 tests)
uv run pytest -m e2e                 browser tests
uv run python scripts/check_fixtures.py
uv run ruff check . && uv run ruff format --check .
bash scripts/build.sh                build + start the container with its git version baked in (APP_PORT=8081 if 8080 is taken);
                                     plain `docker compose up -d --build` also records the version, without OCI labels/tag
```

## Don'ts
- Don't modify files outside this repository.
- Don't commit `.env`, `secrets/`, `data/`, browser profiles, cookies, or thumbnails.
- Don't expose any port beyond the single app port, and never on 0.0.0.0 in production compose.
- Don't use paid CAPTCHA solvers or stealth/fingerprint-spoofing plugins (see `.claude/rules/scraping.md`; the owner-approved CDP attach for `SCRAPE_UNAUTOMATED_SOURCES` is the exception).
