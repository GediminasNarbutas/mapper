"""skelbiu.lt - the largest Lithuanian general classifieds site (real estate is one section).

robots.txt (fetched 2026-11-10), `User-agent: *`: disallows `/ajax/`, `/select/`, `/selector/` and
the query parameters `keywords`, `orderBy`, `detailsSearch` and `mod=ajax`. The category listing
pages are allowed, so we use ONLY the `category_id` and `cities` parameters (plus the page number
in the path). Never add the disallowed ones (or any facet): the next-page URL is rebuilt from a
fixed pattern, not copied from the site's links (which add `facets=1&mainCity=1&type=0`).
    https://www.skelbiu.lt/skelbimai/?category_id=41&cities=121      41 apartments
    https://www.skelbiu.lt/skelbimai/?category_id=42&cities=121      42 houses, homesteads, cottages
    https://www.skelbiu.lt/skelbimai/?category_id=43&cities=121      43 land
    page N: https://www.skelbiu.lt/skelbimai/N?category_id=41&cities=121
`cities=121` is Palanga municipality (Palanga, Šventoji, Monciškės, Kunigiškės...). 24 ads per page.
Other regions only swap the `cities` id (`SKELBIU_CITY_IDS`, supplied by the user; never loaded
live because of Cloudflare). Kaunas and Vilnius also search their district municipality, one more
`cities` id each (`SKELBIU_DISTRICT_IDS`: Kauno r. 63, Vilniaus r. 466, read by the user from their
own browser searches on 2026-12-04): the city URLs first, then the district's.
The ad's own address line names the settlement (the second part), so the runner's polygon filter
does the rest.

Anti-bot: scraped HEADED with the solve window's identity (SCRAPE_HEADED_SOURCES): Cloudflare
clearance is bound to the user agent, so a headless run never reused a solve.
Besides Cloudflare the site now also sets PerimeterX cookies (`_px3`, `_pxhd`); a headed browser
passes. The window must be at least 1280 CSS px wide inside (`WINDOW_ARGS` is 1440 px): below that
the site redirects to `m.skelbiu.lt` (mobile markup, no `#items-list-container`), which
`parse_list` reports as a clear error. We never follow or rewrite to the m. host.
Anti-bot (checked 2026-11-10): Cloudflare. One headless load through the persistent profile got
HTTP 403 (earlier: `Cf-Mitigated: challenge`), a block signal in `app/scraping/browser.py`, so the
runner records the source as `blocked` and the manual-solve flow (`/captcha/skelbiu`, profile
`data/browser/skelbiu`) takes over. After a human solved it, the pages load normally in that
profile (the fixtures come from such a session). Nothing here dodges the challenge. The live smoke
test (`tests/live/test_skelbiu_live.py`) is skipped with a reason when the fetch is blocked.

Data (list page): server-rendered cards `#items-list-container a.standard-list-item[data-item-id]`
with the title, price, a "Palanga, <settlement>, <street>, <date>" line and a params row
("75.20 m²", "3 kamb." rooms, "3/3 a." floor, "10 a" plot in ares, "7,59 a" with a comma). Houses
show area and plot, land shows only the plot. Floors ("3/3 a.", with a dot and a slash) are told
apart from ares ("10 a") by the exact format. Rows whose price is per month (rent) are skipped but
counted in raw_count. There are no coordinates in the cards or in the detail pages (the map
element's `data-coordinates` is empty), and the detail pages carry the seller's name and phone, so
there is no `parse_detail`: the runner geocodes the street address.

Thumbnails: the site's own CDN `skelbiu-img.dgn.lt`, and `aruodas-img.dgn.lt` for ads that were
cross-posted from aruodas.lt (both are the portal group's image hosts); the gray "door" placeholder
on static.skelbiu.lt is ignored.
"""

import re
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup, Tag

from app.core.regions import REGIONS
from app.core.urls import is_https_on_domain
from app.scraping.base import ListingType, RawListing

