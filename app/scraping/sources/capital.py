"""capital.lt - CAPITAL, a national real estate agency (all of Lithuania).

robots.txt (fetched 2026-11-10), `User-agent: *`: `Allow: /` plus a few disallows that do not
touch us (`/*&hobby=*`, `/app`, and four individual new-build project pages). The Cloudflare
managed block lists AI-training crawlers (ClaudeBot, GPTBot, ...) with `Disallow: /`; those do
not match our regular browser user agent and this app is a personal listing tracker, not an AI
crawler. Content-Signal: search=yes, ai-train=no: we neither train on nor republish the content.

The site has location landing pages, so the region filter is in the path (no query strings),
with <root> = https://www.capital.lt/lt/nekilnojamas-turtas/pirkti/palangos-m-sav/palanga :
    <root>/butai       apartments
    <root>/namai       houses
    <root>/kotedzai    cottages (house)
    <root>/sklypai     land
"Palanga" there is the whole Palangos m. (Šventoji, Kunigiškės, Monciškės, Vanagupė, ... show up
as the settlement in each card), so nothing needs filtering in the parser; the runner's polygon
filter remains the final gate. The "sodybos-/-vasarnamiai" category is empty for Palanga and is
not requested. Pagination: `?page=N`, 20 per page, announced by `<a rel="next">`; at the time of
writing 69 apartments (4 pages), 49 houses (3), 37 plots (2), 1 cottage. About 10 page loads.
Other regions swap the <municipality>/<city> part (`CITY_PATHS`); see the comment there for what
was verified live. Districts: the live Kaunas page (2026-12-05) offers "Kauno r. sav." (id 63) and
"Vilniaus r. sav." (id 462) in its `locations_1[]` filter. Loading the site's own search form URL
(`/lt/nekilnojamas-turtas?for_sale=1&estate_type=flat&luxury=-1&locations_1[]=63`) was answered
with a redirect to `/lt/nekilnojamas-turtas/pirkti/butai/kauno-r-sav` (200, "Kauno r. sav.,
<village> k., <street>" cards, `?page=N`, `rel="next"`), whose `<link rel="canonical">` is
`.../pirkti/kauno-r-sav/butai`. `DISTRICT_PATHS` therefore requests ONLY that verified page
(Kauno r. apartments). The house/land pages, the cottage page and everything of Vilniaus r. follow
the same pattern (`.../namai/kauno-r-sav`, `.../vilniaus-r-sav`) but were NOT loaded, so they are
not requested until a live check confirms them. A district card's address is "<street>, <village>,
Kauno r." (`Region.district_town`).
We never use the `per_page` option the page offers (a facet-like
query parameter).

Data: server-rendered HTML cards (`a.realty-item#item-<id>`); no JSON-LD. A card has the place
("Palangos m. sav., Palangos m., <settlement>, <street>"), rooms, area (m², or ares for land),
price, and a thumbnail as a CSS background image. The detail page has the object's coordinates
in `var point = {lat: ..., lng: ...}` (a Leaflet map); we fetch it once per listing for exact
coordinates. Some points are coarse (rounded to 2 decimals), but they are the agency's own data.

Thumbnails are hosted on the agency's media server capitalcrm.lt, declared in `image_hosts`.
Every card carries hidden status labels for all states; the real state is the
`realty-status-*` class: "sold"/"rented" cards are skipped, "reserved" ones are still for sale.
"""

import dataclasses
import math
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from app.core.regions import REGIONS, region_of_text
from app.core.urls import is_https_on_domain
from app.scraping.base import ListingType, RawListing

