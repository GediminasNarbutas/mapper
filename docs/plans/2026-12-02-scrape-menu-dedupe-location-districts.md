# Plan 2026-12-02: scrape menu, manual duplicates, manual location, district coverage

Planned by Fable (read-only analysis of feat/v2 at 6c34315). Tasks and user decisions are tracked in
`docs/PLAN.md` ("Post-release features", A1–A3, B1). This file holds the design detail.

## User decisions (2026-12-02)
- Scrape now defaults to the region on screen; regions and sources are selectable (checkbox list).
- An inactive region may be scraped one-off from Scrape now; "Scrape daily" only drives the schedule.
- Location fix: typed address (Nominatim) AND dragging the marker; kept across scrapes; resettable.
- Duplicates: list checkboxes + "Mark as duplicates"; "Not the same property" splits; manual verdicts
  override automatic dedupe; two ads of the same site may be merged by hand.
- Kauno r. sav. belongs to Kaunas, Vilniaus r. sav. to Vilnius. aruodas slugs `kauno-rajone` and
  `vilniaus-rajone` confirmed by the user in a browser. skelbiu district `cities=` ids: supplied
  by the user later (placeholders until then). "Reset area to default" button in area editing.

## Findings that shape the design
- `geo_precision` has a CHECK (`exact/geocoded/approx`) and changing it needs a table rebuild that
  would cascade into `price_history` (foreign keys on). So "manual" is a separate flag column
  (`location_manual_at`); the stored precision is `exact` and the API reports `manual`.
- A manual location must apply group-wide: dedupe vetoes merges of trusted positions > 500 m
  apart, so moving one member alone would split its group and leave a second pin.
- The geocode box comes from the region's seed polygon (`regions.geocode_box`), so district
  geocodes are rejected as namesakes unless the Kaunas/Vilnius seeds grow.
- `region_of_text` deliberately skips "Kauno r." via `_NOT_TOWN_NEXT`; B1 reverses that for
  Kaunas and Vilnius only.
- `dedupe._LOCALITIES` only has Palanga settlements, so nothing splits Kaunas from Kauno r.; keep
  it that way and pin it with tests.
- aruodas, skelbiu, capital and kampas raise `ValueError` in `parse_list` when the final URL is
  not a known list URL, failing the whole (source, region) job. Unverified district slugs must stay
  `None` placeholders (no URL generated).
- The Nominatim 1 req/s clock is per `Geocoder` instance; an API geocode during a run would double
  the rate, so the clock becomes module-level.
- `recompute_groups` runs on the runner's own connection without a lock; API callers need a
  locked, per-region variant (`_area_write_lock`).

## A1. Manual scrape: choose regions and sources (~1 day)
- API `app/api/runs.py`: `POST /api/runs?regions=a,b&sources=x,y`.
  - `regions`: `Query(max_length=200)`, comma-split, de-duplicated, unknown → 422. Inactive regions
    are ALLOWED (user decision). Omitted → all active regions (scheduler and old clients unchanged).
  - Legacy `region=a` equals `regions=a`; both given → 422.
  - `sources`: `Query(max_length=300)`, each must be in `enabled_sources(settings)`, else 422.
  - Empty job plan → 422 "No chosen source covers the chosen regions". 202 `{status, regions, sources}`.
  - `GET /api/sources` (authenticated): enabled sources with name, domain, regions, region_agnostic.
- Runner: lift the job loop into pure `plan_jobs(sources, regions)`, reused by the API for the empty
  check. `start_background(settings, trigger, regions=None, sources=None)` filters
  `enabled_sources(settings)` by name (works with the `test_fake_block` hook). Unchosen sources get
  no `run_sources` row, so no misses. Check that an inactive region scraped one-off does not get
  its removals judged wrongly and that alerts follow the existing "active regions" rule.
- Frontend: new `js/scrape-menu.js` owns the button click; `status.js` keeps polling through
  `mapper:scrape-started`. `index.html`: native `<details id="scrape-menu">` with a Regions fieldset
  (all regions, on-screen pre-ticked) and a Sources fieldset ("All sources" + one per enabled source
  covering a ticked region; region-agnostic ones labelled "(national crawl)"). Scrape now always sends
  explicit `regions=`. Polling fix: decide "still running" from the unscoped `GET /api/runs?limit=1`.
  The region-hint "Scrape now" button keeps working (one region, all sources).
- Tests: `test_runs_api.py` (lists, legacy param, 422s, inactive allowed, empty plan, CSRF),
  `test_runner_regions.py` (`plan_jobs`, sources filter, misses only for chosen pairs), e2e
  `test_scrape_menu_ui.py`.
- Risks: a one-region run with ntpulsas ticked still does the national crawl; a source-restricted run
  becomes the region's latest run and shows fewer rows.

