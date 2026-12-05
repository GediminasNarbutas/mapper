"""kampas.lt - a national real estate classifieds site (agencies and private sellers).

robots.txt (fetched 2026-11-10), `User-agent: *`: `Disallow: /prisijungti`, `/registruotis`,
`/isiminti-skelbimai`, `/issaugotos-paieskos`, and `Disallow: *?*` with `Allow: *?page=*`. So every
query string is forbidden EXCEPT `?page=N`; no price/room/region facets may be used. The site has
region landing pages in the path, which is all we need (no query strings besides `?page=N`):
    /butai-palangoje        apartments
    /namai-palangoje        houses and cottages
    /sodo-namai-palangoje   garden houses (one or two ads; a separate category on the site)
    /sklypai-palangoje      land
Other regions use their locative slug (`CITY_SLUGS`): kaune, vilniuje, klaipedoje, siauliuose,
panevezyje, neringoje. The slugs were read from the links on a live Kaunas page (2026-11-10); the
Kaunas apartments page itself was loaded and parsed. House/land pages of the other cities are
derived from the same pattern.
Kaunas and Vilnius also include their district municipality (`DISTRICT_SLUGS`): the links
`/butai-kauno-rajone` and `/butai-vilniaus-rajone` were read from the live Kaunas page (2026-12-05).
The same day `/namai-kauno-rajone` and `/sklypai-kauno-rajone` were each loaded once (200, "Kauno r.
sav., <village>, <street>" cards, `?page=N`); their pages link `/namai-vilniaus-rajone` and
`/sklypai-vilniaus-rajone`, which were not loaded. Garden houses (`/sodo-namai-...`) have no
district page requested. City pages come first, then the district's; district cards get "Kauno r." /
"Vilniaus r." as address town, and the "<district> sav." prefix of the card is dropped.
`/sodybos-palangoje` (homesteads) exists but was empty at the time of writing and is not requested.
"Palangoje" covers Palanga, Šventoji, Monciškės, Kunigiškės and Vanagupė (the card says which).
Pagination: `?page=N`, 18 ads per page; the "next" button stays on the last page but is `disabled`
and points to itself. At the time of writing 239 apartments (14 pages), about 7 pages of houses
and 5 of land: about 28 page loads per run, so SCRAPE_MAX_PAGES (per type) matters here.

Data: Nuxt server-rendered cards `.k-classifieds-list-main > [data-testid=listing-card-<id>]` with
the settlement and street, price, and attribute labels ("64 m²", "3 kmb.", "10 a" plot in ares,
"2.466 ha", while "2 a." / "3/3 a." are FLOORS, not area). Only cards inside `-main` are used:
the last page also shows a few unrelated "other ads" cards outside it. There are no coordinates in
the cards. The detail page has them in the Nuxt state script `window.__NUXT__=(function(a,b,...){
...coordinates:{lng:ac,lat:ad}...}(null,true,...))`: minified, so the values are parameter names
resolved against the call arguments that follow the function body. Beware: the related-ads part
of the same payload spells `{lat:..,lon:..}` with the two values SWAPPED; only the
`{lng:..,lat:..}` form of the page's own ad is used. Detail pages also carry the broker's name
and phone (JSON-LD `telephone`, description text); the parser never reads them.

Thumbnails live on i.kampas.lt (a subdomain of the site's own domain).
"""

import dataclasses
import json
import math
import re
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from app.core.regions import REGIONS, in_any_box
from app.core.urls import is_https_on_domain
from app.scraping.base import ListingType, RawListing

