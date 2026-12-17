"""rinka.lt - a national classifieds site (cars, real estate, ...). Private sellers and agents.

robots.txt (re-read 2026-12-18): only Cloudflare's commented "content signals" notice, no
`User-agent` / `Disallow` lines and no actual Content-Signal directives, so nothing restricts
any path or query string used below (on 2026-11-10 it read `User-agent: *`, `Disallow:` empty).

The site was rebuilt (Next.js) in 2026-12: the `cities[]=<id>` query filter is now IGNORED (it
lists all of Lithuania, 320 flats), the city is a path prefix slug instead (the site's own search
bar builds `/<city-slug>/<category path>`). Slugs (`CITY_SLUGS`) seen in the site's own page data
on 2026-12-18: palanga (id 89), kaunas, vilnius, klaipeda, siauliai, panevezys; `kauno-r`
(district) was loaded live (2026-12-18). `vilniaus-r` and `neringa` are pattern-derived, NOT
loaded. A page whose `input[name=city]` is empty means the site ignored the city: `parse_list`
raises instead of walking the whole country.
Search URLs (Palanga includes Šventoji, Monciškės, Kunigiškės: the card says "Palanga" and the
detail page the settlement):
    /palanga/nekilnojamojo-turto-skelbimai/parduodami-butai?per_page=24    apartments
    /palanga/nekilnojamojo-turto-skelbimai/parduodami-namai?per_page=24    houses, cottages
    /palanga/nekilnojamojo-turto-skelbimai/parduodami-sklypai?per_page=24  land
`per_page=24` is an option the site offers itself (default is 12); it halves the page loads.

Kaunas and Vilnius also search their district municipality (`kauno-r`, `vilniaus-r`); the city
URLs come first, then the district's. District cards (recognised by the first path segment) get
"Kauno r." / "Vilniaus r." in their address, and `parse_detail` keeps that town: with the city
name Nominatim misses and the listing would sit at the city centre.

Pagination: there is no `rel="next"` any more; the next link is an `<a href>` reading "Pirmyn >"
inside `ul.pagging`, whose `page` value must be above the current page. Only its presence is used
as a "there is more" signal; the next URL is built from the current one (same path and query,
page + 1).

Data: server-rendered cards `#adsBlock > .ad` (schema.org Product microdata). The link is an empty
`a.ad-hit` with a RELATIVE href (`/skelbimas/<slug>-id-<digits>`), the title is `span.title`,
`span.price` is "85000 €" ("85000,00 €" before the rebuild) or "Nenurodyta", `span.city`. The page
also may have a "newest ads" strip outside `#adsBlock` with unfiltered ads; it is ignored.
Cards carry no area, rooms or street, so
`parse_detail` reads the detail page's attribute list (`dl dt/dd`): area, rooms, plot, settlement
and street. There are no coordinates anywhere; the geocoder works from the street and settlement.
Detail pages also hold the seller's phone and name; the parser never reads them.

A region with no ads in a category gets a page WITHOUT `#adsBlock`: `section.ads-listing` holds
`.alert` "Skelbimų nerasta." and the header says "Rasta 0 skelbimų" (HTML comments split the
number from the words; get_text skips them; fixture
list_land_neringa_empty.html). A page whose `#adsBlock` is present but has no cards and says the
same also counts. `parse_list` raises `NoResults` for it (the runner treats that as a genuine
empty result); any other page without `#adsBlock` still raises (markup changed or blocked).

Wanted ads ("perku", "ieškau") and rentals that slip into a sale category are skipped by title.
"""

import dataclasses
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from app.core.regions import REGIONS, names_district
from app.core.urls import is_https_on_domain
from app.scraping.base import ListingType, NoResults, RawListing

DOMAIN = "rinka.lt"
BASE = f"https://www.{DOMAIN}"
_CATEGORY = "/nekilnojamojo-turto-skelbimai"
# rinka's own city path slugs (see the module docstring for what was verified live).
CITY_SLUGS: dict[str, str] = {
    "palanga": "palanga",
    "neringa": "neringa",
    "vilnius": "vilnius",
    "kaunas": "kaunas",
    "klaipeda": "klaipeda",
    "siauliai": "siauliai",
    "panevezys": "panevezys",
}
# Kauno r. sav. and Vilniaus r. sav.: listing cards name their own place; the parser only uses
# the page's first path segment to tag district cards with the district town ("Kauno r."), which
# keeps them out of the city centre when geocoding fails.
DISTRICT_SLUGS: dict[str, str] = {"kaunas": "kauno-r", "vilnius": "vilniaus-r"}
SEARCH_PATHS: dict[ListingType, str] = {
    "apartment": f"{_CATEGORY}/parduodami-butai",
    "house": f"{_CATEGORY}/parduodami-namai",
    "land": f"{_CATEGORY}/parduodami-sklypai",
}

_KNOWN_CITY_SLUGS = frozenset((*CITY_SLUGS.values(), *DISTRICT_SLUGS.values()))
_ID = re.compile(r"-id-(\d+)$")
_NUMBER = r"(\d+(?:[.,]\d+)?)"
_TITLE_AREA = re.compile(rf"{_NUMBER}\s*kv\.?\s?m", re.IGNORECASE)
_TITLE_ROOMS = re.compile(r"(?<![\d-])(\d)\s*k(?:ambari|\.|,)", re.IGNORECASE)
_UNWANTED_TITLE = re.compile(r"^\s*(perku|perkame|ie[šs]kau|nuomo|išnuom|isnuom)", re.IGNORECASE)