DOMAIN = "skelbiu.lt"
BASE = f"https://www.{DOMAIN}"
# skelbiu's own numeric city ids. Only obtainable from its /ajax/ endpoint (robots.txt-disallowed),
# so they were read by the user from the site's filter in a browser: Palanga 121 (municipality),
# Neringa 120, Vilnius 465, Kaunas 43, Klaipeda 119, Siauliai 265, Panevezys 211.
SKELBIU_CITY_IDS: dict[str, str] = {
    "palanga": "121",
    "neringa": "120",
    "vilnius": "465",
    "kaunas": "43",
    "klaipeda": "119",
    "siauliai": "265",
    "panevezys": "211",
}
# Kauno r. sav. and Vilniaus r. sav. (same URL form, other `cities` value).
SKELBIU_DISTRICT_IDS: dict[str, str] = {"kaunas": "63", "vilnius": "466"}
CITY_ID = SKELBIU_CITY_IDS["palanga"]
# `cities` id -> (region key, is it the district's id)
_PLACE_OF_CITY_ID: dict[str, tuple[str, bool]] = {
    **{city: (region, False) for region, city in SKELBIU_CITY_IDS.items()},
    **{city: (region, True) for region, city in SKELBIU_DISTRICT_IDS.items()},
}
CATEGORY_IDS: dict[ListingType, str] = {"apartment": "41", "house": "42", "land": "43"}
IMAGE_HOSTS = ("skelbiu-img.dgn.lt", "aruodas-img.dgn.lt")

_KIND_OF_CATEGORY = {v: k for k, v in CATEGORY_IDS.items()}
_LIST_PATH = re.compile(r"^/skelbimai/(?:(\d+))?$")
_AD_PATH = re.compile(r"^/skelbimai/[a-z0-9-]*?-?(\d+)\.html$")
_NUMBER = r"(\d+(?:[.,]\d+)?)"
_AREA_M2 = re.compile(rf"^{_NUMBER} m²$")
_ROOMS = re.compile(r"^(\d+) kamb\.$")
_ARES = re.compile(rf"^{_NUMBER} a$")  # "10 a" is a plot; "3/3 a." is a floor
_HECTARES = re.compile(rf"^{_NUMBER} ha$")
_DATE = re.compile(r"^(?:prieš\b.*|\w+ \d{1,2} d\.|šiandien|vakar)$", re.IGNORECASE)


def _float(text: str) -> float:
    return float(text.replace(",", "."))


def _page(page_url: str) -> tuple[ListingType, str, int]:
    """(type, `cities` id, page number) of a category page URL; only our own two query keys and
    a known city id are accepted (no city filter would mean the whole country)."""
    parts = urlsplit(page_url)
    query = parse_qs(parts.query)
    path = _LIST_PATH.match(parts.path)
    category = (query.get("category_id") or [""])[0]
    city = (query.get("cities") or [""])[0]
    if (
        path is None
        or category not in _KIND_OF_CATEGORY
        or len(query.get("cities", [])) != 1
        or city not in _PLACE_OF_CITY_ID
    ):
        raise ValueError(f"not a skelbiu.lt region category url: {page_url[:200]}")
    return _KIND_OF_CATEGORY[category], city, int(path.group(1) or 1)


def _page_url(category: str, number: int, city_id: str) -> str:
    path = "/skelbimai/" if number <= 1 else f"/skelbimai/{number}"
    return f"{BASE}{path}?category_id={category}&cities={city_id}"


def _address(line: str, town: str = "Palanga") -> str | None:
    """'Palanga, Šventoji, Mokyklos g., lapkričio 05 d.' -> 'Mokyklos g., Šventoji, Palanga'
    (street first, as geocoders like it). The line is city, settlement, [street], date."""
    parts = [p.strip() for p in line.split(",") if p.strip()]
    if parts and _DATE.match(parts[-1]):
        parts.pop()
    if not parts:
        return None
    settlement = parts[1] if len(parts) > 1 else parts[0]
    street = ", ".join(parts[2:])
    return ", ".join(dict.fromkeys(p for p in (street, settlement, town) if p))


def _thumbnail(img: Tag | None) -> str | None:
    value = str(img.get("src") or "") if img is not None else ""
    host = urlsplit(value).hostname or ""
    ok = value.startswith("https://") and any(
        host == h or host.endswith("." + h) for h in IMAGE_HOSTS
    )
    return value if ok else None


