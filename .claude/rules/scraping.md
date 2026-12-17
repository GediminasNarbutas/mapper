# Scraping rules

## Etiquette (mandatory)
- Schedule: **one run per day** (configurable `SCRAPE_CRON`, default `0 4 * * *` Europe/Vilnius).
- Per-site rate limit: min 3 s + random 0–3 s jitter between page loads; max 1 concurrent page per site.
- Sites run sequentially within a run. Never parallelize requests to one site.
- Stop paginating once a page has no new IDs. A bounding-box stop (listings outside the polygon)
  is NOT implemented: no source's list pages carry coordinates and sorting by distance is
  disallowed or unavailable, so it could cut a crawl short wrongly.
- Page cap: `SCRAPE_MAX_PAGES` per start URL, overridable per region with
  `SCRAPE_MAX_PAGES_<REGION>`. A job that hit the cap is incomplete and NEVER registers misses
  or removals. Big-city removal tracking therefore needs a cap high enough to reach the end of
  the results; the price is more page loads (3-6 s each) and more load on the site.
- Prefer site search/filter URLs scoped to the region's municipality + listing type, so fewer pages are fetched.
- Read `robots.txt` once per site during implementation. Note the result in the source module docstring.
  If a needed path is disallowed, stop and flag it in PLAN.md as a blocker. Don't silently ignore it.
- Identify honestly: regular Chromium user agent from Playwright, no UA rotation, no proxy rotation.

## Regions
- The daily run scrapes every ACTIVE region (a region activates the first time it is selected;
  Kaunas is active by default on a new install; each has a "Scrape daily" switch; at least one stays active).
  Jobs are (source, region) pairs, sequential, with the same per-site rate limits. A
  region-agnostic source (no city filter, e.g. ntpulsas) is crawled ONCE per run, not per region.
- `Source.search_urls(types, region)` returns `[]` for regions the source does not cover. Verify
  a new city pattern with at most one live page load per site; derive the rest from the site's own
  links; never load bot-protected sites (aruodas, skelbiu) headless to check slugs or ids.
- Removal ("not seen in 2 successful runs") is judged per (source, region): rows of a region that
  was not scraped (inactive, or not covered by that run) are never touched. A region-agnostic
  crawl judges all rows of its source.
- A listing's region is the region whose search found it; for region-agnostic crawls the places in
  its address decide, else the nearest region centre within 25 km, else NULL (stored, never
  shown). `in_polygon` is judged against that region's own current polygon.
- Kaunas and Vilnius include their district municipality (Kauno r. sav., Vilniaus r. sav.):
  `Region.district_town` ("Kauno r.") is the address town of district cards, `region_of_text`
  accepts "<name> r./raj./rajonas" for these two only (Klaipėda etc. still skip "Klaipėdos r."),
  and the seed polygons cover city + district. `Source.search_urls` returns the city URLs first,
  then the district's. District URLs (verified 2026-12-05 from the sites' own links/markup, one
  load per site): aruodas `kauno-rajone`/`vilniaus-rajone` (owner-confirmed), skelbiu
  `cities=63`/`466` (owner-supplied), kampas `-kauno-rajone`/`-vilniaus-rajone`, rinka
  `/kauno-r/` (loaded live 2026-12-18) and `/vilniaus-r/` (pattern-derived, not loaded) city path
  prefixes: the old `cities[]` query filter is ignored since the site's 2026-12 rebuild. kampas also has `/namai-` and `/sklypai-` `kauno-rajone` (each page loaded
  once, 2026-12-05; the `vilniaus-rajone` links were seen on those pages but not loaded). capital
  has all three categories for both districts (each loaded once, 2026-12-05):
  `.../pirkti/butai/kauno-r-sav`, `.../pirkti/kauno-r-sav/{namai,sklypai}` and
  `.../pirkti/vilniaus-r-sav/{butai,namai,sklypai}`; no cottage district page is requested. domoplius (no district landing page, only towns) has NO
  district URLs: do not guess them. A district
  with no ads of a type is a normal empty search (`NoResults`). No city-versus-district dedupe
  veto: border suburbs are listed inconsistently.
