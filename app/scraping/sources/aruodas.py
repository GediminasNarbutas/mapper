"""aruodas.lt - the largest Lithuanian real estate portal (agencies, developers, private sellers).

robots.txt (fetched 2026-11-10), `User-agent: *`: disallows `/blogas-skelbimas/`,
`/dalintis-skelbimu/`, `/sklypai-mieste/`, `/sklypai-kaime/`, `/u/` and `/m/`. We use only the
municipality landing pages and their pagination, plus detail pages; never a query string:
    /butai/palangoje/   /namai/palangoje/   /sklypai/palangoje/   (page N: /puslapis/N/)
Other regions use their locative slug (`CITY_SLUGS`, e.g. /butai/kaune/); these are DERIVED and
unverified because the site cannot be loaded headless. Kaunas and Vilnius also include their
district municipality (`DISTRICT_SLUGS`: /butai/kauno-rajone/, /butai/vilniaus-rajone/, confirmed
by the owner in a browser on 2026-12-02); the city pages are crawled first, then the district's.
Cards of a district page get "Kauno r." / "Vilniaus r." as the town of their address.
"palangoje" covers Palanga, Šventoji, Monciškės, Kunigiškės and Vanagupė; each card names its
settlement. 25 ads per page; at the time of writing about 22 pages of apartments, 10 of houses and
5 of land (SCRAPE_MAX_PAGES caps this).

Anti-bot: scraped HEADED with the solve window's identity (SCRAPE_HEADED_SOURCES): PerimeterX
clearance is bound to the user agent, so a headless run never reused a solve. It is also in
SCRAPE_UNAUTOMATED_SOURCES: Chromium runs as a plain process and Playwright attaches over
CDP, because PerimeterX rejects every browser Playwright launches (owner decision, 2026-12-04).
Anti-bot (checked 2026-11-10): PerimeterX. One headless load through the persistent profile got
HTTP 403 (a blocked page is "Access to this page has been denied" with a press-and-hold challenge,
`px-captcha-wrapper`). The status and both markers are block signals in `app/scraping/browser.py`,
so the runner records the source as `blocked` and the manual-solve flow (`/captcha/aruodas`,
profile `data/browser/aruodas`) takes over. After a human solved it, the pages load normally in
that profile (the fixtures come from such a session). Nothing here dodges the challenge. The live
smoke test (`tests/live/test_aruodas_live.py`) is skipped with a reason when the site blocks it.
Beware: real aruodas detail pages embed a reCAPTCHA contact form (`g-recaptcha`), which is why that
marker only counts on small pages (see `WEAK_BLOCK_MARKERS`).

Language: the site follows a language cookie (the profile may hold EN from a manual visit, with
`en.aruodas.lt` URLs, "rooms", "floor" labels). The parser therefore reads STRUCTURE only: the CSS
class of each parameter (`list-RoomNum-v2`, `list-AreaOverall-v2`, `list-AreaLot-v2`) and the digits
in its value, never the label text. Every URL is rewritten to the `www.aruodas.lt` host (the
language subdomain is not ours to follow) and loses its `?search_pos=N` query.

Data (list page): `div.list-row-v2` cards under `.list-search-v2`. Normal and promoted (`promo`)
ads are `.advert-flex` cards; a `project-chosen` row is a new-development project: its first ad is a
normal card and a `table` underneath lists "more flats in the project" (`tr#objectRow<a>-<id>`,
short links `/<a>-<id>/`, rooms/area/price cells, no address: it is inherited from the card above).
All of them are real ads for sale and are returned. The card gives price, rooms, area, plot
(houses: `AreaLot` in ares; land: `AreaOverall` is the plot in ares), settlement/street and a
thumbnail (`img.lazyload[data-src]` on aruodas-img.dgn.lt, the portal's image CDN). No coordinates.
Detail page: the "directions" link `a#thumbdirections` carries `daddr=(lat, lon)`; `parse_detail`
reads it (the rest of a detail page holds seller names and phones, which are never read).

source_id is the site's `<category>-<id>` pair ("1-3346517": 1 flats, 2 houses, 11 land) because the
numeric ids are per category and could collide across types.

An empty search (e.g. Neringa land) has no results list; instead a `.ar-empty` block titled
"Skelbimų pagal Jūsų paieškos kriterijus neradome". parse_list raises NoResults for it.
"""

