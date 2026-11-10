"""Parser tests against pages saved from kurortont.lt (tests/sources/fixtures/kurortont/).
Contact data in the fixtures is redacted. Never regenerate a fixture just to make a test pass."""

from pathlib import Path

import pytest

from app.scraping.sources.kurortont import SOURCE

FIXTURES = Path(__file__).parent / "fixtures" / "kurortont"
APT_URL = "https://www.kurortont.lt/lt/butai-palangoje-ir-pajuryje"
HOUSE_URL = "https://www.kurortont.lt/lt/namai-kotedzai-plangoje-ir-pajuryje"
LAND_URL = "https://www.kurortont.lt/lt/sklypai-palangoje-ir-pajuryje"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_search_urls_are_clean_category_paths() -> None:
    urls = SOURCE.search_urls(("apartment", "house", "land"))
    assert urls == [
        "https://www.kurortont.lt/lt/butai-palangoje-ir-pajuryje",
        "https://www.kurortont.lt/lt/namai-kotedzai-plangoje-ir-pajuryje",
        "https://www.kurortont.lt/lt/sklypai-palangoje-ir-pajuryje",
    ]
    assert all("?" not in u for u in urls)


def test_apartments_first_page_skips_sold_and_links_next() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_apartments_p1.html"), APT_URL)
    # 15 cards, 3 of them marked PARDUOTAS (sold)
    assert len(listings) == 12
    assert next_url == f"{APT_URL}/psl=2"
    assert "1342" not in {item.source_id for item in listings}  # sold
    first = listings[0]
    assert first.source == "kurortont" and first.source_id == "1725"  # id prefix of the URL
    assert first.type == "apartment"
    assert first.price_eur == 330000 and isinstance(first.price_eur, int)
    assert first.area_m2 == 44.0 and first.plot_ares is None
    assert first.address == "Malūno g., Palanga"
    assert first.url == "https://www.kurortont.lt/lt/nta/1725-butas-palanga-maluno-g"
    assert first.thumbnail_url == "https://www.kurortont.lt/images_mod/butai/img_2472_2.webp"
    assert first.lat is None


def test_apartments_last_page_has_no_next() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_apartments_p5.html"), f"{APT_URL}/psl=5")
    assert len(listings) >= 1 and next_url is None


def test_houses_have_plot_in_ares_and_outside_places_in_address() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_houses_p1.html"), HOUSE_URL)
    assert next_url and next_url.endswith("/namai-kotedzai-plangoje-ir-pajuryje/psl=2")
    assert {item.type for item in listings} == {"house"}
    assert any(item.plot_ares == 10.0 for item in listings)
    karkle = next(item for item in listings if "Karklė" in (item.address or ""))
    assert karkle.address == "Placio g., Karklė, Klaipėdos r."
    assert karkle.price_eur == 311400
    vydmantai = next(item for item in listings if item.source_id == "1613")
    assert vydmantai.address == "Gintaro g., Vydmantai, Kretingos r."


def test_land_page_is_single_page_and_plot_is_in_ares() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_land_p1.html"), LAND_URL)
    assert next_url is None
    assert {item.type for item in listings} == {"land"}
    assert len(listings) == 9  # 11 cards, 2 sold
    first = listings[0]
    assert (first.price_eur, first.plot_ares, first.area_m2) == (110000, 54.0, None)
    assert {item.plot_ares for item in listings} >= {80.0, 10.13, 9.8}


def test_urls_are_https_on_the_site() -> None:
    pages = {
        "list_apartments_p1.html": APT_URL,
        "list_houses_p1.html": HOUSE_URL,
        "list_land_p1.html": LAND_URL,
    }
    for name, url in pages.items():
        for item in SOURCE.parse_list(load(name), url)[0]:
            assert item.url.startswith("https://www.kurortont.lt/lt/nta/")
            assert item.thumbnail_url is None or item.thumbnail_url.startswith("https://www.")


def test_raw_count_includes_sold_cards() -> None:
    listings, _, raw_count = SOURCE.parse_list(load("list_apartments_p1.html"), APT_URL)
    assert (len(listings), raw_count) == (12, 15)


def test_hectares_convert_to_ares() -> None:
    html = load("list_land_p1.html").replace(">54 a<", ">1.5 ha<", 1)
    listings, _, _ = SOURCE.parse_list(html, LAND_URL)
    assert listings[0].plot_ares == 150.0


def test_listing_without_street_uses_settlement_only() -> None:
    listings, _, _ = SOURCE.parse_list(load("list_land_p1.html"), LAND_URL)
    assert next(i for i in listings if i.source_id == "1747").address == "Vydmantai, Kretingos r."


def test_non_results_page_raises() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list("<html><body>hi</body></html>", APT_URL)
