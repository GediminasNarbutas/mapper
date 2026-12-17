# Adding a source

Every site is one module in `app/scraping/sources/<site>.py` that implements the `Source` protocol
from `app/scraping/base.py`. The runner does everything else (browser, rate limit, block detection,
geocoding, upsert, price history, removal detection, thumbnails). The reference implementation is
`app/scraping/sources/domoplius.py`.

## Recipe

1. **robots.txt first.** Fetch `https://<site>/robots.txt` once (httpx or curl is fine).
   Write the relevant rules into the module docstring, with the date. If a path you need
   (search pages, `?page=N`, detail pages) is disallowed: stop, add a blocker to `docs/PLAN.md`,
   and do not scrape. Never work around a disallow rule. Check for facet query strings in
   particular: some sites allow clean paths (`/palanga`) but forbid `?city=...`.
2. **Find the search URLs** scoped to Palanga municipality (Palanga, Šventoji, Kunigiškės) for
   sale, one per listing type (apartment, house, land). Prefer path-based landing pages over
   query strings. Note the pagination scheme and the page size.
3. **Capture fixtures** with a handful of real page loads (the budget is a few dozen, not
   hundreds). Use the project's own browser module so you get what the app will get:

   ```python
   # run with: uv run python scratch.py   (keep this file out of the repo)
   from pathlib import Path
   from app.scraping.browser import BrowserFetcher

   fetcher = BrowserFetcher(Path("data/browser"))  # same persistent profile as real runs
   page = fetcher.fetch("mysite", "https://mysite.lt/search/palanga")  # waits >= 3 s between loads
   Path("tests/sources/fixtures/mysite/list_apartments_p1.html").write_text(
       page.html, encoding="utf-8"
   )
   fetcher.close()
   ```

   Save at least: one results page per type, the last results page of one type (no next link), and
   one detail page if you need `parse_detail`. Full HTML is fine. Fixtures are public pages and
   are committed, **after redaction**: run `uv run python scripts/check_fixtures.py` before the
   first commit (it must exit 0; `tests/unit/test_check_fixtures.py` runs it over every committed
   fixture, so `uv run pytest` catches later leaks). Redact, with the placeholders
   `Redacted Agent`, `Redacted Agency`, `redacted@example.com`, `+37000000000`, `redacted`:
   - person names in `seller`, `agent`, `broker`, `manager`, `consultant` and contact objects
     (data-page JSON, `&quot;seller&quot;:&quot;...&quot;`, and the visible seller line of cards);
   - WordPress author blocks: `author-name`, `/author/<slug>/` links, the "kuriuos parašė <name>"
     link title, any person-schema block (`itemtype=".../Person"` with `itemprop="name"`);
   - broker names in descriptions and SEO meta keywords ("... BROKERĮ <name>", "brokere <name>");
   - profile photos named after people, social profile ids (`facebook.com/<id>`);
   - WordPress/Laravel nonces and CSRF tokens (`..._nonce` values, `csrf-token`), set to `redacted`;
   - emails, `tel:` values and phone patterns, Cloudflare `data-cfemail` blobs, API keys (`AIza...`).
4. **Look for structured data before touching CSS classes.** In order of preference: embedded
   JSON (Inertia `data-page`, `__NEXT_DATA__`, `window.__INITIAL_STATE__`), JSON-LD
   (`<script type="application/ld+json">`), `data-*` attributes, then CSS selectors. Generated
   class names change with every front-end build.
5. **TDD the parser.** Write `tests/sources/test_<site>.py` against the fixtures first: counts per
   page, a few exact field values, price as int EUR, area/plot as floats, type mapped to
   `apartment`/`house`/`land`, next-page URL (and `None` on the last page), a listing with missing
   optional fields. Then implement until green. Never edit a fixture to make a test pass unless
   you confirmed the site really changed.
6. **Detail pages: only if needed.** Implement `parse_detail(html, listing)` only when the list
   page lacks coordinates or a price. The runner then fetches the detail page once per listing
   (never again once coordinates are exact) and caps it with `SCRAPE_MAX_DETAILS` per run.
   A detail page that yields no exact coordinates is refetched after 7 days at the earliest
   (`listings.detail_fetched_at`), not on every run. Without coordinates the geocoder falls
   back to Nominatim on `address`, then to the settlement centroid, so list-only sources are
   fine.
7. **Register** the module in `app/scraping/sources/__init__.py` (`ALL_SOURCES`). It is enabled by
   default; `SOURCES=a,b` in `.env` restricts the list.