import dataclasses
import re
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from app.core.regions import REGIONS, in_any_box
from app.core.urls import is_https_on_domain
from app.scraping.base import ListingType, NoResults, RawListing

DOMAIN = "aruodas.lt"
BASE = f"https://www.{DOMAIN}"
CATEGORY_SLUGS: dict[ListingType, str] = {"apartment": "butai", "house": "namai", "land": "sklypai"}
# Locative municipality slugs, DERIVED (not verified live: the site blocks headless loads). They
# follow the pattern of the known "palangoje" and of the identical locatives kampas.lt links
# (kaune, vilniuje, klaipedoje, siauliuose, panevezyje, neringoje).
CITY_SLUGS: dict[str, str] = {
    "palanga": "palangoje",
    "neringa": "neringoje",
    "vilnius": "vilniuje",
    "kaunas": "kaune",
    "klaipeda": "klaipedoje",
    "siauliai": "siauliuose",
    "panevezys": "panevezyje",
}
# District municipality slugs (Kauno r. sav., Vilniaus r. sav.), same URL form as the cities.
DISTRICT_SLUGS: dict[str, str] = {"kaunas": "kauno-rajone", "vilnius": "vilniaus-rajone"}
# slug -> (region key, is it the district's slug)
_PLACE_OF_SLUG: dict[str, tuple[str, bool]] = {
    **{slug: (region, False) for region, slug in CITY_SLUGS.items()},
    **{slug: (region, True) for region, slug in DISTRICT_SLUGS.items()},
}
IMAGE_HOSTS = ("aruodas-img.dgn.lt",)

_KIND_OF_SLUG: dict[str, ListingType] = {"butai": "apartment", "namai": "house", "sklypai": "land"}
_LIST_PATH = re.compile(r"^/(butai|namai|sklypai)/([a-z-]+)/(?:puslapis/(\d+)/)?$")
_AD_PATH = re.compile(r"^/(?:[a-z0-9-]+-)?(\d+-\d+)/$")  # "/butai-...-1-3346517/" or "/1-3346517/"
_NUMBER = re.compile(r"\d[\d ]*(?:[.,]\d+)?")
_DADDR = re.compile(r"daddr=\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?")


def _number(text: str) -> float | None:
    """First number in `text`, with space/nbsp thousands separators and a comma or dot decimal."""
    match = _NUMBER.search(text.replace("\xa0", " "))
    if match is None:
        return None
    try:
        return float(match.group().replace(" ", "").replace(",", "."))
    except ValueError:
        return None


def _ares(text: str) -> float | None:
    """A land size cell ("8.12 a", "2 ha") in ares."""
    value = _number(text)
    if value is None:
        return None
    return round(value * 100, 4) if re.search(r"\bha\b", text.lower()) else value


def _page_kind_and_number(page_url: str) -> tuple[ListingType, str, int]:
    """(type, region slug, page number) of one of our own list URLs."""
    match = _LIST_PATH.match(urlsplit(page_url).path)
    if match is None or match.group(2) not in _PLACE_OF_SLUG:
        raise ValueError(f"not an aruodas.lt region list url: {page_url[:200]}")
    return _KIND_OF_SLUG[match.group(1)], match.group(2), int(match.group(3) or 1)


def _ad_of(href: str) -> tuple[str, str] | None:
    """(source_id, canonical https://www.aruodas.lt url without query) of an ad link, or None."""
    parts = urlsplit(urljoin(BASE + "/", href))
    match = _AD_PATH.match(parts.path)
    # Exact host or subdomain of aruodas.lt (a bare endswith would accept "evilaruodas.lt");
    # the href may be absolute, so judge the resolved URL, not just its path.
    if match is None or not is_https_on_domain(f"https://{parts.netloc}{parts.path}", DOMAIN):
        return None
    return match.group(1), f"{BASE}{parts.path}"