def _to_listing(card: Tag, kind: ListingType, town: str) -> RawListing | None:
    href = urlsplit(str(card.get("href", "")))
    match = _AD_PATH.match(href.path)
    item_id = str(card.get("data-item-id", ""))
    if match is None or not item_id.isdigit() or match.group(1) != item_id:
        return None
    url = f"{BASE}{href.path}"
    if not is_https_on_domain(url, DOMAIN):
        return None
    block = card.select_one(".content-block") or card
    price_tag = block.select_one(".price-line .price") or block.select_one(".price")
    price_text = price_tag.get_text(" ", strip=True).replace("\xa0", " ") if price_tag else ""
    if "mėn" in price_text.lower():  # rent: "300 €/mėn."
        return None
    digits = re.sub(r"\D", "", price_text)
    area = rooms = plot = None
    for param in block.select(".item-params .param"):
        text = param.get_text().replace("\xa0", " ").strip()
        if m := _AREA_M2.match(text):
            area = _float(m.group(1))
        elif m := _ROOMS.match(text):
            rooms = int(m.group(1))
        elif m := _ARES.match(text):
            plot = _float(m.group(1))
        elif m := _HECTARES.match(text):
            plot = round(_float(m.group(1)) * 100, 4)
    if kind == "land":  # a plot never has a building area
        area = None
    title_tag = block.select_one(".title")
    line = block.select_one(".second-dataline")
    return RawListing(
        source="skelbiu",
        source_id=item_id,
        url=url,
        title=title_tag.get_text(" ", strip=True) if title_tag else url,
        type=kind,
        price_eur=int(digits) if digits else None,
        area_m2=area,
        plot_ares=plot,
        rooms=rooms,
        address=_address(line.get_text(" ", strip=True), town) if line else None,
        thumbnail_url=_thumbnail(card.select_one(".img-block img")),
    )


class Skelbiu:
    name = "skelbiu"
    domain = DOMAIN
    image_hosts = IMAGE_HOSTS
    regions = frozenset(SKELBIU_CITY_IDS)

    def search_urls(
        self, types: tuple[ListingType, ...], region: str | None = "palanga"
    ) -> list[str]:
        cities = [
            c
            for c in (SKELBIU_CITY_IDS.get(region or ""), SKELBIU_DISTRICT_IDS.get(region or ""))
            if c
        ]
        return [
            _page_url(CATEGORY_IDS[t], 1, city)
            for city in cities  # the city first, then the district
            for t in types
            if t in CATEGORY_IDS
        ]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        parts = urlsplit(page_url)
        if parts.hostname == "m.skelbiu.lt" or "mobile_version=1" in parts.query:
            raise ValueError(
                "skelbiu.lt served its mobile site (window narrower than 1280 px); "
                "desktop markup is required"
            )
        kind, city_id, current = _page(page_url)
        region, is_district = _PLACE_OF_CITY_ID[city_id]
        town = (REGIONS[region].district_town if is_district else None) or REGIONS[region].town
        container = soup.select_one("#items-list-container")
        if container is None:
            raise ValueError("skelbiu.lt page has no results list (markup changed or blocked)")
        cards = container.select("a.standard-list-item[data-item-id]")
        listings: dict[str, RawListing] = {}
        for card in cards:
            if (parsed := _to_listing(card, kind, town)) and parsed.source_id not in listings:
                listings[parsed.source_id] = parsed
        return list(listings.values()), self._next(soup, kind, city_id, current), len(cards)

    @staticmethod
    def _next(soup: BeautifulSoup, kind: ListingType, city_id: str, current: int) -> str | None:
        """`link[rel=next]` is only a "there is more" signal; the URL is rebuilt from our pattern
        (robots.txt: only category_id and cities; the site's own link adds facet parameters)."""
        link = soup.select_one("link[rel=next][href]")
        if link is None:
            return None
        match = _LIST_PATH.match(urlsplit(str(link["href"])).path)
        if match is None or int(match.group(1) or 1) != current + 1:
            return None
        return _page_url(CATEGORY_IDS[kind], current + 1, city_id)


SOURCE = Skelbiu()
