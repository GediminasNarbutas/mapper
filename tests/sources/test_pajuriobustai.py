"""Parser tests against pages saved from pajuriobustai.lt (tests/sources/fixtures/pajuriobustai/).
Contact data in the fixtures is redacted. Never regenerate a fixture just to make a test pass."""

from pathlib import Path

import pytest

from app.scraping.base import RawListing
from app.scraping.sources.pajuriobustai import SOURCE, clean_address

FIXTURES = Path(__file__).parent / "fixtures" / "pajuriobustai"
LIST_URL = "https://pajuriobustai.lt/property-type/butai/"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def stub(kind: str = "apartment") -> RawListing:
    return RawListing(
        source="pajuriobustai",
        source_id="x",
        url="https://pajuriobustai.lt/property/x/",
        title="t",
        type=kind,  # type: ignore[arg-type]
    )


def test_search_urls_are_clean_category_paths() -> None:
    urls = SOURCE.search_urls(("apartment", "house", "land"))
    assert urls == [
        "https://pajuriobustai.lt/property-type/butai/",
        "https://pajuriobustai.lt/property-type/namai/",
        "https://pajuriobustai.lt/property-type/zemes-sklypas/",
    ]
    assert all("?" not in u for u in urls)


def test_apartments_page() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_apartments.html"), LIST_URL)
    assert len(listings) == 3
    assert next_url is None  # fewer than one page of results: no pagination block
    first = listings[0]
    assert first.source == "pajuriobustai" and first.source_id == "20088"
    assert first.type == "apartment"
    assert first.price_eur == 125000 and isinstance(first.price_eur, int)
    assert first.area_m2 == 57.03 and first.rooms == 3
    # the stable key is the WordPress post id, not the URL slug (the slug can be edited)
    assert first.url == "https://pajuriobustai.lt/property/aruodas-1-3695989/"
    assert first.thumbnail_url and first.thumbnail_url.endswith("-150x150.jpg")
    assert first.thumbnail_url.startswith("https://pajuriobustai.lt/wp-content/uploads/")
    assert first.lat is None and first.address is None  # only the detail page has an address


def test_houses_page_maps_type_and_values() -> None:
    listings, _, _ = SOURCE.parse_list(load("list_houses.html"), LIST_URL)
    assert len(listings) == 6 and {item.type for item in listings} == {"house"}
    first = listings[0]
    assert (first.price_eur, first.area_m2, first.rooms) == (345000, 93.8, 4)
    # A listing without a "beds" figure still parses, with rooms unset.
    assert any(item.rooms is None and item.area_m2 == 104 for item in listings)


def test_land_page_has_no_area_but_a_price() -> None:
    listings, _, _ = SOURCE.parse_list(load("list_land.html"), LIST_URL)
    assert len(listings) == 6 and {item.type for item in listings} == {"land"}
    assert all(item.price_eur for item in listings)
    assert all(item.area_m2 is None and item.rooms is None for item in listings)
    assert len({item.source_id for item in listings}) == 6


def test_all_urls_are_https_on_the_site() -> None:
    for name in ("list_apartments.html", "list_houses.html", "list_land.html"):
        for item in SOURCE.parse_list(load(name), LIST_URL)[0]:
            assert item.url.startswith("https://pajuriobustai.lt/property/")


def test_rent_and_sold_listings_are_skipped_reserved_ones_kept() -> None:
    page = load("list_apartments.html")
    for status, expected in (("nuoma", 2), ("parduota", 2), ("isnuomota", 2), ("rezervuota", 3)):
        html = page.replace("es_status-parduodama", f"es_status-{status}", 1)
        listings, _, raw_count = SOURCE.parse_list(html, LIST_URL)
        assert (len(listings), raw_count) == (expected, 3), status