DOMAIN = "capital.lt"
BASE = f"https://www.{DOMAIN}"
_ROOT = "/lt/nekilnojamas-turtas/pirkti"
# <municipality>/<city> path of each region. Kaunas was loaded live (2026-11-10: "Parduodami butai
# Kaune"); vilniaus-m-sav/vilnius and klaipedos-m-sav/klaipeda are links on that page; siauliai and
# panevezys follow the same "<genitive>-m-sav" pattern but are NOT verified. Neringa's slug is
# unknown, so it is not supported (listings from the other sources still cover it).
CITY_PATHS: dict[str, str] = {
    "palanga": "palangos-m-sav/palanga",
    "vilnius": "vilniaus-m-sav/vilnius",
    "kaunas": "kauno-m-sav/kaunas",
    "klaipeda": "klaipedos-m-sav/klaipeda",
    "siauliai": "siauliu-m-sav/siauliai",
    "panevezys": "panevezio-m-sav/panevezys",
}
CATEGORIES: dict[ListingType, tuple[str, ...]] = {
    "apartment": ("butai",),
    "house": ("namai", "kotedzai"),
    "land": ("sklypai",),
}
SEARCH_PATHS: dict[tuple[str, ListingType], tuple[str, ...]] = {
    (region, kind): tuple(f"{_ROOT}/{city}/{category}" for category in categories)
    for region, city in CITY_PATHS.items()
    for kind, categories in CATEGORIES.items()
}
# District municipality pages (category first, then the district): verified 2026-12-05 for Kauno r.
# apartments only, see the module docstring. The city URLs come first in `search_urls`.
DISTRICT_PATHS: dict[tuple[str, ListingType], tuple[str, ...]] = {
    ("kaunas", "apartment"): (f"{_ROOT}/butai/kauno-r-sav",),
}
IMAGE_HOSTS = (DOMAIN, "capitalcrm.lt")

_ID = re.compile(r"-p(\d+)$")
_NUMBER = r"(\d+(?:[.,]\d+)?)"
_ROOMS = re.compile(rf"^{_NUMBER} Kamb\.$")
_AREA_M2 = re.compile(rf"^{_NUMBER} m2$")  # "m<sup>2</sup>" with the tags stripped
_ARES = re.compile(rf"^{_NUMBER} a$")
_HECTARES = re.compile(rf"^{_NUMBER} ha$")
_BACKGROUND = re.compile(r"url\(\s*['\"]?([^'\")]+)")
_POINT = re.compile(r"var point = \{\s*lat:\s*(-?\d+(?:\.\d+)?),\s*lng:\s*(-?\d+(?:\.\d+)?)\s*\}")
# Rough Lithuania bounds: reject obviously broken coordinates from the page.
_LAT_RANGE, _LON_RANGE = (53.8, 56.5), (20.9, 26.9)
_UNAVAILABLE = ("sold", "rented")


def _num(text: str) -> float:
    return float(text.replace(",", "."))


def _kind_of(page_url: str) -> tuple[ListingType, str, bool]:
    """(type, region key, is it a district page) of one of our own category URLs."""
    path = urlsplit(page_url).path.rstrip("/")
    for (region, kind), paths in SEARCH_PATHS.items():
        if path in paths:
            return kind, region, False
    for (region, kind), paths in DISTRICT_PATHS.items():
        if path in paths:
            return kind, region, True
    raise ValueError(f"not a capital.lt category url: {page_url[:200]}")


def _address(place: str, region: str = "palanga", district: bool = False) -> str | None:
    """'Palangos m. sav., Palangos m., Kunigiškės, Vaivorykštės g.' -> 'Vaivorykštės g.,
    Kunigiškės, Palanga'; 'Kauno m. sav., Kauno m., Centras, Kęstučio g.' -> 'Kęstučio g.,
    Centras, Kaunas'. Parts after the municipality and the "<City> m." unit are the settlement
    (optional) and the street; the region's town is appended as the name the geocoder knows.
    District cards have no "<City> m." unit: 'Kauno r. sav., Užliedžių k., Ryto g.' -> 'Ryto g.,
    Užliedžių k., Kauno r.' (the district's own label: the geocoder must not look in the city)."""
    parts = [p.strip() for p in place.split(",") if p.strip()]
    if district:
        label = REGIONS[region].district_town or REGIONS[region].town
        return ", ".join([*reversed(parts[1:]), label])
    town = REGIONS[region].town
    local = [p for p in parts[2:] if p != town]
    if len(parts) < 3 or not local:
        return town if region_of_text(place) == region else None
    return ", ".join([*reversed(local), town])


def _price(card: Tag) -> int | None:
    strong = card.select_one(".realty-item-price strong")
    digits = re.sub(r"\D", "", strong.get_text()) if strong else ""
    return int(digits) if digits else None


