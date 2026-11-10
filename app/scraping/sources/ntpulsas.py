"""ntpulsas.lt - "NT Pulsas", a Palanga real estate agency.

robots.txt (fetched 2026-11-10), `User-agent: *`: `Disallow: /tmp/` and `/admin/` only; the
category pages, `/psl=N` paths and detail pages are unrestricted. The bare domain redirects to
www.ntpulsas.lt, so all URLs use the www host (`domain` matches it as a subdomain).

Search URLs (the agency's for-sale categories; the trailing dash is part of the path):
    https://www.ntpulsas.lt/butai-       apartments
    https://www.ntpulsas.lt/namai-       houses
    https://www.ntpulsas.lt/sklypai-     land plots
Pagination: path suffix `/psl=N`, 15 cards per page; the next page is the link after
`a.page_nr_active`. There is NO Palanga landing page: the site's own filter is a POST form
(`select_miestas`), which we do not use. So the whole catalogue is crawled (about 10 apartment,
7 house and 14 land pages at the time of writing, roughly 31 loads per run at 3-6 s each) and
the listings of other towns (Klaipėda, Kretinga, Darbėnai, ...) are dropped by the runner's
polygon filter. They are deliberately NOT filtered in the parser: a results page made only of
other towns' listings would then look "empty although a next page exists" to the runner, which
treats that as a soft block. The cost is a few cached Nominatim lookups for those towns.

Data: server-rendered HTML cards (`div.colum`), no JSON-LD. A card has the title ("3k. butas,
Palanga Šviesos g."), a district line, price, area ("37m²") and, for land, the plot in ares
("12a"). The detail page carries no coordinates, so there is no `parse_detail`; the geocoder
works from street + district + town. Rooms exist only in apartment titles ("3k."). Cards of
sold objects (a `.btn_parduotas` ribbon, as on the sister site kurortont.lt) are skipped; no
sold card was visible when the fixtures were saved, so that branch is covered synthetically.
Thumbnails are relative `images_mod/...` URLs on the main domain, from a CSS background image.
"""

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from app.core.urls import is_https_on_domain
from app.scraping.base import ListingType, RawListing

DOMAIN = "ntpulsas.lt"
BASE = f"https://www.{DOMAIN}"
SEARCH_PATHS: dict[ListingType, str] = {
    "apartment": "/butai-",
    "house": "/namai-",
    "land": "/sklypai-",
}

_ID = re.compile(r"/objekto-informacija/(\d+)-")
_NUMBER = r"(\d+(?:[.,]\d+)?)"
_AREA_M2 = re.compile(rf"^{_NUMBER}\s*m²$")
_ARES = re.compile(rf"^{_NUMBER}\s*a$")
_HECTARES = re.compile(rf"^{_NUMBER}\s*ha$")
_ROOMS = re.compile(r"^(\d+)k\.")
_BACKGROUND = re.compile(r"url\(\s*['\"]?([^'\")]+)")
_SPACES = re.compile(r"\s+")
_MUNICIPALITY_SUFFIXES = ("r.", "m.", "sav.")


def _num(text: str) -> float:
    return float(text.replace(",", "."))


def _kind_of(page_url: str) -> ListingType:
    first_segment = urlsplit(page_url).path.strip("/").split("/")[0]
    for kind, path in SEARCH_PATHS.items():
        if first_segment == path.strip("/"):
            return kind
    raise ValueError(f"not an ntpulsas category url: {page_url[:200]}")


def _address(title: str, district: str) -> str | None:
    """'3k. butas,  Palanga Šviesos g.' + 'Monciškės' -> 'Šviesos g., Monciškės, Palanga'.
    After the first comma the title reads '<town> <street>' (the town is one word; villages
    may have no street). A municipality prefix of two words ('Kretingos r.', 'Klaipėdos r.')
    is followed by the settlement, then the street; 'Palangos m.' is Palanga itself. The
    district line is kept unless it is a generic city quarter such as 'Centras' or
    'Senamiestis (Senoji Palanga)', which geocoders do not know."""
    _, _, rest = title.partition(",")
    words = _SPACES.sub(" ", rest).strip().split(" ")
    if len(words) >= 2 and words[1] in _MUNICIPALITY_SUFFIXES:
        municipality, after = " ".join(words[:2]), words[2:]
        if municipality == "Palangos m.":
            places, street = ["Palanga"], " ".join(after)
        else:
            places, street = [after[0] if after else "", municipality], " ".join(after[1:])
    else:
        places, street = [words[0]], " ".join(words[1:])
    parts = [street]
    if district and "(" not in district and district != "Centras":
        parts.append(district)
    parts.extend(places)
    unique: list[str] = []
    for part in parts:
        if part and part not in unique:
            unique.append(part)
    return ", ".join(unique) or None


