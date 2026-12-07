# Mapper

[![CI](https://github.com/GediminasNarbutas/mapper/actions/workflows/ci.yml/badge.svg)](https://github.com/GediminasNarbutas/mapper/actions/workflows/ci.yml)
[![CodeQL](https://github.com/GediminasNarbutas/mapper/actions/workflows/codeql.yml/badge.svg)](https://github.com/GediminasNarbutas/mapper/actions/workflows/codeql.yml)

A private, LAN-only real estate monitor for Lithuania's major cities and their surroundings:
Kaunas (the default), Vilnius, Klaipėda, Šiauliai, Panevėžys, plus the coast around Palanga and
Neringa. Once a day it scrapes sale listings (apartments, houses/cottages, land plots) from nine
Lithuanian sites, keeps the ones inside a search polygon you can edit on the map, tracks price changes and removed
listings, merges duplicates across sites, and pings a Discord channel about new listings, price
drops and problems.

![Map with listings inside the editable search polygon](docs/img/map.jpg)

The screenshot shows the map view (the Palanga region as an example): clustered markers inside the
search polygon, the region and area controls, the scrape status panel and the filters. The listings are invented demo
data, not scraped from any site; map tiles are © OpenStreetMap contributors.

## Responsible use

Mapper is a personal tool for **one household on a private network**. It loads public listing pages
at a human pace (one run a day, seconds between pages, one page at a time per site) and never
tries to defeat a site's protection: when a site shows a CAPTCHA, a person solves it through the
app. Several sites' terms restrict automated access, and rules differ per site and country. **You
are responsible for checking each site's terms of service and `robots.txt` before using a source,
and for disabling sources you may not use** (`SOURCES=` in `.env`). The project is not affiliated
with, endorsed by or sponsored by any listing site; all site names and trademarks belong to their
owners. The saved pages in `tests/sources/fixtures/` exist only to test the parsers; they are
trimmed and redacted, and will be removed on request. Do not expose the app to the internet (see
[SECURITY.md](SECURITY.md)).

## Features

- **Regions**: pick the main city area to monitor from a dropdown left of "Search area":
  Kaunas (default, city and district), Vilnius (city and district), Klaipėda, Šiauliai, Panevėžys,
  Palanga (with Šventoji and Kunigiškės) and Neringa (Nida, Juodkrantė, Preila, Pervalka). Each region has its own search polygon (with history), listings and scrape
  status; switching flies the map there. See "Regions" below.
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
  **In bulk:** filter the list, tick rows (or "Select all shown") and press "Turn alerts off (N)" /
  "Turn alerts on (N)"; `PUT /api/listings/price-alerts` with `{"ids": [..1-2000..], "ignored":
  true|false}` (all or nothing, each id applies to its whole property).
- **Manual duplicates**: tick listings in the list and press "Mark as duplicates (N)" (even two ads
  of one site), or use "Not the same property" in a group popup; both are remembered across scrape
  runs. `POST /api/listings/duplicates` with `{"ids": [..2-50..]}` (same region),
  `POST /api/listings/{id}/split`.
- **Manual location**: "Fix location" in a popup moves the pin by typed address (Find, Nominatim) or
  by dragging; Save keeps it for the whole duplicate group across scrape runs (sites that join the
  group later inherit it) and "Reset to scraped" undoes it. `POST /api/geocode` with
  `{"address", "region"?}` previews an address (`{lat, lon, in_area}` or 404),
  `PUT /api/listings/{id}/location` with `{"lat", "lon", "address"?}`,
  `DELETE /api/listings/{id}/location`.
- **Manual CAPTCHA solving**: when a site challenges the scraper, you get a Discord link, solve it
  in your browser through an embedded noVNC view, click Done, and the run continues.
- **Phone and tablet friendly**: on a small screen (narrow, or short in landscape) the page becomes
  one full-screen view at a time with a tab bar (Map, Listings as cards, Filters, Scrape), tap-sized
  controls, and a "Remove points" toggle for editing the area by touch. The CAPTCHA page fits one
  screen that opens zoomed to full size (Fit / Move screen) and a text field that types into the remote browser. Desktop is
  unchanged. See "Mobile" in `docs/TESTING.md`.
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
bash scripts/build.sh       # = docker compose up -d --build, with the git version baked in
```

The version is shown in the startup log and the UI (side panel, under **Scrape now**). A plain
`docker compose up -d --build` from a git checkout records it too; `bash scripts/build.sh`
additionally prints it, sets the image labels and adds the tag `mapper:<version>` (compose itself
runs `mapper:local`). Only a copy without `.git` builds as `unknown` (and the app logs a warning).
On Windows run the script from Git Bash.

**Prebuilt image** (no clone, no build): each release publishes
`ghcr.io/gediminasnarbutas/mapper` for amd64 and arm64. You need a folder with two files:

```bash
BASE=https://raw.githubusercontent.com/GediminasNarbutas/mapper/master
curl -fsSLo docker-compose.yml "$BASE/docker-compose.release.yml"
curl -fsSLo .env "$BASE/.env.example"      # set APP_USER and APP_PASSWORD (12+ characters)
docker compose up -d
```

Pin a release with `MAPPER_VERSION=1.0.0` in `.env`; update with `docker compose pull && docker
compose up -d`. Data is kept in `./data` next to the compose file. Unraid layout:
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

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
- [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md),
  [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md): how to help, report problems, and what to expect.
- [docs/PLAN.md](docs/PLAN.md): milestones and current status. [CLAUDE.md](CLAUDE.md) and
  `.claude/rules/`: project conventions.

## Regions

- The dropdown in the top bar selects the region on screen; the choice is remembered by the server
  and shown in the URL (`?region=kaunas`; the URL wins on reload, so a link opens the same region).
- **Active regions** are scraped by the daily run. A region becomes active the first time you
  select it (Kaunas is active from the start; an install that already ran keeps its own selection) and a hint offers "Scrape now" for just that
  region. The **Scrape daily** switch next to the dropdown turns a region off or on again; at
  least one region must stay active. Listings of a region that is switched off stay in the
  database untouched (they are never marked removed because it was not scraped).
- Every region starts with a rough draft of its built-up area (`seed/regions/<key>.geojson`; for
  Neringa an elongated strip along the Curonian Spit). Refine it with **Edit area**: areas, their
  history and Revert are per region. **Reset to default** saves the region's built-in polygon as a
  new version (the old one stays in History): installs created before a seed changed keep their
  saved polygon until you press it.
- **Kaunas and Vilnius include their district** (Kauno r. sav., Vilniaus r. sav.): the draft area
  covers city + district, the sources that can search the district do so after the city (about
  double the page loads for these two regions; see `SCRAPE_MAX_PAGES_<REGION>`), and an address
  like "Garliava, Kauno r." belongs to Kaunas. The first run after the upgrade can announce many
  district listings as new.
- Discord messages from all active regions are tagged with the region name, for example
  `[Kaunas] 2 rooms, Žaliakalnis`.
- Each listing carries a `region`, set from the search that found it. `ntpulsas.lt` has no city
  filter: it is crawled once per run and its listings get a region from the places named in the
  address, else the nearest region centre within 25 km, else none (stored, never shown).
- **Page caps and removal tracking.** A search is crawled up to `SCRAPE_MAX_PAGES` result pages
  (default 20) per start URL. A crawl that hits the cap is incomplete, so it never marks listings
  as removed (missing listings prove nothing). Small towns finish well under the cap; a big city
  (Vilnius, Kaunas) may not. To track removals there, raise its cap with
  `SCRAPE_MAX_PAGES_<REGION>` (e.g. `SCRAPE_MAX_PAGES_VILNIUS=60`). Trade-off: every page is a
  request with a 3-6 s politeness delay, so a high cap makes the daily run longer and loads the
  site more. Leave it low if you only care about new listings. A manual run of one region still
  alerts for every active region's new listings.
- API: `GET /api/regions`, `GET|PUT /api/regions/selected` (`{"region": "kaunas"}`),
  `PUT /api/regions/{key}/active` (`{"active": true}`, 409 for the last active region), a
  `region` query parameter on `/api/area*`, `/api/listings`, `/api/runs/latest` and
  `POST /api/runs?regions=kaunas,palanga&sources=domoplius` (scrape the chosen regions, active or not, and sources; both optional), `POST /api/runs/stop` (stop the running scrape after its current page; 409 if none),
  `POST /api/area/reset?region=kaunas` (save the region's built-in polygon as a new version).

## Sources

| Site | Status | Notes |
|---|---|---|
| domoplius.lt | working | all regions (city path slugs); no district pages (the site only has towns) |
| pajuriobustai.lt | working | Palanga only; address from the detail page; no coordinates exist (geocoded) |
| kurortont.lt | working | Palanga only; sold cards skipped; geocoded |
| capital.lt | working | coordinates from the detail page; all seven regions (Neringa: flats, houses; its land search is empty); districts: Kauno r. and Vilniaus r. (flats, houses, land) |
| ntpulsas.lt | working | whole catalogue crawled once per run; region from the address/coordinates (Palanga, Klaipėda, Neringa) |
| rinka.lt | working | the site's own city filter (ids per region, plus Kauno r. / Vilniaus r.); geocoded |
| kampas.lt | working | coordinates from the detail page; locative path slugs per region (+ `-kauno-rajone`, `-vilniaus-rajone` for apartments, houses and land) |
| aruodas.lt | manual solve expected | PerimeterX blocks headless access; challenges are solved by hand (confirmed working by the owner, 2026-12-05); Kaunas/Vilnius also `kauno-rajone`/`vilniaus-rajone` |
| skelbiu.lt | manual solve expected | Cloudflare challenge; same status as aruodas.lt; Kaunas/Vilnius also district ids 63/466 |

"Working" means fixture tests plus a live smoke test passed during development. Respect each site's
terms of use: this is a personal-use tool and deliberately rate limited. It never uses CAPTCHA
solving services or stealth plugins.

## Status

Release candidate for v1 (milestone M10). See the top of `docs/PLAN.md` for open items.

## License

[MIT](LICENSE). The vendored front-end libraries keep their own licences (Leaflet BSD-2-Clause,
Leaflet-Geoman and markercluster MIT, noVNC MPL-2.0 with pako MIT); see
`app/web/static/vendor/VERSIONS.md`. Map data © OpenStreetMap contributors.
