"""kurortont.lt - local Palanga agency ("Kurortų nekilnojamasis turtas").

robots.txt (fetched 2026-11-10): `User-agent: *` with an empty `Disallow:` = no restrictions.
The bare domain redirects to www.kurortont.lt, so all URLs below use the www host (the
`domain` still matches it as a subdomain).

Search URLs (the site's own "Palanga and coast" categories, for sale; sold objects stay listed
with a PARDUOTAS ribbon and are skipped):
    https://www.kurortont.lt/lt/butai-palangoje-ir-pajuryje                 apartments
    https://www.kurortont.lt/lt/namai-kotedzai-plangoje-ir-pajuryje         houses, cottages
    https://www.kurortont.lt/lt/sklypai-palangoje-ir-pajuryje               land plots
Pagination: path suffix `/psl=N`, 15 cards per page; the next page is the link after
`a.page_nr_active`. The categories also hold a few Karklė / Kretinga district objects; the
runner's polygon filter drops those.

Data: server-rendered HTML cards (`article.colum`), no JSON-LD. Cards carry the street, the
settlement, price, area (m², or "Sklypo plotas" in ares) but no coordinates and no room count.
The detail page has no coordinates either (its map link is the agency's own office), so there
is no `parse_detail`: the geocoder works from the street + settlement in the card title.
"""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from app.core.urls import is_https_on_domain
from app.scraping.base import ListingType, RawListing

DOMAIN = "kurortont.lt"
BASE = f"https://www.{DOMAIN}"
SEARCH_PATHS: dict[ListingType, str] = {
    "apartment": "/lt/butai-palangoje-ir-pajuryje",
    "house": "/lt/namai-kotedzai-plangoje-ir-pajuryje",
    "land": "/lt/sklypai-palangoje-ir-pajuryje",
}
# Detail URLs are /lt/nta/<id>-<slug>; the category of the search page decides the type.
_ID = re.compile(r"/nta/(\d+)-")
_NUMBER = r"(\d+(?:[.,]\d+)?)"
_AREA_M2 = re.compile(rf"^{_NUMBER}\s*m²$")
_ARES = re.compile(rf"^{_NUMBER}\s*a$")
_HECTARES = re.compile(rf"^{_NUMBER}\s*ha$")
_PRICE = re.compile(r"[\d ]+")


def _num(text: str) -> float:
    return float(text.replace(",", "."))


def _meta(card: Tag) -> dict[str, str]:
    """The label/value rows of a card ('Plotas' -> '44 m²')."""
    rows: dict[str, str] = {}
    for block in card.select(".offer_meta .txt_block"):
        cells = [c.get_text(strip=True) for c in block.select(".ssf_description_inline")]
        if len(cells) == 2:
            rows[cells[0].rstrip(":")] = cells[1]
    return rows


def _address(title: str) -> str | None:
    """'Palangos m. sav.,  Palanga, Malūno g.' -> 'Malūno g., Palanga'. Parts are
    '<municipality>, <settlement>[, <street>]'; the municipality is kept only for places
    outside Palanga, where it disambiguates the settlement ('Karklė, Klaipėdos r.')."""
    parts = [p.strip() for p in title.split(",") if p.strip()]
    if len(parts) < 2:
        return None
    municipality, settlement, street = parts[0], parts[1], parts[2] if len(parts) > 2 else None
    short = municipality.removesuffix(" sav.").strip()
    ordered = [street, settlement] + ([short] if not short.startswith("Palang") else [])
    return ", ".join(p for p in ordered if p)


def _to_listing(card: Tag, kind: ListingType) -> RawListing | None:
    link = card.select_one("a[href]")
    if link is None or card.select_one(".btn_parduotas"):  # sold
        return None
    url = urljoin(BASE + "/", str(link["href"]))
    match = _ID.search(url)
    if not match or not is_https_on_domain(url, DOMAIN):
        return None
    meta = _meta(card)
    area = plot = None
    if m := _AREA_M2.match(meta.get("Plotas", "")):
        area = _num(m.group(1))
    plot_text = meta.get("Sklypo plotas", "")
    if m := _ARES.match(plot_text):
        plot = _num(m.group(1))
    elif m := _HECTARES.match(plot_text):
        plot = _num(m.group(1)) * 100
    price_tag = card.select_one(".ssf_price")
    price = None
    if price_tag and (m := _PRICE.match(price_tag.get_text(" ", strip=True))):
        digits = m.group().replace(" ", "")
        price = int(digits) if digits else None
    image = card.select_one(".ssf_photo img[src]")
    thumb = urljoin(BASE + "/", str(image["src"])) if image else None
    title_tag = card.select_one(".ssf_title")
    title = title_tag.get_text(" ", strip=True) if title_tag else ""
    return RawListing(
        source="kurortont",
        source_id=match.group(1),
        url=url,
        title=title,
        type=kind,
        price_eur=price or None,
        area_m2=area,
        plot_ares=plot,
        address=_address(title),
        thumbnail_url=thumb if thumb and is_https_on_domain(thumb, DOMAIN) else None,
    )


def _kind_of(page_url: str) -> ListingType:
    for kind, path in SEARCH_PATHS.items():
        if path in page_url:
            return kind
    raise ValueError(f"not a kurortont category url: {page_url[:200]}")


class Kurortont:
    name = "kurortont"
    domain = DOMAIN
    image_hosts = (DOMAIN,)  # images are served from /images_mod/ on the same host

    regions = frozenset({"palanga"})  # Palanga-area agencies: nothing to search elsewhere

    def search_urls(
        self, types: tuple[ListingType, ...], region: str | None = "palanga"
    ) -> list[str]:
        if region != "palanga":
            return []
        return [BASE + SEARCH_PATHS[t] for t in types if t in SEARCH_PATHS]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        soup = BeautifulSoup(html, "html.parser")
        if soup.select_one("section.new_products_container") is None:
            raise ValueError("kurortont page has no results section (markup changed)")
        kind = _kind_of(page_url)
        cards = soup.select("section.new_products_container article.colum")
        listings = [parsed for card in cards if (parsed := _to_listing(card, kind))]
        next_url = None
        active = soup.select_one(".puslapiai a.page_nr_active")
        following = active.find_next_sibling("a") if active else None
        if following is not None and following.get("href"):
            candidate = urljoin(page_url, str(following["href"]))
            if is_https_on_domain(candidate, DOMAIN):
                next_url = candidate
        return listings, next_url, len(cards)


SOURCE = Kurortont()
