"""Parser tests against pages saved from ntpulsas.lt (tests/sources/fixtures/ntpulsas/).
Contact data in the fixtures is redacted. Never regenerate a fixture just to make a test pass."""

from pathlib import Path

import pytest

from app.scraping.base import RawListing
from app.scraping.sources.ntpulsas import SOURCE

FIXTURES = Path(__file__).parent / "fixtures" / "ntpulsas"
BASE = "https://www.ntpulsas.lt"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def by_id(listings: list[RawListing], source_id: str) -> RawListing:
    return next(item for item in listings if item.source_id == source_id)


def test_search_urls_are_clean_category_paths() -> None:
    urls = SOURCE.search_urls(("apartment", "house", "land"))
    assert urls == [f"{BASE}/butai-", f"{BASE}/namai-", f"{BASE}/sklypai-"]
    assert all("?" not in u for u in urls)


def test_apartments_first_page() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_apartments_p1.html"), f"{BASE}/butai-")
    assert len(listings) == 15
    assert next_url == f"{BASE}/butai-/psl=2"
    first = listings[0]
    assert first.source == "ntpulsas" and first.source_id == "8321"
    assert first.type == "apartment"
    assert first.price_eur == 107000 and isinstance(first.price_eur, int)
    assert (first.area_m2, first.rooms, first.plot_ares) == (24.0, 2, None)
    assert first.address == "Šviesos g., Monciškės, Palanga"
    assert first.url.startswith(f"{BASE}/objekto-informacija/8321-")
    assert first.thumbnail_url == f"{BASE}/images_mod/butai/20261014_131844_2.jpg"
    assert first.lat is None  # the site publishes no coordinates


def test_generic_districts_are_left_out_of_the_address() -> None:
    listings, _, _ = SOURCE.parse_list(load("list_apartments_p1.html"), f"{BASE}/butai-")
    # "Senamiestis (Senoji Palanga)" is a quarter name, not a place a geocoder knows.
    assert by_id(listings, "7806").address == "S. Daukanto g., Palanga"
    assert by_id(listings, "8354").address == "Turistų g., Giruliai, Klaipėda"


def test_apartments_last_page_has_no_next() -> None:
    listings, next_url, _ = SOURCE.parse_list(
        load("list_apartments_p10.html"), f"{BASE}/butai-/psl=10"
    )
    assert len(listings) == 11 and next_url is None


def test_houses_page() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_houses_p1.html"), f"{BASE}/namai-")
    assert len(listings) == 15 and next_url == f"{BASE}/namai-/psl=2"
    assert {item.type for item in listings} == {"house"}
    first = listings[0]
    assert (first.price_eur, first.area_m2, first.rooms) == (119900, 37.0, None)
    assert by_id(listings, "7687").area_m2 == 78.7
    # A village without street or district: the town alone is the address.
    assert by_id(listings, "8260").address == "Karklė"


def test_land_page_reads_plot_in_ares_and_tolerates_missing_size() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_land_p1.html"), f"{BASE}/sklypai-")
    assert len(listings) == 15 and next_url == f"{BASE}/sklypai-/psl=2"
    assert {item.type for item in listings} == {"land"}
    assert all(item.area_m2 is None for item in listings)
    assert by_id(listings, "8200").plot_ares == 16.0
    assert by_id(listings, "8277").plot_ares == 11.35
    assert by_id(listings, "8306").plot_ares == 2745.0
    assert by_id(listings, "8362").plot_ares is None  # no size given on the card


def test_urls_and_thumbnails_are_https_on_the_site() -> None:
    pages = {
        "list_apartments_p1.html": "butai-",
        "list_houses_p1.html": "namai-",
        "list_land_p1.html": "sklypai-",
    }
    for name, path in pages.items():
        for item in SOURCE.parse_list(load(name), f"{BASE}/{path}")[0]:
            assert item.url.startswith(f"{BASE}/objekto-informacija/")
            assert item.thumbnail_url and item.thumbnail_url.startswith(f"{BASE}/images_mod/")


def test_sold_card_is_skipped() -> None:
    marker = '<div class="ssf_id">ID: 8321'
    html = load("list_apartments_p1.html")
    assert marker in html
    html = html.replace(marker, '<div class="btn_parduotas">PARDUOTAS</div>' + marker, 1)
    listings, _, _ = SOURCE.parse_list(html, f"{BASE}/butai-")
    assert len(listings) == 14 and "8321" not in {item.source_id for item in listings}


def test_raw_count_includes_cards_the_parser_dropped() -> None:
    marker = '<div class="ssf_id">ID: 8321'
    html = load("list_apartments_p1.html").replace(
        marker, '<div class="btn_parduotas">PARDUOTAS</div>' + marker, 1
    )
    listings, _, raw_count = SOURCE.parse_list(html, f"{BASE}/butai-")
    assert (len(listings), raw_count) == (14, 15)
    assert SOURCE.parse_list("<div class='new_products_container'></div>", f"{BASE}/butai-")[2] == 0


def test_house_keeps_plot_in_ares_apartment_has_none() -> None:
    listings, _, _ = SOURCE.parse_list(load("list_houses_p1.html"), f"{BASE}/namai-")
    plots = [item.plot_ares for item in listings if item.plot_ares is not None]
    assert 6.0 in plots and 7.0 in plots
    flats, _, _ = SOURCE.parse_list(load("list_apartments_p1.html"), f"{BASE}/butai-")
    assert all(item.plot_ares is None for item in flats)


def test_multi_word_municipality_prefix_in_address() -> None:
    html = load("list_houses_p1.html")
    cases = [  # (title after "Namas,", district line, expected address)
        ("Palanga Paliepgirių kelias", "Kunigiškės", "Paliepgirių kelias, Kunigiškės, Palanga"),
        ("Kretingos r. Vydmantai Girių g.", "", "Girių g., Vydmantai, Kretingos r."),
        ("Klaipėdos r. Karklė", "", "Karklė, Klaipėdos r."),
        ("Palangos m. Šviesos g.", "Kunigiškės", "Šviesos g., Kunigiškės, Palanga"),
    ]
    for title, district, expected in cases:
        page = html.replace("Namas,  Palanga Paliepgirių kelias", f"Namas,  {title}", 1)
        page = page.replace(">Kunigiškės<", f">{district}<", 1)
        listing = by_id(SOURCE.parse_list(page, f"{BASE}/namai-")[0], "8360")
        assert listing.address == expected, title


def test_non_results_page_raises() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list("<html><body>hi</body></html>", f"{BASE}/butai-")


def test_unknown_category_url_raises() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list(load("list_land_p1.html"), f"{BASE}/nuoma-")