def _to_listing(
    card: Tag, kind: ListingType, region: str, district: bool = False
) -> RawListing | None:
    classes = card.get("class", [])
    if any(c.removeprefix("realty-status-") in _UNAVAILABLE for c in classes):
        return None
    url = str(card.get("href", ""))
    match = _ID.search(url)
    if not match or not is_https_on_domain(url, DOMAIN):
        return None
    rooms = area = plot = None
    additional = card.select_one(".rid-additional")
    for part in (additional.get_text(strip=True) if additional else "").split(","):
        part = part.strip()
        if m := _ROOMS.match(part):
            rooms = int(_num(m.group(1)))
        elif m := _AREA_M2.match(part):
            area = _num(m.group(1))
        elif m := _ARES.match(part):
            plot = _num(m.group(1))
        elif m := _HECTARES.match(part):
            plot = _num(m.group(1)) * 100  # 1 ha = 100 ares
    place_tag = card.select_one(".rid-place")
    place = place_tag.get_text(strip=True) if place_tag else ""
    image = card.select_one(".realty-item-image[style]")
    bg = _BACKGROUND.search(str(image["style"])) if image else None
    thumb = urljoin(BASE, bg.group(1)) if bg else None
    return RawListing(
        source="capital",
        source_id=match.group(1),
        url=url,
        title=place,
        type=kind,
        price_eur=_price(card),
        area_m2=area,
        plot_ares=plot,
        rooms=rooms,
        address=_address(place, region, district),
        thumbnail_url=thumb
        if thumb and any(is_https_on_domain(thumb, host) for host in IMAGE_HOSTS)
        else None,
    )


class Capital:
    name = "capital"
    domain = DOMAIN
    image_hosts = IMAGE_HOSTS
    regions = frozenset(CITY_PATHS)

    def search_urls(
        self, types: tuple[ListingType, ...], region: str | None = "palanga"
    ) -> list[str]:
        return [
            BASE + path
            for table in (SEARCH_PATHS, DISTRICT_PATHS)  # the city first, then the district
            for t in types
            for path in table.get((region or "", t), ())
        ]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        if soup.select_one(".realty-items") is None:
            raise ValueError("capital.lt page has no results block (markup changed)")
        kind, region, district = _kind_of(page_url)
        listings: dict[str, RawListing] = {}
        cards = soup.select(".realty-items a.realty-item")
        for card in cards:
            if (
                parsed := _to_listing(card, kind, region, district)
            ) and parsed.source_id not in listings:
                listings[parsed.source_id] = parsed
        nxt = soup.select_one('a[rel="next"][href]')
        next_url = urljoin(page_url, str(nxt["href"])) if nxt else None
        if next_url and not is_https_on_domain(next_url, DOMAIN):
            next_url = None
        return list(listings.values()), next_url, len(cards)

    def listing_gone(self, html: str, source_id: str) -> str | None:
        """Link check: a `realty-status-<x>` class of THIS listing's object ("sold"/"rented" =
        gone). Cards of related ads (`<a href>`) are ignored, and a status element only counts
        when it belongs to the listing itself: it, an ancestor or a descendant is `id="item-<id>"`
        or links to `...-p<id>`. Checked 2026-12-05 on a live ALIVE detail page
        (detail_full_alive.html): its own object carries no status class, only the related-ad cards
        do (with other ids), so the answer is None. No ended/sold page was seen (no capital
        listing was marked removed), so the "sold" side stays UNVERIFIED against live markup."""
        soup = BeautifulSoup(html, "html.parser")
        own_id = f"item-{source_id}"
        own_link = re.compile(rf"-p{re.escape(source_id)}(?!\d)")
        for tag in soup.find_all(class_=re.compile(r"^realty-status-")):
            if tag.name == "a" and tag.get("href"):
                continue
            scope = [tag, *tag.parents]
            mine = any(t.get("id") == own_id for t in scope if hasattr(t, "get"))
            mine = mine or tag.find(id=own_id) is not None
            mine = mine or tag.find("a", href=own_link) is not None
            if not mine:
                continue
            for css in tag.get("class", []):
                state = css.removeprefix("realty-status-")
                if css.startswith("realty-status-") and state in _UNAVAILABLE:
                    return f"status: {state}"
            return None
        return None

    def parse_detail(self, html: str, listing: RawListing) -> RawListing:
        """Add the coordinates from the detail page's map script."""
        match = _POINT.search(html)
        if match is None:
            return listing
        lat, lon = float(match.group(1)), float(match.group(2))
        in_range = _LAT_RANGE[0] <= lat <= _LAT_RANGE[1] and _LON_RANGE[0] <= lon <= _LON_RANGE[1]
        if not (math.isfinite(lat) and math.isfinite(lon) and in_range):
            return listing
        return dataclasses.replace(listing, lat=lat, lon=lon)


SOURCE = Capital()
