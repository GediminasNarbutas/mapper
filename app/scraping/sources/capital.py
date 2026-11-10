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
We never use the `per_page` option the page offers (a facet-like query parameter).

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

from app.core.urls import is_https_on_domain
from app.scraping.base import ListingType, RawListing

DOMAIN = "capital.lt"
BASE = f"https://www.{DOMAIN}"
_PREFIX = "/lt/nekilnojamas-turtas/pirkti/palangos-m-sav/palanga"
SEARCH_PATHS: dict[ListingType, tuple[str, ...]] = {
    "apartment": (f"{_PREFIX}/butai",),
    "house": (f"{_PREFIX}/namai", f"{_PREFIX}/kotedzai"),
    "land": (f"{_PREFIX}/sklypai",),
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


def _kind_of(page_url: str) -> ListingType:
    path = urlsplit(page_url).path.rstrip("/")
    for kind, paths in SEARCH_PATHS.items():
        if path in paths:
            return kind
    raise ValueError(f"not a capital.lt category url: {page_url[:200]}")


def _address(place: str) -> str | None:
    """'Palangos m. sav., Palangos m., Kunigiškės, Vaivorykštės g.' -> 'Vaivorykštės g.,
    Kunigiškės, Palanga'. Parts after the municipality and the "Palangos m." unit are the
    settlement (optional) and the street; Palanga is appended as the town the geocoder knows."""
    parts = [p.strip() for p in place.split(",") if p.strip()]
    local = [p for p in parts[2:] if p != "Palanga"]
    if len(parts) < 3 or not local:
        return "Palanga" if "Palang" in place else None
    return ", ".join([*reversed(local), "Palanga"])


def _price(card: Tag) -> int | None:
    strong = card.select_one(".realty-item-price strong")
    digits = re.sub(r"\D", "", strong.get_text()) if strong else ""
    return int(digits) if digits else None


def _to_listing(card: Tag, kind: ListingType) -> RawListing | None:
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
        address=_address(place),
        thumbnail_url=thumb
        if thumb and any(is_https_on_domain(thumb, host) for host in IMAGE_HOSTS)
        else None,
    )


class Capital:
    name = "capital"
    domain = DOMAIN
    image_hosts = IMAGE_HOSTS

    def search_urls(self, types: tuple[ListingType, ...]) -> list[str]:
        return [BASE + path for t in types for path in SEARCH_PATHS.get(t, ())]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        if soup.select_one(".realty-items") is None:
            raise ValueError("capital.lt page has no results block (markup changed)")
        kind = _kind_of(page_url)
        listings: dict[str, RawListing] = {}
        cards = soup.select(".realty-items a.realty-item")
        for card in cards:
            if (parsed := _to_listing(card, kind)) and parsed.source_id not in listings:
                listings[parsed.source_id] = parsed
        nxt = soup.select_one('a[rel="next"][href]')
        next_url = urljoin(page_url, str(nxt["href"])) if nxt else None
        if next_url and not is_https_on_domain(next_url, DOMAIN):
            next_url = None
        return list(listings.values()), next_url, len(cards)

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
