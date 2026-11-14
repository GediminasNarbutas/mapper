"""pajuriobustai.lt - local Palanga agency (WordPress + Estatik plugin).

robots.txt (fetched 2026-11-10), `User-agent: *`: only `Disallow: /wp-admin/` (admin-ajax is
allowed); sitemap at /wp-sitemap.xml. Category pages and detail pages are unrestricted.

Search URLs, one category page per type (the agency is tiny: ~6 listings per type, so no
Palanga filter is needed; it also lists Kretinga/Klaipeda district objects, which the
runner's polygon filter drops):
    https://pajuriobustai.lt/property-type/butai/          apartments
    https://pajuriobustai.lt/property-type/namai/          houses
    https://pajuriobustai.lt/property-type/zemes-sklypas/  land
Pagination: 10 per page via Estatik's `.es-pagination a.next` link (no category has a second
page today, so that branch is not exercised by a live fixture).

Data: server-rendered HTML with stable Estatik markup (schema.org microdata inside each
listing). List pages carry price, rooms ("beds") and area but no address; the detail page has
a JSON-LD `address` and, for houses, a "Sklypo plotas" field in ares. There are no coordinates
anywhere, so `parse_detail` only adds the address for Nominatim geocoding. Listings whose
status says rent or sold are skipped (a deny-list: "rezervuota" = reserved is still for sale).
`source_id` is the WordPress post id (stable, unlike the editable URL slug); the JSON-LD
`address` is really the listing title, so `clean_address` drops its descriptive tail.
"""

import dataclasses
import json
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from app.core.urls import is_https_on_domain
from app.scraping.base import ListingType, RawListing

DOMAIN = "pajuriobustai.lt"
BASE = f"https://{DOMAIN}"
SEARCH_PATHS: dict[ListingType, str] = {
    "apartment": "/property-type/butai/",
    "house": "/property-type/namai/",
    "land": "/property-type/zemes-sklypas/",
}
TYPE_MAP: dict[str, ListingType] = {"butai": "apartment", "namai": "house", "zemes-sklypas": "land"}

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_POST_ID = re.compile(r"^post-(\d+)$")
# Estatik status slugs (es_status-<slug>) that mean "not for sale". Anything else, including
# "rezervuota", stays: reserved objects are still on the market.
_NOT_FOR_SALE_PREFIXES = ("nuom", "isnuom", "rent", "sold", "parduota", "pardavta")
# Whole-word-ish stems that mark the descriptive part of a listing title ("blokinis
# sublokuotas namas", "mūrinis namas su sklypu", "butas", "sklypas").
_DESCRIPTION = re.compile(
    r"nam(?:as|ai|o|ą|u)\b|\bbut(?:as|o|ą)\b|sklyp|kotedž|sodyb|vasarnam|sublokuot|blokin|mūrin"
    r"|medin|rąstin|karkas|parduod|\bdalis\b|kambar|aukšt",
    re.IGNORECASE,
)
_TYPE_WORD = re.compile(r"^(?:sklypas|namas|butas|kotedžas|sodyba)\W*$", re.IGNORECASE)
_THOUSANDS = re.compile(r"\d{1,3}(?:[.,]\d{3})+")
_SPACE_LIKE = re.compile(r"[\s\u00a0\u2009\u202f]+")


def _classes(post: Tag, prefix: str) -> list[str]:
    return [c[len(prefix) :] for c in post.get("class", []) if c.startswith(prefix)]


def _first_number(text: str) -> float | None:
    match = _NUMBER.search(text)
    return float(match.group().replace(",", ".")) if match else None


def clean_address(raw: str) -> str:
    """The JSON-LD "address" is the listing title ('Klaipėdos r. Svencelės k. Svencelės g.,
    blokinis sublokuotas namas'). Drop the descriptive part after the last comma, plus a bare
    type word ('Sklypas, ...' first, '... Šilų g. sklypas' last), and keep the places."""
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    kept = [p for p in parts if not _TYPE_WORD.match(p)]
    while len(kept) > 1 and _DESCRIPTION.search(kept[-1]):
        kept.pop()  # the descriptive tail after the last comma
    if not kept:
        return raw.strip()
    # A last part without a comma can still end in a type word: "... Šilų g. sklypas".
    words = kept[-1].split()
    while len(words) > 1 and _TYPE_WORD.match(words[-1]):
        words.pop()
    kept[-1] = " ".join(words)
    return ", ".join(kept)