def test_page_of_only_sold_cards_has_listings_none_but_raw_count_set() -> None:
    html = load("list_apartments.html").replace("es_status-parduodama", "es_status-parduota")
    listings, _, raw_count = SOURCE.parse_list(html, LIST_URL)
    assert (listings, raw_count) == ([], 3)


def test_duplicate_cards_on_a_page_are_collapsed() -> None:
    html = load("list_apartments.html").replace("20257", "20088")
    listings, _, raw_count = SOURCE.parse_list(html, LIST_URL)
    assert (len(listings), raw_count) == (2, 3)
    assert len({item.source_id for item in listings}) == 2


def test_price_formats() -> None:
    page = load("list_houses.html")
    old = '<span class="es-price">345000€</span>'
    assert old in page
    cases = {
        "125.000&nbsp;€": 125000,  # thousands dot + NBSP
        "125\u00a0000\u202f€": 125000,  # NBSP and narrow NBSP
        "125 000 €": 125000,
        "125,000 €": 125000,
        "99.5 €": 100,  # a decimal point, not thousands
        "345000€": 345000,
    }
    for text, expected in cases.items():
        html = page.replace(old, f'<span class="es-price">{text}</span>')
        assert SOURCE.parse_list(html, LIST_URL)[0][0].price_eur == expected, text


def test_struck_through_old_price_is_ignored() -> None:
    page = load("list_houses.html")
    old = '<span class="es-price">345000€</span>'
    for markup in (
        '<span class="es-price"><del>400000€</del> 345000€</span>',
        '<span class="es-price es-price--old">400000€</span><span class="es-price">345000€</span>',
        '<span class="es-price"><s>400.000€</s>&nbsp;345.000€</span>',
    ):
        html = page.replace(old, markup)
        assert SOURCE.parse_list(html, LIST_URL)[0][0].price_eur == 345000, markup


def test_next_page_link_is_followed_when_present() -> None:
    html = load("list_apartments.html").replace(
        "</body>",
        '<div class="es-pagination"><ul><li><a class="next page-numbers" '
        'href="https://pajuriobustai.lt/property-type/butai/page/2/">2</a></li></ul></div></body>',
    )
    _, next_url, _ = SOURCE.parse_list(html, LIST_URL)
    assert next_url == "https://pajuriobustai.lt/property-type/butai/page/2/"


def test_non_listing_page_raises() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list("<html><body>nothing</body></html>", LIST_URL)


def test_detail_adds_address_from_json_ld() -> None:
    out = SOURCE.parse_detail(load("detail_apartment.html"), stub())
    assert out.address == "Bangų g. 6, Palanga"
    assert out.lat is None and out.plot_ares is None


def test_detail_house_reads_plot_in_ares() -> None:
    out = SOURCE.parse_detail(load("detail_house.html"), stub("house"))
    # the JSON-LD "address" is the listing title: the descriptive tail must not reach the geocoder
    assert out.address == "Klaipėdos r. Svencelės k. Svencelės g."
    assert out.plot_ares == 2.0


def test_detail_land_address_loses_trailing_type_word() -> None:
    out = SOURCE.parse_detail(load("detail_land.html"), stub("land"))
    assert out.address == "Klaipėdos r. Birbinčių k. Šilų g."


def test_clean_address_keeps_settlement_and_street_parts() -> None:
    assert clean_address("Bangų g. 6, Palanga") == "Bangų g. 6, Palanga"
    assert clean_address("Kretingos r. Vydmantų k., mūrinis namas su sklypu") == (
        "Kretingos r. Vydmantų k."
    )
    assert clean_address("Palanga, Žvejų g. 3, butas") == "Palanga, Žvejų g. 3"
    assert clean_address("Sklypas, Klaipėdos r. Šilų g.") == "Klaipėdos r. Šilų g."
    assert clean_address("butas") == "butas"  # nothing left to keep: do not return empty


def test_detail_without_json_ld_keeps_listing() -> None:
    listing = stub()
    assert SOURCE.parse_detail("<html></html>", listing) == listing