## A2. Manual duplicates (~1.5 days)
- Migration `NNN_dedupe_overrides.sql` (next free number):
  ```sql
  CREATE TABLE dedupe_overrides (
      low_id INTEGER NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
      high_id INTEGER NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
      verdict TEXT NOT NULL CHECK (verdict IN ('same', 'different')),
      created_at TEXT NOT NULL,
      PRIMARY KEY (low_id, high_id), CHECK (low_id < high_id));
  CREATE INDEX idx_dedupe_overrides_high ON dedupe_overrides (high_id);
  ```
- API `app/api/listings.py` (JSON bodies, `extra="forbid"`): `POST /api/listings/duplicates
  {ids: 2..50 unique}` (unknown 404; removed / NULL region / mixed regions 422);
  `POST /api/listings/{id}/split` (unknown 404; not grouped 409).
- `core/dedupe.py`: `group_listings(listings, same=(), different=())`. Manual `same` pairs are unioned
  first with no type/price/same-source guard; then automatic pairs as today, skipping a merge when any
  `different` pair spans the two components (blocks transitive re-joins). Listings without price/type
  stay eligible for manual links; pairs with missing/removed ids are ignored.
- `repo.py`: `recompute_groups(conn, region=None)` loads overrides; a locked variant for the API.
  `mark_duplicates(ids)` expands ids to their active group members, writes a star of `same` rows
  from the smallest id, deletes `different` rows inside the set. `split_listing(id)` writes
  `different` against every other active member and deletes its `same` rows. Both regroup the region
  in the same transaction.
- Frontend: new `js/groups.js` (`window.mapperGroups.merge/split`, like `alerts.js`); `list.js` +
  `index.html` checkbox column (a `Set` of ids kept across re-renders) and a "Mark as duplicates (N)"
  bar enabled at 2+; `map.js` "Not the same property" per sibling line in `buildPopup`. Both dispatch
  `mapper:refresh`.
- Tests: `test_dedupe.py` (forced merge despite vetoes, block incl. transitive, determinism, missing
  ids), `test_manual_dedupe_api.py` (validation, cross-region 422, auth/CSRF, survives
  `recompute_groups` and a fake run), e2e `test_manual_dedupe_ui.py`.

## A3. Manual listing location (~2 days, after A2)
- Migration `NNN_manual_location.sql`: `location_manual_at TEXT`, `manual_address TEXT`,
  `scraped_lat REAL`, `scraped_lon REAL`, `scraped_geo_precision TEXT`. `lat/lon` hold the effective
  position, so `in_polygon`, dedupe and the representative rule work unchanged.
- API: `POST /api/geocode {address, region?}` preview (3–200 printable chars; the region's town is
  appended when the text names none) → `{lat, lon, in_area}` or 404. `PUT /api/listings/{id}/location
  {lat, lon, address?}` (finite floats inside the Lithuania bbox; no region → 409).
  `DELETE /api/listings/{id}/location` resets. `_public` gains `location_manual`, `manual_address`.
- `geocode.py`: module-level 1 req/s clock; public `lookup(query, region)`; the API uses a short-lived
  connection and client (cache + region box check apply).
- `repo.set_manual_location`: for the listing and all active group members, snapshot `scraped_*` once,
  set position, `geo_precision='exact'`, flag, `in_polygon` against the region's current ring, regroup.
  `clear_manual_location` restores, sets `detail_fetched_at = NULL`, recomputes, regroups.
  `spread_manual_locations` after `recompute_groups` (runner and manual merge) so later members inherit.
  `split_listing` clears the split-out listing's manual location.
- Runner `_process_listing`: if `location_manual_at` is set keep the position, skip detail fetch and
  geocoding. `update_listing`: `lat = CASE WHEN location_manual_at IS NULL THEN :lat ELSE lat END`
  (same for lon, geo_precision, in_polygon). `_UI_COLUMNS` reports `manual`.
- Frontend: `js/locate.js` + `<div id="locate-bar" hidden>` (address, Find, Save, Cancel, Reset to
  scraped). "Fix location" in `buildPopup` starts edit mode; a draggable `L.marker` (`pmIgnore`);
  Find moves it, drag fine-tunes, Save PUTs then `mapper:refresh`. `pin-manual` class, legend line,
  "location corrected" card meta. Disabled while the area is edited (`mapper:editing`). Saved point
  outside the area → message with Undo.
- Tests: `test_geocode.py` (shared throttle, lookup), `test_manual_location.py` (group-wide set/reset,
  in_polygon, regroup, validation, auth/CSRF), `test_runner.py` (upsert and detail fetch never
  overwrite; newcomer inherits), e2e `test_locate_ui.py` with Nominatim stubbed.

## B1. Districts (~2 days + user input; parallel to A)
- `core/regions.py`: `Region.district_town` ("Kauno r.", "Vilniaus r."); `region_of_text` accepts a stem
  followed by `r/raj/rajonas/rajono/rajone` for regions with a district only (still skipped for
  Klaipėda etc., and for `apskr`, `seniūnija`, street words). `NEAREST_CENTER_MAX_KM` stays 25.
