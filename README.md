# Mapper

A private, LAN-only real estate monitor for the Palanga / Kunigiškės / Šventoji coast. Once a day
it scrapes sale listings (apartments, houses/cottages, land plots) from nine Lithuanian sites,
keeps the ones inside a search polygon you can edit on the map, tracks price changes and removed
listings, merges duplicates across sites, and pings a Discord channel about new listings, price
drops and problems.

![Map with listings inside the editable search polygon](docs/img/map.jpg)

The screenshot shows the map view: clustered markers inside the coastal search polygon, the filter
bar, the listing table and the scrape status panel (listing data from a test scrape).

## Features

- **Nine sources**, one module each, polite by design: one run per day, 3 s + jitter between page
  loads, one page at a time per site.
- **Editable search polygon** (Leaflet-Geoman): add/move/remove vertices, draw a new shape, save as
  a new version, revert to an older one. Listings outside it are stored but hidden.
- **Map and list**: clustered markers coloured by type, hover cards with thumbnail, price and
  address, popups linking to the original listings, sortable table synced with the map, filters
  (price, type, area, source, new / price dropped / removed).
- **History**: price history per listing, removed-listing tracking, "new since your last visit".
- **Cross-site dedupe**: the same property on several sites is one marker with all links.
- **Location**: coordinates from the site when it has them, else Nominatim geocoding (cached), else
  the settlement centre (flagged approximate).
- **Discord notifications**: new listing in the polygon, price drop, CAPTCHA needed, run failure.
- **Ignore price alerts**: mute price-drop alerts for a whole property (all its sites, also sites
  that join later) from the popup or the bell in the list; `PUT /api/listings/{id}/price-alerts`
  with `{"ignored": true|false}`. The map/list "Show" filter has "Ignored" / "Not ignored".
- **Manual CAPTCHA solving**: when a site challenges the scraper, you get a Discord link, solve it
  in your browser through an embedded noVNC view, click Done, and the run continues.
- **Hardened and private**: HTTP Basic auth on everything but `/health`, LAN-address and Host-header
  checks, same-origin check on writes, non-root read-only container, port bound to one LAN IP.

## Architecture

```
 Browser (you, LAN)
    |  HTTP Basic auth, CSP, same-origin checks
    v
 +-------------------------------- container (read-only rootfs, non-root) -------------------+
 | FastAPI (LAN-IP + Host + auth middleware)                                                  |
 |   /api/* , static UI (Leaflet) -----------------------------> SQLite (data/mapper.db)     |
 |                                                                    ^   ^                   |
 | APScheduler (daily) --+                                            |   |                   |
 | "Scrape now" ---------+--> runner --> sources/<site>.py --parse----+   |                   |
 |                              |            |  fetch                      |                   |
 |                              |            v                             |                   |
 |                              |       Playwright Chromium (profile per site, data/browser)  |
 |                              |                                                              |
 |                              +--> geocode (Nominatim) / thumbnails / dedupe                 |
 |                              +--> notify ---------------------------------> Discord webhook |
 |                              +--> blocked? --> captcha                                      |
 |                                      Xvfb + x11vnc (container localhost) <-- WS proxy       |
 |                                      (/captcha/<site>, authenticated) <-- noVNC in browser  |
 +--------------------------------------------------------------------------------------------+
```

Code map: `app/main.py` (app factory), `app/security.py`, `app/settings.py`, `app/api/` (routes),
`app/core/` (geometry, dedupe, notify), `app/db/` (SQLite + migrations), `app/scraping/` (browser,
runner, geocoding, CAPTCHA display, `sources/`), `app/web/static/` (UI, vendored Leaflet and noVNC).

## Quickstart (Docker)

```bash
cp .env.example .env        # set APP_USER and APP_PASSWORD (12+ characters)
docker compose up -d --build
```

Open <http://127.0.0.1:8080> (set `APP_PORT` in `.env` if 8080 is taken), log in, click **Scrape
now**. For local development without Docker:

```bash
uv sync && uv run playwright install chromium
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8080
uv run pytest
```

## Documentation

- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md): Windows dev setup and the step-by-step manual Unraid
  install, updates, backup/restore, troubleshooting, security notes.
- [docs/TESTING.md](docs/TESTING.md): test layers, live smoke tests, manual UI checklist, CAPTCHA
  and Discord test procedures.
- [docs/adding-a-source.md](docs/adding-a-source.md): recipe for a new site.
- [docs/PLAN.md](docs/PLAN.md): milestones and current status. [CLAUDE.md](CLAUDE.md) and
  `.claude/rules/`: project conventions.

## Sources

| Site | Status | Notes |
|---|---|---|
| domoplius.lt | working | |
| pajuriobustai.lt | working | address from the detail page; no coordinates exist (geocoded) |
| kurortont.lt | working | sold cards skipped; geocoded |
| capital.lt | working | coordinates from the detail page |
| ntpulsas.lt | working | whole catalogue crawled, polygon filter drops other towns |
| rinka.lt | working | uses the site's own city filter; geocoded |
| kampas.lt | working | coordinates from the detail page |
| aruodas.lt | manual solve expected | PerimeterX blocks headless access; parser built from captured pages, real-challenge solve still to be verified by the owner |
| skelbiu.lt | manual solve expected | Cloudflare challenge; same status as aruodas.lt |

"Working" means fixture tests plus a live smoke test passed during development. Respect each site's
terms of use: this is a personal-use tool and deliberately rate limited. It never uses CAPTCHA
solving services or stealth plugins.

## Status

Release candidate for v1 (milestone M10). See the top of `docs/PLAN.md` for open items.