def _address(card: Tag, town: str) -> str | None:
    """Card header "Palanga / S. Daukanto g." -> "S. Daukanto g., Palanga" (street first, with
    the region's town as the name geocoders know); "Šventoji / Mokyklos g." -> "Mokyklos g.,
    Šventoji, Palanga"."""
    link = card.select_one(".list-adress-v2 a")
    if link is None:
        return None
    parts = [p.strip(" ,") for p in link.stripped_strings]
    parts = [p for p in parts if p]
    if not parts:
        return None
    settlement, street = parts[0], ", ".join(parts[1:])
    return ", ".join(dict.fromkeys(p for p in (street, settlement, town) if p))


def _thumbnail(img: Tag | None) -> str | None:
    if img is None:
        return None
    for attr in ("data-src", "src"):
        value = str(img.get(attr) or "")
        host = urlsplit(value).hostname or ""
        if value.startswith("https://") and any(
            host == h or host.endswith("." + h) for h in IMAGE_HOSTS
        ):
            return value
    return None


def _price(tag: Tag | None) -> int | None:
    value = _number(tag.get_text()) if tag else None
    return int(value) if value is not None else None


def _main_listing(row: Tag, kind: ListingType, town: str) -> RawListing | None:
    link = row.select_one(".list-adress-v2 a[href]") or row.select_one(".list-photo-v2 a[href]")
    ad = _ad_of(str(link["href"])) if link else None
    if ad is None or not ad[1]:
        return None
    source_id, url = ad
    values: dict[str, str] = {}
    for param in row.select(".list-detail-v2"):
        css = next(
            (c for c in param.get("class", []) if c.startswith("list-") and c != "list-detail-v2"),
            "",
        )
        value = param.select_one(".list-detail-value-v2")
        if css and value is not None:
            values[css] = value.get_text(" ", strip=True)
    area = _number(values.get("list-AreaOverall-v2", ""))
    plot = _ares(values["list-AreaLot-v2"]) if "list-AreaLot-v2" in values else None
    rooms = _number(values.get("list-RoomNum-v2", ""))
    if kind == "land":  # "AreaOverall" of a land ad is the plot, in ares
        plot = _ares(values.get("list-AreaOverall-v2", ""))
        area = None
    img = row.select_one(".list-photo-v2 img")
    address = _address(row, town)
    alt = str(img.get("alt")) if img is not None and img.get("alt") else ""
    return RawListing(
        source="aruodas",
        source_id=source_id,
        url=url,
        title=alt or address or url,
        type=kind,
        price_eur=_price(row.select_one(".list-item-price-v2")),
        area_m2=area,
        plot_ares=plot,
        rooms=int(rooms) if rooms is not None else None,
        address=address,
        thumbnail_url=_thumbnail(img),
    )


def _project_flat(tr: Tag, kind: ListingType, parent: RawListing) -> RawListing | None:
    """One "more flats in the project" table row. Cells are told apart by their icon."""
    link = tr.select_one("a[href]")
    ad = _ad_of(str(link["href"])) if link else None
    if ad is None or not ad[1]:
        return None
    source_id, url = ad
    cells: dict[str, str] = {}
    for cell in tr.select("td"):
        icon = cell.select_one("img.advert-projects-icon-v2")
        if icon is not None:
            name = str(icon.get("src", "")).rsplit("/", 1)[-1].removesuffix(".svg")
            cells[name] = cell.get_text(" ", strip=True)
    rooms = _number(cells.get("RoomNum", ""))
    area = _number(cells.get("AreaOverall", ""))
    return RawListing(
        source="aruodas",
        source_id=source_id,
        url=url,
        title=str(tr.select_one("img[alt]").get("alt")) if tr.select_one("img[alt]") else url,  # type: ignore[union-attr]
        type=kind,
        price_eur=_price(tr.select_one("td.price .bold1")),
        area_m2=area if kind != "land" else None,
        plot_ares=None,
        rooms=int(rooms) if rooms is not None else None,
        address=parent.address,
        thumbnail_url=_thumbnail(tr.select_one("img[data-src], img[src]")),
    )