8. **Live smoke test.** Copy `tests/live/test_domoplius_live.py` (marked `live`, one page load,
   asserts at least one listing parsed) and run it once: `uv run pytest -m live -k <site>`.
9. **Gate.** `uv run ruff check . && uv run ruff format --check . && uv run pytest`, then a real run:
   start the app with a temporary `DATA_DIR`, `POST /api/runs`, check `GET /api/runs/latest` and
   the listings in the DB. Run it twice to confirm there are no duplicates. Note the robots.txt
   outcome in the PLAN.

## Link check (what a source gets for free, and what it can add)

After a source's search jobs, the runner opens a few of its stored listings (those missing from the
run's results, then a weekly rotation; `SCRAPE_LINK_CHECKS_MISSING` / `SCRAPE_LINK_CHECKS`) through
the same `BrowserFetcher`, and `app/scraping/linkcheck.py` decides "gone" from: HTTP 404/410; a final
URL that is no longer the listing's page (default: the `source_id` appears as a whole number in the
path, or the path equals the stored URL's); the optional hooks below; and generic Lithuanian markers
("skelbimas nebegalioja", "neaktyvus", "pasibaigęs", "parduota/parduotas", "išnuomota") found ONLY
in `<title>`, `h1`/`h2` and short notice-like elements (class containing alert, notice, warning,
expired, inactive, status). A gone listing is ignored (price alerts) and marked removed with
`gone_reason`. A block, timeout or other error gives no verdict. A listing the same run's search
still showed needs two such verdicts on different days (two strikes) before it is removed. A new source needs nothing, but
check that its detail URLs satisfy the default id rule, otherwise define the first hook:

- `is_listing_url(final_url, listing_url, source_id) -> bool` (optional): replaces the default
  "still this listing's page" rule.
- `listing_gone(html, source_id) -> str | None` (optional): the site's own "ended" markup for
  THIS listing (related-ad cards must not count); return a short
  reason or None. Never match the description text.

Be conservative: a false "gone" hides a real listing, a missed one is found by a later check. Add a
redacted fixture of an ended listing when you can see one without extra page loads, and test the hook.

## Region support (every source is searched once per active region)

The app monitors several city regions (`app/core/regions.py`: palanga, neringa, vilnius, kaunas,
klaipeda, siauliai, panevezys). A source declares what it can search and returns URLs per region:

- `regions: frozenset[str]` lists the region keys the source covers (`frozenset(CITY_SLUGS)`).
- `search_urls(types, region)` returns the first results page per type for THAT region, or `[]`
  for a region it does not cover. Build the URL from a per-region table (`CITY_SLUGS`,
  `SKELBIU_CITY_IDS`, ...), never from page data, and use only the query parameters robots.txt allows.
  Golden-URL tests per region belong in `tests/sources/test_region_support.py`.
- Parsers must not hard-code "Palanga": the address suffix is the region's town
  (`REGIONS[region].town`), where the region comes from the page URL (`_kind_of(page_url)` returns
  `(type, region)`) or, in `parse_detail`, from `listing.region` (the runner sets it before the
  detail fetch). Validate next-page links against the SAME region (a link into another city must
  end pagination), and keep coordinate sanity checks region-neutral (`in_any_box`).
- A site without a city filter (ntpulsas) sets `region_agnostic = True`: it is crawled once per
  run (`search_urls(types, None)`), and the runner assigns each listing's region from its address
  (`region_of_text`), else the nearest region centre within 25 km, else none.
- Verifying a pattern: at most ONE live page load per site for ONE new city (Kaunas works well),
  then derive the other cities from the site's own links/markup on that page. Sites that block
  headless loads (aruodas, skelbiu) are not loaded: derive from known patterns, say so in the
  module docstring, and list the slugs as unverified in the PLAN. skelbiu's numeric `cities` ids
  cannot be fetched (`/ajax/` is disallowed): the user reads them from the site's filter.
- Fixtures for the new city: trim to a few cards, redact, run `scripts/check_fixtures.py`.

## Contract the runner relies on

- Never set `RawListing.region` in a parser: the runner owns it.
- `RawListing.source` must equal `Source.name`; `source_id` must be stable across runs (the
  site's own listing id), because (source, source_id) is the unique key.
- `url` must be an `https://` URL on `Source.domain` (the UI only links such URLs, the runner only
  fetches such detail pages).
- Normalize in the parser: price to an `int` in EUR (`None` if "price on request"), area in m2 and
  plot in ares (1 are = 100 m2; convert hectares) as floats.
- `thumbnail_url` should be the site's thumbnail-sized image (the runner downloads it as-is, max
  2 MB, `image/*` only; there is no image resizing).