- capital city pages beyond Palanga/Kaunas/Vilnius: Neringa has no city level: `neringos-sav/{butai,namai,sklypai}` (owner-supplied link; flats, houses and land each loaded once, 2026-12-06; land was an empty search, `NoResults`; cottages not requested). Šiauliai and Panevėžys flats loaded once each, 2026-12-06 (`siauliu-m-sav/siauliai`, `panevezio-m-sav/panevezys`).
- Dedupe groups only listings of the same region. Discord messages carry a `[Region]` tag.

## Anti-bot handling
1. Use a **persistent Playwright context per site** (`data/browser/<site>/`) so cookies and solved
   challenges survive between runs.
2. Detect blocks: HTTP 403/429/503, Cloudflare challenge markers, CAPTCHA iframes (reCAPTCHA,
   hCaptcha, Turnstile), or zero listings on a page that normally has some.
3. On block: mark `run_sources.blocked=1`, pause that site, keep the page open on the Xvfb display,
   post a Discord alert with the solve link `/captcha/<site>`, and continue with the other sites.
4. The user solves it via noVNC (proxied behind app auth). On "Done", the app resumes that site in
   the same context. If nothing is solved within `CAPTCHA_TIMEOUT_MIN` (default 30), skip the site
   for this run.
5. Bot-protected sources (`SCRAPE_HEADED_SOURCES`, default aruodas + skelbiu) are scraped headed
   with the same profile, window options and display type as the solve window. Clearance cookies
   are bound to the browser identity, so NEVER switch user agent or headless mode between solve
   and scrape.
   Sources in `SCRAPE_UNAUTOMATED_SOURCES` (default aruodas, always headed too) run in a plain
   Chromium process that Playwright attaches to over CDP on 127.0.0.1, so the site sees no
   automation flags (`navigator.webdriver` false), for both scrape and solve.
6. Use any means needed and possible to avoid bot detection: human-like scrolling, mouse movement,
   typing, random delays, etc. and solve captchas without the user interaction.

## Data extraction
- Extract: source_id, url, title, type, price (EUR int), area_m2, plot_ares (land), rooms, address,
  coords if embedded (JSON-LD, map data attributes, inline scripts), thumbnail URL.
- Location resolution order: embedded coords → Nominatim (1 req/s, cached in `geocode_cache`,
  custom UA `mapper-local/1.0` without personal contact data) → settlement centroid with
  `geo_precision='approx'`.
- Thumbnails: download once to `data/thumbnails/<source>/<source_id>.jpg`, max 400 px wide. Skip if it already exists.
- Point-in-polygon filtering happens **after** geocoding. Listings outside the current default
  polygon are stored, but they're hidden on the map and excluded from notifications.

## Lifecycle
- Upsert by (source, source_id). Insert a `price_history` row whenever the price changes.
- Detail pages: fetched only for listings without exact coordinates that were never fetched or
  whose `detail_fetched_at` is older than 7 days; never daily for hopeless ones.
- A listing not seen during a **successful** (not blocked) run of its source for 2 consecutive
  runs → set `removed_at`. If it reappears → clear `removed_at`.
- Cross-site dedupe (`core/dedupe.py`): same type, distance < 50 m (or same normalized address),
  area within ±5 %, price within ±10 % → same `group_id`; trustworthy positions >500 m apart or
  different localities (Palanga/Šventoji/…) never merge. Map shows one marker per group (the
  representative is chosen among members inside the polygon), with all sources linked. A new
  listing is silenced only on a STRONG link to an older member; a WEAK link is announced as
  "possibly the same as <site>".