def _next_url(soup: BeautifulSoup, kind: ListingType, slug: str, current: int) -> str | None:
    """The link to page `current + 1` of the same category (robots.txt: no query strings).

    Found by where a pagination link points, not by its text: the "»" arrow, a numbered
    "page-bt" link or a rel="next" link all qualify if, and only if, they lead to exactly the
    next `/puslapis/N/` page. Anything else (other category, skipped page, no link on the last
    page) gives None, which ends pagination: the fail-safe direction."""
    for link in soup.select(".pagination a[href], a[rel~=next][href]"):
        target = urljoin(BASE, str(link["href"]))
        match = _LIST_PATH.match(urlsplit(target).path)
        if (
            is_https_on_domain(target, DOMAIN)
            and match
            and _KIND_OF_SLUG[match.group(1)] == kind
            and match.group(2) == slug
            and int(match.group(3) or 1) == current + 1
        ):
            return f"{BASE}/{match.group(1)}/{match.group(2)}/puslapis/{current + 1}/"
    return None


def _is_no_results_page(soup: BeautifulSoup) -> bool:
    """aruodas's own "nothing found" block, which replaces the results list when a search is
    empty (seen 2026-12-04 for Neringa land). Matched on the block's class AND its title text, so
    a block page or a redesign never passes for an empty search."""
    title = soup.select_one(".ar-empty .ar-empty__title")
    return title is not None and "neradome" in title.get_text(" ", strip=True).lower()


class Aruodas:
    name = "aruodas"
    domain = DOMAIN
    image_hosts = IMAGE_HOSTS  # the portal's own image CDN (shared with skelbiu.lt)
    regions = frozenset(CITY_SLUGS)

    def search_urls(
        self, types: tuple[ListingType, ...], region: str | None = "palanga"
    ) -> list[str]:
        slugs = [s for s in (CITY_SLUGS.get(region or ""), DISTRICT_SLUGS.get(region or "")) if s]
        return [
            f"{BASE}/{CATEGORY_SLUGS[t]}/{slug}/"
            for slug in slugs  # the city first, then the district
            for t in types
            if t in CATEGORY_SLUGS
        ]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        kind, slug, current = _page_kind_and_number(page_url)
        region, is_district = _PLACE_OF_SLUG[slug]
        town = (REGIONS[region].district_town if is_district else None) or REGIONS[region].town
        if soup.select_one(".list-search-v2") is None:
            if _is_no_results_page(soup):
                raise NoResults(f"aruodas.lt has no ads for {page_url[:200]}")
            raise ValueError(
                "aruodas.lt page has no results list (markup changed, blocked, or a "
                "no-results page we do not recognise yet)"
            )
        listings: dict[str, RawListing] = {}
        raw = 0
        for row in soup.select("div.list-row-v2"):
            raw += 1
            main = _main_listing(row, kind, town)
            if main is not None:
                listings.setdefault(main.source_id, main)
            for tr in row.select("tr[id^=objectRow]"):
                raw += 1
                flat = _project_flat(tr, kind, main) if main is not None else None
                if flat is not None:
                    listings.setdefault(flat.source_id, flat)
        return list(listings.values()), _next_url(soup, kind, slug, current), raw

    def parse_detail(self, html: str, listing: RawListing) -> RawListing:
        """Add the coordinates from the "directions" link (`daddr=(lat, lon)`)."""
        soup = BeautifulSoup(html, "html.parser")
        link = soup.select_one("a#thumbdirections[href]")
        match = _DADDR.search(unquote(str(link["href"]))) if link else None
        if match is None:
            return listing
        lat, lon = float(match.group(1)), float(match.group(2))
        if not in_any_box(lat, lon):  # outside every region: not trusted
            return listing
        return dataclasses.replace(listing, lat=lat, lon=lon)


SOURCE = Aruodas()