def _to_listing(card: Tag, kind: ListingType) -> RawListing | None:
    link = card.select_one("a[href]")
    if link is None or card.select_one(".btn_parduotas"):
        return None
    url = urljoin(BASE + "/", str(link["href"]))
    match = _ID.search(url)
    if not match or not is_https_on_domain(url, DOMAIN):
        return None
    title_tag = card.select_one(".ssf_title")
    title = _SPACES.sub(" ", title_tag.get_text(" ", strip=True)) if title_tag else ""
    district_tag = card.select_one(".ssf_description_inline3")
    district = district_tag.get_text(strip=True) if district_tag else ""
    price_tag = card.select_one(".ssf_price")
    digits = re.sub(r"\D", "", price_tag.get_text()) if price_tag else ""
    area = plot = None
    for cell in card.select(".ssf_description_inline2"):
        text = cell.get_text(strip=True)
        if m := _AREA_M2.match(text):
            area = _num(m.group(1))
        elif m := _ARES.match(text):
            plot = _num(m.group(1))
        elif m := _HECTARES.match(text):
            plot = _num(m.group(1)) * 100
    if kind == "land":
        area = None  # a plot has no building area; for houses "37m²" is the building
    rooms = None
    if kind == "apartment" and (m := _ROOMS.match(title)):
        rooms = int(m.group(1))
    photo = card.select_one(".ssf_photo[style]")
    bg = _BACKGROUND.search(str(photo["style"])) if photo else None
    thumb = urljoin(BASE + "/", bg.group(1)) if bg else None
    return RawListing(
        source="ntpulsas",
        source_id=match.group(1),
        url=url,
        title=title,
        type=kind,
        price_eur=int(digits) if digits else None,
        area_m2=area,
        plot_ares=plot if kind in ("land", "house") else None,  # a house card may show its plot
        rooms=rooms,
        address=_address(title, district),
        thumbnail_url=thumb if thumb and is_https_on_domain(thumb, DOMAIN) else None,
    )


class Ntpulsas:
    name = "ntpulsas"
    domain = DOMAIN
    image_hosts = (DOMAIN,)  # thumbnails live under /images_mod/ on the same host
    # A Palanga agency whose catalogue also holds Klaipeda-area and Curonian Spit objects. It has
    # no city filter, so it is crawled once per run for all regions (region_agnostic) and the
    # runner assigns each listing's region from its address/coordinates.
    regions = frozenset({"palanga", "klaipeda", "neringa"})
    region_agnostic = True

    def search_urls(self, types: tuple[ListingType, ...], region: str | None = None) -> list[str]:
        if region is not None and region not in self.regions:
            return []
        return [BASE + SEARCH_PATHS[t] for t in types if t in SEARCH_PATHS]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        if soup.select_one(".new_products_container") is None:
            raise ValueError("ntpulsas page has no results (markup changed)")
        kind = _kind_of(page_url)
        listings: dict[str, RawListing] = {}
        # ".ssf_title" marks a listing card ("div.colum" is a generic grid cell)
        cards = [card for card in soup.select("div.colum") if card.select_one(".ssf_title")]
        for card in cards:
            if (parsed := _to_listing(card, kind)) and parsed.source_id not in listings:
                listings[parsed.source_id] = parsed
        next_url = None
        active = soup.select_one(".puslapiai a.page_nr_active")
        following = active.find_next_sibling("a") if active else None
        if following is not None and following.get("href"):
            candidate = urljoin(page_url, str(following["href"]))
            if is_https_on_domain(candidate, DOMAIN):
                next_url = candidate
        return list(listings.values()), next_url, len(cards)


SOURCE = Ntpulsas()