- `parse_list` raises `app.scraping.base.NoResults` when, and only when, the site's own page
  positively says the search has no results (a "nothing found" notice, as rinka shows for a city
  without ads in a category). The runner logs `event=no_results` and treats it as a legitimate
  empty result; if every start URL of a job says so the job is ok with 0 found. Never raise it for
  an empty or unrecognised page: that must stay a ValueError (markup changed) or an empty cards
  list, which the runner reads as a possible soft block.
- `parse_list` returns `(listings, next_url, raw_count)`. `raw_count` is the number of listing
  cards the page showed before the parser dropped any (sold, rented, no id). It raises (for
  example `ValueError`) when the page has no results data at all. The run records the source as
  `failed` and nothing is counted as removed. An empty but valid results page returns
  `([], None, 0)`. If every search URL yields zero listings, the runner treats it as a soft
  block.
- Do not sleep, retry or paginate yourself: the runner and `BrowserFetcher` own politeness
  (>= 3 s + 0-3 s jitter per site, one page at a time, daily schedule).
- Search URLs should keep the number of pages small: scope by municipality and type.

## Gotchas found in batch A (local agencies)

- `search_urls` may return several URLs per type (capital.lt has separate house and cottage
  categories); `parse_list` must then derive the type from `page_url`, not from the search order.
- A results page with `raw_count == 0` while a next link exists is treated as a soft block. A page
  whose cards were all dropped by the parser (all sold) has `raw_count > 0` and is simply skipped.
  Never filter listings out in the parser by place (e.g. "only Palanga") on sites that mix towns:
  an all-foreign page would abort the run. Leave that to the runner's polygon filter.
- `parse_detail` runs for each listing without exact coordinates that was never fetched or was
  last fetched over 7 days ago (capped by `SCRAPE_MAX_DETAILS`). Fields the list page omits
  (e.g. an address only the detail page knows) are seeded from the stored row. Implement it only when the detail page adds something worth that cost
  (coordinates, or an address the list lacks on a very small site).
- Thumbnails hosted on another domain need that host in `image_hosts` (capital.lt: capitalcrm.lt).
- Restrict a run with `SOURCES=a,b`; `docker-compose.yml` passes it through from the shell/.env.
- Fixture redaction: trim pages that embed broker/agent data to the parts the parser needs, and
  run `scripts/check_fixtures.py` (see recipe step 3 for what it covers).

## Gotchas found in batch B (classifieds)

- Classifieds sites are national, so scope by the site's own region path or filter. Read robots.txt
  for QUERY STRINGS too: kampas.lt forbids every `?...` except `?page=N`, so only its region path
  pages (`/butai-palangoje`) are usable; rinka.lt allows everything.
- A site's own pagination links may drop the region filter (rinka.lt: `rel="next"` points at
  `?query=*&page=N`, which would walk the whole country). Use the link only as a "more pages" signal
  and build the next URL from the current one. Always check what the next link really contains.
- Count and parse only the results container (`#adsBlock`, `.k-classifieds-list-main`), not every
  card on the page: "newest ads" strips and "other ads" cards live outside it and ignore the filter.
  The last page of kampas.lt showed 5 cards but only 2 in the list.
- A "next" button may stay on the last page, `disabled` and pointing at the page itself.
- Attribute labels can collide: kampas.lt shows floors as "2 a." and the plot as "10 a" (ares);
  match the exact label formats.
- Minified Nuxt state (`window.__NUXT__=(function(a,b,...){...}(args))`) stores values as parameter
  names resolved by the call arguments. Resolve them (split the arguments at top-level commas), and
  watch for swapped keys: related ads on kampas.lt spell `{lat:..,lon:..}` with lat and lon swapped.
- Detail pages and descriptions of classifieds carry private sellers' names and phones (JSON-LD
  `telephone`, description text). Trim detail fixtures to the parts the parser reads, replace card
  descriptions with `redacted`, and run `scripts/check_fixtures.py`.
- A Cloudflare challenge on the first real page load (skelbiu.lt: 403, `Cf-Mitigated: challenge`)
  is a blocker, not something to work around: record it in the PLAN and rely on the manual-solve flow.

## Gotchas found in batch C (aruodas.lt, skelbiu.lt: bot-protected portals)