def _price(post: Tag) -> int | None:
    """Current price in EUR. Skips struck-through old prices and handles NBSP/thin-space
    and '125.000' / '125,000' thousands separators ('99.5' is a decimal)."""
    for tag in post.select(".es-price"):
        classes = " ".join(tag.get("class", []))
        if "old" in classes or tag.find_parent(["del", "s", "strike"]):
            continue
        for struck in tag.select("del, s, strike"):
            struck.extract()
        text = _SPACE_LIKE.sub("", tag.get_text())
        match = re.search(r"\d[\d.,]*", text)
        if not match:
            continue
        number = match.group().rstrip(".,")
        if _THOUSANDS.fullmatch(number):
            value = float(re.sub(r"[.,]", "", number))
        else:
            value = float(number.replace(",", "."))
        return round(value) if value > 0 else None
    return None


def _meta_value(card: Tag, kind: str) -> float | None:
    """The figure in `.es-listing__meta-<kind>` ('<b>57.03</b> <span>m²</span>')."""
    box = card.select_one(f".es-listing__meta-{kind} b")
    return _first_number(box.get_text()) if box else None


def _to_listing(post: Tag) -> RawListing | None:
    card = post.select_one(".js-es-listing")
    link = post.select_one("h3.es-listing__title a[href]")
    kinds = [TYPE_MAP[t] for t in _classes(post, "es_type-") if t in TYPE_MAP]
    statuses = _classes(post, "es_status-")
    for_sale = not any(s.startswith(_NOT_FOR_SALE_PREFIXES) for s in statuses)
    if card is None or link is None or not kinds or not for_sale:
        return None
    url = urljoin(BASE, str(link["href"]))
    if not is_https_on_domain(url, DOMAIN):
        return None
    rooms = _meta_value(card, "bedrooms")
    image = card.select_one("meta[itemprop=image]")
    thumb = urljoin(BASE, str(image["content"])) if image and image.get("content") else None
    post_ids = [m.group(1) for c in post.get("class", []) if (m := _POST_ID.match(c))]
    return RawListing(
        source="pajuriobustai",
        source_id=post_ids[0] if post_ids else url.rstrip("/").rsplit("/", 1)[-1],
        url=url,
        title=link.get_text(strip=True),
        type=kinds[0],
        price_eur=_price(post),
        area_m2=_meta_value(card, "area"),
        rooms=int(rooms) if rooms else None,
        thumbnail_url=thumb if thumb and is_https_on_domain(thumb, DOMAIN) else None,
    )


class Pajuriobustai:
    name = "pajuriobustai"
    domain = DOMAIN
    image_hosts = (DOMAIN,)  # uploads live under /wp-content/uploads/ on the main domain

    regions = frozenset({"palanga"})  # Palanga-area agencies: nothing to search elsewhere

    def search_urls(
        self, types: tuple[ListingType, ...], region: str | None = "palanga"
    ) -> list[str]:
        if region != "palanga":
            return []
        return [BASE + SEARCH_PATHS[t] for t in types if t in SEARCH_PATHS]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        if soup.select_one("[data-entity=listings]") is None:
            raise ValueError("pajuriobustai page has no Estatik listings block (markup changed)")
        posts = soup.select("[data-entity=listings] .es-post-entity")
        by_id: dict[str, RawListing] = {}
        for post in posts:
            if (parsed := _to_listing(post)) and parsed.source_id not in by_id:
                by_id[parsed.source_id] = parsed
        listings = list(by_id.values())
        nxt = soup.select_one(".es-pagination a.next[href]")
        next_url = urljoin(page_url, str(nxt["href"])) if nxt else None
        if next_url and not is_https_on_domain(next_url, DOMAIN):
            next_url = None
        return listings, next_url, len(posts)

    def parse_detail(self, html: str, listing: RawListing) -> RawListing:
        """Add the address (JSON-LD) and, for houses, the plot size; no coordinates exist."""
        soup = BeautifulSoup(html, "html.parser")
        changes: dict[str, Any] = {}
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.string or "")
            except ValueError:
                continue
            address = data.get("address") if isinstance(data, dict) else None
            if isinstance(address, str) and address.strip():
                changes["address"] = clean_address(address)
                break
        if listing.type == "house":
            field = soup.select_one(".es-property-field--kvadratura .es-property-field__value")
            plot = _first_number(field.get_text()) if field else None
            if plot:
                changes["plot_ares"] = plot  # the site's "Sklypo plotas" is in ares
        return dataclasses.replace(listing, **changes)


SOURCE = Pajuriobustai()