- Seeds: `seed/regions/kaunas.geojson`, `vilnius.geojson` grow to a simplified city + district outline
  (≤ 60 vertices); the geocode box follows. Existing installs keep their saved polygon; add a
  "Reset area to default" button in area editing (user decision) backed by an API that saves the
  region's seed polygon as a new area version (same validation and CSRF as the area PUT).
- Sources: a `DISTRICT_*` table beside each city table; `search_urls` returns city URLs first, then
  district URLs; reverse lookups return (kind, region, is_district) so `_address` appends
  `district_town`.
  | Source | District URL | Verification |
  |---|---|---|
  | aruodas | `/butai/kauno-rajone/`, `/butai/vilniaus-rajone/` (+ namai, sklypai); `_LIST_PATH` slug `[a-z]+` → `[a-z-]+` | confirmed by the user in a browser |
  | skelbiu | extra URL per `cities=<id>`: Kauno r. `63`, Vilniaus r. `466` | supplied by the user 2026-12-04 (from their own browser search URLs) |
  | domoplius | district slug in the same path form | one live load |
  | kampas | `/butai-<district locative>` | one live load |
  | capital | `<…-r-sav>` path; `_address` branch (no "<City> m.") | one live load |
  | rinka | extra `cities[]=<id>` URL | ids from filter markup, one live load |
  | ntpulsas, kurortont, pajuriobustai | unchanged | — |
- Dedupe: no city-vs-district veto (border suburbs are listed inconsistently); the 500 m veto guards
  same-named streets.
- Docs: `.claude/rules/scraping.md` Regions section, README sources table, module docstrings.
- Tests: `test_regions.py` ("Garliava, Kauno r." → kaunas; "Klaipėdos r." still None; "Kauno g.,
  Vilnius" → vilnius; seed validity and box), `tests/sources/test_region_support.py` (district URLs,
  placeholders give no URL, Palanga unchanged, robots-allowed params, pagination stays in district),
  `test_dedupe_districts.py` (same address "…, Kaunas" vs "…, Kauno r." < 50 m merges; > 500 m not),
  one redacted district fixture per verified source.
- Risks: about double the page loads for these regions (cap is per start URL; see
  `SCRAPE_MAX_PAGES_KAUNAS`); aruodas/skelbiu district card layouts unverified until a solved-session
  fixture; the first district run may produce many new-listing alerts.

## C1. Link check: dead or sold listings (user request 2026-12-04)
User decisions (2026-12-04): a dead link gets the existing ignore flag (if not set yet) AND is marked
removed; scope is "missing + weekly rotation".
- Migration: `listings.link_checked_at TEXT`, `listings.gone_reason TEXT` (why the check removed it).
- When: per source, after its search jobs in a run, only if that source was not blocked in this run.
  Candidates (active = `removed_at IS NULL`, regions scraped in this run, ignored ones included):
  (a) listings missing from this run's successful search results, then (b) up to
  `SCRAPE_LINK_CHECKS` (default 20) per source of the longest-unchecked listings whose
  `link_checked_at` is NULL or older than 7 days. Both share the per-site rate limiter; (a) is capped
  too (default 40) so a markup break cannot trigger hundreds of loads. The Stop button and progress
  bar cover this phase ("checking links").
- Verdict (one page load each, through the normal fetcher): gone when HTTP 404/410; when the final
  URL is no longer that listing's detail page (redirect to a list or home page: per-source check of
  the source_id in the final URL); or when the page shows an "ended" marker: per-source optional
  `Source.listing_gone(html) -> str | None`, plus generic Lithuanian markers matched only in the
  title/h1/notice elements (never the description): "skelbimas nebegalioja", "neaktyvus",
  "pasibaigęs", "parduota/parduotas", "išnuomota". A block stops the check for that site (no verdicts);
  other errors give no verdict. Every check logs `event=link_check site= id= verdict= reason=`.
- Action on gone: `price_alerts_ignored_at = COALESCE(price_alerts_ignored_at, now)`,
  `removed_at = now`, `gone_reason`, `link_checked_at = now`; regroup the region. Reappearing in a
  search clears `removed_at` as today (the ignore stays). Alive: only `link_checked_at = now`.
- UI: the removed list shows `gone_reason`; the run summary counts "links gone".
- Tests: verdict function per source with redacted "expired" fixtures where one can be captured
  (one live load of a listing the DB already marked removed), generic markers, redirect detection,
  candidate selection (missing first, rotation, caps, blocked site skipped), repo action, runner
  integration with a fake fetcher.

## Build order
1. Build-version change landed (6c34315).
2. Track A, sequential (shared `index.html`, `app.css`, `map.js`, `repo.py`, `listings.py`,
   `runner.py`): A1 → A2 → A3.
3. Track B, parallel to A in its own worktree: B1. Keep its dedupe tests in a new file. B1's
   "Reset area to default" touches `area.js`/`index.html`; merge after A1 and resolve conflicts then.
