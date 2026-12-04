"""rinka.lt - a national classifieds site (cars, real estate, ...). Private sellers and agents.

robots.txt (fetched 2026-11-10), `User-agent: *`: `Disallow:` (empty = everything allowed).
No restrictions on the paths or query strings used below.

Regions: other cities use their own ids (`CITY_IDS`), read from rinka's filter markup.
Search URLs (category path + the site's own city filter; Palanga is city id 89 and includes
Šventoji, Monciškės, Kunigiškės: the card says "Palanga" and the detail page the settlement):
    /nekilnojamojo-turto-skelbimai/parduodami-butai?cities[]=89&per_page=24    apartments
    /nekilnojamojo-turto-skelbimai/parduodami-namai?cities[]=89&per_page=24    houses, cottages
    /nekilnojamojo-turto-skelbimai/parduodami-sklypai?cities[]=89&per_page=24  land
At the time of writing 71 apartments, 17 houses, 2 plots: about 6 page loads for a run.
`per_page=24` is an option the site offers itself (default is 12); it halves the page loads.

Pagination gotcha: the page's own `rel="next"` / page links point at `?query=*&page=N` WITHOUT the
city filter, which would silently walk the whole country (hundreds of pages). The parser only uses
the presence of `rel="next"` as a "there is more" signal and builds the next URL itself from the
current one (same query, page + 1).

Data: server-rendered cards `#adsBlock > .ad` (schema.org Product microdata for url, name, image;
`span.price` "85000,00 €" or "Nenurodyta"; `span.city`). The page also has a "newest ads" strip
outside `#adsBlock` with unfiltered ads; it is ignored. Cards carry no area, rooms or street, so
`parse_detail` reads the detail page's attribute list (`dl dt/dd`): area, rooms, plot, settlement
and street. There are no coordinates anywhere; the geocoder works from the street and settlement.
Detail pages also hold the seller's phone and name; the parser never reads them.

A region with no ads in a category gets a page WITHOUT `#adsBlock`: `section.ads-listing` holds
`.alert` "Skelbimų nerasta." and the header says "Rasta 0 skelbimų" (fixture
list_land_neringa_empty.html). `parse_list` raises `NoResults` for it (the runner treats that as
a genuine empty result); any other page without `#adsBlock` still raises (markup changed or
blocked).

Wanted ads ("perku", "ieškau") and rentals that slip into a sale category are skipped by title.
"""

import dataclasses
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from app.core.regions import REGIONS
from app.core.urls import is_https_on_domain
from app.scraping.base import ListingType, NoResults, RawListing

DOMAIN = "rinka.lt"
BASE = f"https://www.{DOMAIN}"
_CATEGORY = "/nekilnojamojo-turto-skelbimai"
# rinka's own city ids, from the filter markup of its apartments page (2026-11-10): Alytus 6,
# Kaunas 21, Klaipeda 58, Panevezys 38, Siauliai 48, Vilnius 2 (popular cities) and Neringa 96,
# Palanga 89 (autocomplete list). A Kaunas page (cities[]=21) was loaded and parsed.
CITY_IDS: dict[str, int] = {
    "palanga": 89,
    "neringa": 96,
    "vilnius": 2,
    "kaunas": 21,
    "klaipeda": 58,
    "siauliai": 48,
    "panevezys": 38,
}
SEARCH_PATHS: dict[ListingType, str] = {
    "apartment": f"{_CATEGORY}/parduodami-butai",
    "house": f"{_CATEGORY}/parduodami-namai",
    "land": f"{_CATEGORY}/parduodami-sklypai",
}

_ID = re.compile(r"-id-(\d+)$")
_NUMBER = r"(\d+(?:[.,]\d+)?)"
_TITLE_AREA = re.compile(rf"{_NUMBER}\s*kv\.?\s?m", re.IGNORECASE)
_TITLE_ROOMS = re.compile(r"(?<![\d-])(\d)\s*k(?:ambari|\.|,)", re.IGNORECASE)
_UNWANTED_TITLE = re.compile(r"^\s*(perku|perkame|ie[šs]kau|nuomo|išnuom|isnuom)", re.IGNORECASE)


def _num(text: str) -> float:
    return float(text.replace(",", "."))


def _kind_of(page_url: str) -> ListingType:
    path = urlsplit(page_url).path.rstrip("/")
    for kind, known in SEARCH_PATHS.items():
        if path == known:
            return kind
    raise ValueError(f"not a rinka.lt category url: {page_url[:200]}")


def _price(card: Tag) -> int | None:
    tag = card.select_one(".price")
    # "85000,00 €": digits before the decimal comma; "Nenurodyta" has none.
    match = re.match(r"\s*(\d[\d\s]*)", tag.get_text() if tag else "")
    return int(re.sub(r"\s", "", match.group(1))) if match else None