DOMAIN = "kampas.lt"
BASE = f"https://www.{DOMAIN}"
# Category path prefixes; the region's locative slug is appended ("/butai-" + "kaune").
CATEGORY_PREFIXES: dict[ListingType, tuple[str, ...]] = {
    "apartment": ("/butai-",),
    "house": ("/namai-", "/sodo-namai-"),
    "land": ("/sklypai-",),
}
# Locative slugs: Kaunas page links on 2026-11-10 list /butai-kaune, -vilniuje, -klaipedoje,
# -siauliuose, -panevezyje, -neringoje (and -palangoje from v1). Houses/land use the same slugs.
CITY_SLUGS: dict[str, str] = {
    "palanga": "palangoje",
    "neringa": "neringoje",
    "vilnius": "vilniuje",
    "kaunas": "kaune",
    "klaipeda": "klaipedoje",
    "siauliai": "siauliuose",
    "panevezys": "panevezyje",
}
SEARCH_PATHS: dict[tuple[str, ListingType], tuple[str, ...]] = {
    (region, kind): tuple(prefix + slug for prefix in prefixes)
    for region, slug in CITY_SLUGS.items()
    for kind, prefixes in CATEGORY_PREFIXES.items()
}
# District municipalities (Kauno r. sav., Vilniaus r. sav.): the same paths with the district's
# slug. Kauno r. apartments/houses/land were loaded live 2026-12-05; the Vilniaus r. house and
# land pages were only seen as links on those pages, not loaded (see the module docstring).
DISTRICT_SLUGS: dict[str, str] = {"kaunas": "kauno-rajone", "vilnius": "vilniaus-rajone"}
DISTRICT_PREFIXES: dict[ListingType, tuple[str, ...]] = {
    "apartment": ("/butai-",),
    "house": ("/namai-",),
    "land": ("/sklypai-",),
}
DISTRICT_SEARCH_PATHS: dict[tuple[str, ListingType], tuple[str, ...]] = {
    (region, kind): tuple(prefix + slug for prefix in prefixes)
    for region, slug in DISTRICT_SLUGS.items()
    for kind, prefixes in DISTRICT_PREFIXES.items()
}

_ID = re.compile(r"^listing-card-(\d+)$")
_NUMBER = r"(\d+(?:\.\d+)?)"
_AREA_M2 = re.compile(rf"^{_NUMBER} m²$")
_ROOMS = re.compile(r"^(\d+) kmb\.$")
_ARES = re.compile(rf"^{_NUMBER} a$")  # "10 a" is a plot; "2 a." (with a dot) is a floor count
_HECTARES = re.compile(rf"^{_NUMBER} ha$")
_NUXT_PARAMS = re.compile(r"window\.__NUXT__=\(function\(([^)]*)\)\{")
_COORDS = re.compile(r"coordinates:\{lng:([^,}]+),lat:([^,}]+)\}")


def _kind_of(page_url: str) -> tuple[ListingType, str, bool]:
    """(type, region key, is it a district page) of one of our own category URLs."""
    path = urlsplit(page_url).path.rstrip("/")
    for (region, kind), paths in SEARCH_PATHS.items():
        if path in paths:
            return kind, region, False
    for (region, kind), paths in DISTRICT_SEARCH_PATHS.items():
        if path in paths:
            return kind, region, True
    raise ValueError(f"not a kampas.lt category url: {page_url[:200]}")


def _address(place: str, town: str = "Palanga") -> str | None:
    """'Šventoji, Mokyklos g.' -> 'Mokyklos g., Šventoji, Palanga' (street first, as geocoders
    like it, with the region's town appended). The card lists the settlement, then the street."""
    parts = [p.strip() for p in place.split(",") if p.strip()]
    if parts and parts[0].endswith(" sav."):  # district cards: "Kauno r. sav., Drąseikiai, ..."
        parts = parts[1:]
    if not parts:
        return None
    settlement, street = parts[0], ", ".join(parts[1:])
    return ", ".join(dict.fromkeys(p for p in (street, settlement, town) if p))


def _to_listing(card: Tag, kind: ListingType, page_url: str, town: str) -> RawListing | None:
    match = _ID.match(str(card.get("data-testid", "")))
    link = card.select_one("a.card-link[href]")
    if not match or link is None:
        return None
    url = urljoin(BASE, str(link["href"]))
    if not is_https_on_domain(url, DOMAIN):
        return None
    place_tag = card.select_one(".small-line")
    place = " ".join(place_tag.get_text().split()) if place_tag else ""
    price_tag = card.select_one(".third-line span")  # "279 000 €" (nbsp), then the price per m²
    digits = re.sub(r"\D", "", price_tag.get_text()) if price_tag else ""
    area = rooms = plot = None
    for label in card.select(".k-attribute-icons .label"):
        text = label.get_text().replace("\xa0", " ").strip()
        if m := _AREA_M2.match(text):
            area = float(m.group(1))
        elif m := _ROOMS.match(text):
            rooms = int(m.group(1))
        elif m := _ARES.match(text):
            plot = float(m.group(1))
        elif m := _HECTARES.match(text):
            plot = round(float(m.group(1)) * 100, 4)  # 1 ha = 100 ares
    if kind == "land" and area is not None:  # a plot never has a building area
        area = None
    img = card.select_one("img[src]")
    thumb = urljoin(page_url, str(img["src"])) if img else None
    return RawListing(
        source="kampas",
        source_id=match.group(1),
        url=url,
        title=place or url,
        type=kind,
        price_eur=int(digits) if digits else None,
        area_m2=area,
        plot_ares=plot,
        rooms=rooms,
        address=_address(place, town),
        thumbnail_url=thumb if is_https_on_domain(thumb, DOMAIN) else None,
    )