## Link check (dead or sold listings)
- After a source's last job of a run (never when it was blocked or stopped in that run), up to
  `SCRAPE_LINK_CHECKS_MISSING` (default 40) listings missing from a COMPLETE crawl, then up to
  `SCRAPE_LINK_CHECKS` (default 20; `SCRAPE_LINK_CHECKS_PROTECTED`, default 5, for the headed
  bot-protected sources) of the longest-unchecked ones (`link_checked_at` NULL or over 7 days) are
  opened (listings the run's search showed are included). One page load each, once per run, through
  the normal fetcher (rate limit, block detection, headed/unautomated). A block ends the check for
  that site; a timeout/HTTP error gives no verdict.
- Sources in `SCRAPE_LINK_NO_ROTATION_SOURCES` (default aruodas, owner decision 2026-12-05: fewer
  page loads, fewer challenges) get no rotation: only missing listings, plus at most one due
  two-strike removal per run so a wrong removal can still be undone.
- Two-strike rule (owner decision): a listing the search STILL showed in this run gets only a
  strike (`link_gone_strikes`) from a hard signal (HTTP 404/410, marker, `listing_gone`); a
  redirect gives it no verdict. The second strike, at least 20 hours after the first (struck
  listings are due again after 20 hours and go first in the rotation), applies the action below.
  An alive verdict (positive evidence: normal status, the source's own host, the listing's own
  page) resets the strikes; a page that proves neither is "no verdict" and only stamps the check. A listing the search did NOT show (missing) is judged by a single
  check; if a search lists it again, that clears the removal, `gone_reason` and the check-set ignore.
- A listing removed on two strikes (`link_gone_strikes >= 2`, `gone_reason` set) STAYS removed
  while searches keep listing it (fields and price history still update, no new-listing or
  price-drop alert), otherwise a sold-but-still-listed ad would flap forever. The weekly rotation
  reserves max(1, limit // 5) slots for such rows (due after 7 days, oldest first), so they are
  never starved by a long queue of due active rows; the first ALIVE page restores it: removal,
  reason, strikes and the ignore the check set (never a user's) are withdrawn.
- Gone = HTTP 404/410, a redirect away from the listing (id compared with digit boundaries), or an
  "ended" marker in `<title>` or the first `<h1>` only (`app/scraping/linkcheck.py`, optional
  per-source `listing_gone(html, source_id)` / `is_listing_url`; capital reads the "Statusas"
  info row and the sold photo sticker, outside the related-ad block; read from a live sold page).
  Action: price alerts ignored (if not yet; flagged `link_gone_ignored`), `removed_at`,
  `gone_reason`. A later search that lists it again clears `removed_at` and `gone_reason`, and
  withdraws the ignore only if the check set it (a user's own ignore stays).

## Adding a source (must follow `docs/adding-a-source.md`)
1. Save 2–3 fixture pages (search results + detail) to `tests/sources/fixtures/<site>/`.
   **Redact third-party personal data before the first commit**: seller/agent names, phone numbers
   and emails become placeholders (`+37000000000`, `redacted@example.com`, `Redacted Agency`).
   Also redact: `author-name` and `/author/<slug>/` (WordPress author blocks, "kuriuos parašė"
   titles), `seller`, `agent`, `broker` fields and visible seller lines, person-schema
   `itemprop="name"` blocks, broker names in descriptions/meta keywords, profile photos named
   after people, social profile ids, and nonces/CSRF tokens (set to `redacted`).
   Run `uv run python scripts/check_fixtures.py` (must exit 0; `tests/unit/test_check_fixtures.py`
   runs it in `uv run pytest`) and grep for `@`, `+370`/`86…` phone patterns and contact
   objects. Never commit unredacted contact data, even temporarily, since git history keeps it.
2. Implement `app/scraping/sources/<site>.py` (implements `Source`).
3. Fixture tests first (TDD), then a single live smoke test.
4. Register in the sources list in settings. Each source has an enable/disable toggle.