def _to_listing(card: Tag, kind: ListingType) -> RawListing | None:
    link = card.select_one("a.title[href]")
    if link is None:
        return None
    url = str(link["href"])
    match = _ID.search(url)
    if not match or not is_https_on_domain(url, DOMAIN):
        return None
    title = " ".join(link.get_text().split())
    if _UNWANTED_TITLE.search(title):
        return None
    # Cards have no attribute list; the title often says "65 kv.m." / "2 kambarių". The detail
    # page (parse_detail) overrides these with the authoritative values.
    area = rooms = None
    if kind != "land" and (m := _TITLE_AREA.search(title)):
        area = _num(m.group(1))
    if kind == "apartment" and (m := _TITLE_ROOMS.search(title)):
        rooms = int(m.group(1))
    city = card.select_one(".city")
    img = card.select_one("img[src]")
    thumb = urljoin(BASE, str(img["src"])) if img else None
    if thumb and ("/img/default/" in thumb or not is_https_on_domain(thumb, DOMAIN)):
        thumb = None  # the site's grey "no photo" placeholder, or a foreign host
    return RawListing(
        source="rinka",
        source_id=match.group(1),
        url=url,
        title=title,
        type=kind,
        price_eur=_price(card),
        area_m2=area,
        rooms=rooms,
        address=city.get_text(strip=True) if city else None,
        thumbnail_url=thumb,
    )


def _next_page_url(page_url: str) -> str:
    """Same query, page + 1. The page's own next link drops the city filter (see docstring)."""
    parts = urlsplit(page_url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    page = next((int(v) for k, v in query if k == "page" and v.isdigit()), 1)
    query = [(k, v) for k, v in query if k != "page"] + [("page", str(page + 1))]
    return urlunsplit(parts._replace(query=urlencode(query)))


def _attributes(soup: BeautifulSoup) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for dl in soup.select(".attributesBlock dl"):
        dt, dd = dl.find("dt"), dl.find("dd")
        if dt and dd:
            attrs[dt.get_text(strip=True).rstrip(":").strip()] = " ".join(dd.get_text().split())
    return attrs


def _is_no_results_page(soup: BeautifulSoup) -> bool:
    """The site's own "nothing found" page (see module docstring), not a changed layout."""
    section = soup.select_one("section.ads-listing")
    if section is None:
        return False
    if any(
        "skelbimų nerasta" in " ".join(a.get_text().split()).lower()
        for a in section.select(".alert")
    ):
        return True
    return re.search(r"Rasta\s+0\s+skelbim", " ".join(section.get_text().split())) is not None


class Rinka:
    name = "rinka"
    domain = DOMAIN
    regions = frozenset(CITY_IDS)

    def search_urls(
        self, types: tuple[ListingType, ...], region: str | None = "palanga"
    ) -> list[str]:
        city = CITY_IDS.get(region or "")
        if city is None:
            return []
        query = f"cities%5B%5D={city}&per_page=24"
        return [f"{BASE}{SEARCH_PATHS[t]}?{query}" for t in types if t in SEARCH_PATHS]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        block = soup.select_one("#adsBlock")
        if block is None:
            if _is_no_results_page(soup):
                raise NoResults(f"rinka.lt shows its no-results page for {page_url[:200]}")
            raise ValueError("rinka.lt page has no #adsBlock (markup changed)")
        kind = _kind_of(page_url)
        listings: dict[str, RawListing] = {}
        cards = block.select(":scope > .ad")
        for card in cards:
            if (parsed := _to_listing(card, kind)) and parsed.source_id not in listings:
                listings[parsed.source_id] = parsed
        has_next = soup.select_one('a[rel="next"]') is not None
        return list(listings.values()), _next_page_url(page_url) if has_next else None, len(cards)

    def parse_detail(self, html: str, listing: RawListing) -> RawListing:
        """Area, rooms, plot and a street-level address from the attribute list."""
        attrs = _attributes(BeautifulSoup(html, "html.parser"))

        def number(*keys: str) -> float | None:
            for key in keys:
                if (m := re.match(_NUMBER, attrs.get(key, ""))) is not None:
                    return _num(m.group(1))
            return None

        area = number("Bendras plotas, m²", "Gyvenamasis plotas, m²")
        plot = number("Sklypo plotas arais", "Žemės sklypas")
        rooms = number("Kambarių skaičius")
        # "Miestas / Rajonas" reads "Palanga / Šventoji"; the settlement field is the finer one.
        place = attrs.get("Mikrorajonas / Gyvenvietė") or attrs.get("Miestas / Rajonas", "")
        street = attrs.get("Gatvė", "")
        settlement = place.split("/")[-1].strip()
        town = REGIONS[listing.region].town if listing.region in REGIONS else "Palanga"
        parts = [p for p in (street, settlement, town) if p]
        address = ", ".join(dict.fromkeys(parts)) if street or settlement else None
        return dataclasses.replace(
            listing,
            # a plot has no building area; ignore any area-like attribute on land listings
            area_m2=listing.area_m2
            if listing.type == "land"
            else (area if area is not None else listing.area_m2),
            plot_ares=plot if plot is not None else listing.plot_ares,
            rooms=int(rooms) if rooms is not None else listing.rooms,
            address=address or listing.address,
        )


SOURCE = Rinka()