def _split_args(text: str) -> list[str]:
    """Split a JS argument list at top-level commas (strings and {} / [] can hold commas)."""
    args: list[str] = []
    depth, start, in_string, escaped = 0, 0, False, False
    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        elif ch == "," and depth == 0:
            args.append(text[start:i])
            start = i + 1
    args.append(text[start:])
    return args


def _resolve(token: str, env: dict[str, Any]) -> float | None:
    token = token.strip()
    value = env.get(token, token)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _body_end(text: str, start: int, stop: int) -> int:
    """Index of the `}` closing a JS function body that opened just before `start`, or -1.
    Braces inside string literals are skipped."""
    depth, quote, escaped = 1, "", False
    for i in range(start, stop):
        ch = text[i]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _nuxt_coordinates(html: str) -> tuple[float, float] | None:
    """(lat, lon) of the page's own ad from the minified Nuxt state, or None."""
    params = _NUXT_PARAMS.search(html)
    coords = _COORDS.search(html)
    if params is None or coords is None:
        return None
    # The call arguments follow the function body: "...}}(null,true,...));". Find the body's closing
    # brace by matching braces outside string literals, and end the arguments at the script's end,
    # so a "));" or "}(" inside a string argument cannot shift the slice.
    script_end = html.find("</script>", params.end())
    if script_end < 0:
        return None
    body_end = _body_end(html, params.end(), script_end)
    tail = html[body_end + 1 : script_end].rstrip() if body_end >= 0 else ""
    if not (tail.startswith("(") and tail.endswith("));")):
        return None
    args_text = tail[1:-3]
    env: dict[str, Any] = {}
    names = [n.strip() for n in params.group(1).split(",")]
    for name, raw in zip(names, _split_args(args_text), strict=False):
        try:
            env[name] = json.loads(raw)
        except ValueError:
            env[name] = None  # a JS literal JSON does not know; irrelevant unless it is ours
    lon, lat = _resolve(coords.group(1), env), _resolve(coords.group(2), env)
    if lat is None or lon is None:
        return None
    if not in_any_box(lat, lon):  # outside every region: wrong or swapped, geocode instead
        return None
    return lat, lon


def _checked_next(candidate: str, page_url: str) -> str | None:
    """robots.txt allows only `?page=N`: same path as this page, numeric page, no other keys."""
    if not is_https_on_domain(candidate, DOMAIN) or candidate == page_url:
        return None
    cand, cur = urlsplit(candidate), urlsplit(page_url)
    if cand.path.rstrip("/") != cur.path.rstrip("/"):
        return None
    query = parse_qs(cand.query, keep_blank_values=True)
    if set(query) != {"page"} or len(query["page"]) != 1 or not query["page"][0].isdigit():
        return None
    return candidate


class Kampas:
    name = "kampas"
    domain = DOMAIN
    regions = frozenset(CITY_SLUGS)

    def search_urls(
        self, types: tuple[ListingType, ...], region: str | None = "palanga"
    ) -> list[str]:
        return [
            BASE + path
            for table in (SEARCH_PATHS, DISTRICT_SEARCH_PATHS)  # the city first, then the district
            for t in types
            for path in table.get((region or "", t), ())
        ]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        main = soup.select_one(".k-classifieds-list-main")
        if main is None:
            raise ValueError("kampas.lt page has no results list (markup changed)")
        kind, region, is_district = _kind_of(page_url)
        town = (REGIONS[region].district_town if is_district else None) or REGIONS[region].town
        listings: dict[str, RawListing] = {}
        cards = main.select(':scope > [data-testid^="listing-card-"]')
        for card in cards:
            if (
                parsed := _to_listing(card, kind, page_url, town)
            ) and parsed.source_id not in listings:
                listings[parsed.source_id] = parsed
        nxt = soup.select_one('a[data-testid="search-pagination-next"]')
        next_url = None
        if nxt is not None and not nxt.has_attr("disabled") and nxt.get("href"):
            next_url = _checked_next(urljoin(page_url, str(nxt["href"])), page_url)
        return list(listings.values()), next_url, len(cards)

    def parse_detail(self, html: str, listing: RawListing) -> RawListing:
        """Add the coordinates from the Nuxt state script."""
        found = _nuxt_coordinates(html)
        if found is None:
            return listing
        return dataclasses.replace(listing, lat=found[0], lon=found[1])


SOURCE = Kampas()