def _num(text: str) -> float:
    return float(text.replace(",", "."))


def _kind_of(page_url: str) -> ListingType:
    """The category, from a path like `/kaunas/nekilnojamojo-turto-skelbimai/parduodami-butai`."""
    segments = urlsplit(page_url).path.strip("/").split("/")
    if len(segments) == 3 and segments[0] in _KNOWN_CITY_SLUGS:
        path = f"/{segments[1]}/{segments[2]}"
        for kind, known in SEARCH_PATHS.items():
            if path == known:
                return kind
    raise ValueError(f"not a rinka.lt category url: {page_url[:200]}")


def _price(card: Tag) -> int | None:
    tag = card.select_one(".price")
    # "85000,00 €": digits before the decimal comma; "Nenurodyta" has none.
    match = re.match(r"\s*(\d[\d\s]*)", tag.get_text() if tag else "")
    return int(re.sub(r"\s", "", match.group(1))) if match else None


def _district_town(page_url: str) -> str | None:
    """ "Kauno r." when `page_url` is a district's path, else None."""
    first = urlsplit(page_url).path.strip("/").split("/")[0]
    for region, slug in DISTRICT_SLUGS.items():
        if first == slug:
            return REGIONS[region].district_town
    return None


def _to_listing(card: Tag, kind: ListingType, district: str | None = None) -> RawListing | None:
    link = card.select_one("a.ad-hit[href]")
    title_tag = card.select_one(".title")
    if link is None or title_tag is None:
        return None
    url = urljoin(BASE, str(link["href"]))  # the site's links are relative
    match = _ID.search(urlsplit(url).path.rstrip("/"))  # not the query or fragment
    if not match or not is_https_on_domain(url, DOMAIN):
        return None
    title = " ".join(title_tag.get_text().split())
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
        address=_with_district(city.get_text(strip=True) if city else None, district),
        thumbnail_url=thumb,
    )


def _with_district(address: str | None, district: str | None) -> str | None:
    """A card of a district search names the district, so a failed geocode never shows it in
    the city: "Garliava" -> "Garliava, Kauno r."."""
    if district is None:
        return address
    return ", ".join(dict.fromkeys(p for p in (address, district) if p))


def _next_page_url(page_url: str) -> str:
    """Same path and query, page + 1."""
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


def _page_of(url: str) -> int:
    values = [v for k, v in parse_qsl(urlsplit(url).query) if k == "page" and v.isdigit()]
    return int(values[0]) if values else 1


def _has_next_link(soup: BeautifulSoup, page_url: str) -> bool:
    """A "Pirmyn >" link in the pagination list that leads to a LATER page. A text-only, href-less
    (disabled) or backward link, or one outside `ul.pagging`, does not count."""
    current = _page_of(page_url)
    return any(
        a.get_text(strip=True).startswith("Pirmyn") and _page_of(str(a["href"])) > current
        for a in soup.select("ul.pagging a[href]")
    )


class Rinka:
    name = "rinka"
    domain = DOMAIN
    regions = frozenset(CITY_SLUGS)

    def search_urls(
        self, types: tuple[ListingType, ...], region: str | None = "palanga"
    ) -> list[str]:
        slugs = [s for s in (CITY_SLUGS.get(region or ""), DISTRICT_SLUGS.get(region or "")) if s]
        return [
            f"{BASE}/{slug}{SEARCH_PATHS[t]}?per_page=24"
            for slug in slugs  # the city first, then the district
            for t in types
            if t in SEARCH_PATHS
        ]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        city_field = soup.select_one("input[name=city]")
        if city_field is not None and not str(city_field.get("value") or "").strip():
            # The failure of 2026-12: the site ignored the (old) city filter and listed the whole
            # country. Fail visibly instead of crawling it.
            raise ValueError(
                f"rinka.lt ignored the city filter (city field empty) {page_url[:200]}"
            )
        block = soup.select_one("#adsBlock")
        if block is None or not block.select(":scope > .ad"):
            if _is_no_results_page(soup):
                raise NoResults(f"rinka.lt shows its no-results page for {page_url[:200]}")
            if block is None:
                raise ValueError("rinka.lt page has no #adsBlock (markup changed)")
        kind = _kind_of(page_url)
        district = _district_town(page_url)
        listings: dict[str, RawListing] = {}
        cards = block.select(":scope > .ad")
        for card in cards:
            if (parsed := _to_listing(card, kind, district)) and parsed.source_id not in listings:
                listings[parsed.source_id] = parsed
        next_url = _next_page_url(page_url) if _has_next_link(soup, page_url) else None
        return list(listings.values()), next_url, len(cards)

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
        # A listing found by a district search (its card address ends in "Kauno r.") or whose
        # "Miestas / Rajonas" names the district gets the district town, not the city.
        district = REGIONS[listing.region].district_town if listing.region in REGIONS else None
        if district and (
            names_district(listing.address) or names_district(attrs.get("Miestas / Rajonas"))
        ):
            town = district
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
