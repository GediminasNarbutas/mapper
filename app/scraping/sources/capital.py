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
`.../pirkti/kauno-r-sav/butai`. Houses and land of Kauno r. and all three categories of
Vilniaus r. were then loaded as `.../pirkti/<district>/<category>` (200, 20 cards, `rel="next"`);
see `DISTRICT_PATHS`. A district card's address is "<street>, <village>, <district> r."
(`Region.district_town`).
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
from app.scraping.base import ListingType, NoResults, RawListing

DOMAIN = "capital.lt"
BASE = f"https://www.{DOMAIN}"
_ROOT = "/lt/nekilnojamas-turtas/pirkti"
# <municipality>/<city> path of each region. Kaunas was loaded live (2026-11-10: "Parduodami butai
# Kaune"); vilniaus-m-sav/vilnius and klaipedos-m-sav/klaipeda are links on that page. Loaded
# live on 2026-12-06 (owner-supplied link for Neringa): siauliu-m-sav/siauliai/butai (12 cards,
# "Parduodami butai Šiauliuose") and panevezio-m-sav/panevezys/butai (12 cards). Neringa is a
# municipality without a city level: neringos-sav/{butai,namai,sklypai} (20 flats, 7 houses, all
# "Neringos sav., Neringos m., <street>"; land was an empty search). Only the flat page of Šiauliai
# and Panevėžys was loaded, the other categories follow the same pattern.
CITY_PATHS: dict[str, str] = {
    "palanga": "palangos-m-sav/palanga",
    "neringa": "neringos-sav",
    "vilnius": "vilniaus-m-sav/vilnius",
    "kaunas": "kauno-m-sav/kaunas",
    "klaipeda": "klaipedos-m-sav/klaipeda",
    "siauliai": "siauliu-m-sav/siauliai",
    "panevezys": "panevezio-m-sav/panevezys",
}
# Category pages never loaded live, so not requested (Neringa's cottages).
_NOT_LOADED = {("neringa", "kotedzai")}
CATEGORIES: dict[ListingType, tuple[str, ...]] = {
    "apartment": ("butai",),
    "house": ("namai", "kotedzai"),
    "land": ("sklypai",),
}
SEARCH_PATHS: dict[tuple[str, ListingType], tuple[str, ...]] = {
    (region, kind): tuple(
        f"{_ROOT}/{city}/{category}"
        for category in categories
        if (region, category) not in _NOT_LOADED
    )
    for region, city in CITY_PATHS.items()
    for kind, categories in CATEGORIES.items()
}
# District municipality pages, all loaded live on 2026-12-05. Kauno r. apartments keep the
# category-first form the site redirected to; the others are "<district>/<category>". No cottage
# district page was loaded, so none is requested. The city URLs come first in `search_urls`.
DISTRICT_PATHS: dict[tuple[str, ListingType], tuple[str, ...]] = {
    ("kaunas", "apartment"): (f"{_ROOT}/butai/kauno-r-sav",),
    ("kaunas", "house"): (f"{_ROOT}/kauno-r-sav/namai",),
    ("kaunas", "land"): (f"{_ROOT}/kauno-r-sav/sklypai",),
    ("vilnius", "apartment"): (f"{_ROOT}/vilniaus-r-sav/butai",),
    ("vilnius", "house"): (f"{_ROOT}/vilniaus-r-sav/namai",),
    ("vilnius", "land"): (f"{_ROOT}/vilniaus-r-sav/sklypai",),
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
_NO_ADS = "Objektų nerasta"  # the results block of an empty search (loaded: Neringa land)
# Beginnings of the "Statusas" values of an ended listing (Parduotas/Parduota, Išnuomotas/...).
_ENDED_STATUS = {"parduot": "sold", "išnuomot": "rented"}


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
        empty = soup.select_one(".realty-items .realty-no-items")
        if not soup.select(".realty-items a.realty-item") and empty and _NO_ADS in empty.get_text():
            raise NoResults(f"capital.lt has no ads for {page_url[:200]}")  # e.g. Neringa land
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
        """Link check: the detail page of an ended listing still answers 200 with an ordinary
        title. It says so in the "Statusas" row of the info table ("Aktyvus" when alive,
        "Parduotas" when sold) and in a sticker on the photos; both were read from live pages on
        2026-12-05 (detail_full_alive.html, detail_gone_sold.html). "Rezervuotas" is not an end.
        Related-ad cards carry hidden "Parduota" labels, so that block is dropped first."""
        soup = BeautifulSoup(html, "html.parser")
        for related in soup.select(".realty-similars"):
            related.decompose()
        for row in soup.select("tr.realty-info-line"):
            cells = row.find_all("td")
            if len(cells) < 2 or cells[0].get_text(strip=True) != "Statusas":
                continue
            value = cells[1].get_text(strip=True).lower()
            for stem, state in _ENDED_STATUS.items():
                if value.startswith(stem):
                    return f"status: {state}"
        if soup.select_one(".realty-sticker-sold") is not None:
            return "status: sold"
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