- **PerimeterX (aruodas.lt)** answers a headless load with HTTP 403 and a "press and hold" page
  titled "Access to this page has been denied" (`px-captcha-wrapper`). Both are block markers in
  `browser.py`. The blocked page is small, but real aruodas detail pages embed a reCAPTCHA contact
  form: `g-recaptcha`/`h-captcha` therefore only count as a block on pages under 100 KB
  (`WEAK_BLOCK_MARKERS`). Check any new marker against a REAL page of the site before adding it.
- Fixtures for such sites come from a human-solved headed session (persistent profile
  `data/browser/<site>`). Raw captures hold sellers' names and phones: keep them outside the repo,
  and commit trimmed copies (title, result cards, pagination; detail pages reduced to the one
  element the parser reads), with scripts, `on*` handlers, user/snap/login attributes and developer
  names removed. Then run `scripts/check_fixtures.py`.
- **Filter-by-query-param sites (skelbiu.lt)**: the region filter lives in the query string
  (`category_id=41&cities=121`). Use ONLY the parameters robots.txt allows and rebuild the next-page
  URL from a fixed pattern: the site's own pagination links add facet parameters
  (`facets=1&mainCity=1&type=0`). Reject page URLs that lack the city filter (no filter = the whole
  country). A request without the filter must never be produced.
- **Language cookie (aruodas.lt)**: a persistent profile that once visited the English UI keeps
  getting `en.aruodas.lt` URLs and English labels. Parse by structure (CSS classes of the parameter
  cells, digits) and not by label text; rewrite every URL to the `www.` host and drop tracking
  queries such as `?search_pos=N`.
- Promoted and "project" cards live in the same list as normal ads (aruodas: `project-chosen` rows
  hold a normal card plus a table of more flats with short links and no address). Decide per kind
  whether they are real ads; count them all in `raw_count`.
- Ids that are per category (aruodas `<category>-<id>`) should be kept together in `source_id` so
  that ids of different types cannot collide.
- A headless live smoke test for a protected site must SKIP (with the block reason) on `SiteBlocked`,
  not fail; it documents that the manual-solve flow is what production relies on.

## Skeleton

```python
"""mysite.lt - one line about the site.

robots.txt (fetched YYYY-MM-DD): <rules relevant to the paths below, or "no restrictions">.
Search URLs: <list>. Pagination: <scheme>. Data: <where the listing data lives in the page>.
"""

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.scraping.base import ListingType, RawListing

BASE = "https://mysite.lt"
SEARCH_PATHS: dict[ListingType, str] = {
    "apartment": "/butai/pardavimas/{city}",
    "house": "/namai/pardavimas/{city}",
    "land": "/sklypai/pardavimas/{city}",
}
CITY_SLUGS = {"palanga": "palanga", "kaunas": "kaunas"}  # region key -> the site's slug


class MySite:
    name = "mysite"  # DB value and SOURCES= setting; lowercase [a-z0-9_-]
    domain = "mysite.lt"

    regions = frozenset(CITY_SLUGS)  # region keys this source can search

    def search_urls(self, types: tuple[ListingType, ...], region: str | None) -> list[str]:
        slug = CITY_SLUGS.get(region or "")
        if slug is None:
            return []  # a region the site does not cover
        return [BASE + SEARCH_PATHS[t].format(city=slug) for t in types if t in SEARCH_PATHS]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        listings: list[RawListing] = []
        cards = soup.select("...")  # prefer embedded JSON over selectors where possible
        for card in cards:
            listings.append(
                RawListing(
                    source=self.name,
                    source_id="...",
                    url=urljoin(BASE, "..."),
                    title="...",
                    type="apartment",
                    price_eur=None,
                )
            )
        link = soup.select_one("a[rel=next]")
        next_url = urljoin(page_url, link["href"]) if link else None
        return listings, next_url, len(cards)  # len(cards) = raw count, before any filtering

    # Optional, only if list pages lack coordinates:
    # def parse_detail(self, html: str, listing: RawListing) -> RawListing:
    #     return dataclasses.replace(listing, lat=..., lon=...)


SOURCE = MySite()
```

Then in `app/scraping/sources/__init__.py`:

```python
from app.scraping.sources import mysite

ALL_SOURCES = {domoplius.SOURCE.name: domoplius.SOURCE, mysite.SOURCE.name: mysite.SOURCE}
```

## When the site blocks us

`BrowserFetcher` raises `SiteBlocked` on HTTP 403/429/503, Cloudflare/CAPTCHA markers, and the
runner raises it when every search URL returns zero listings. The source is recorded as
`blocked`, other sources continue, and the failed run does not count towards removal detection.
The manual CAPTCHA solve flow arrives in M5; do not add stealth plugins, proxies or UA rotation
(see `.claude/rules/scraping.md`).
