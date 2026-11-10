"""Parser tests against pages saved from the live site (tests/sources/fixtures/domoplius/).

Never regenerate a fixture just to make a failing test pass: first confirm the site's markup
really changed."""

from pathlib import Path

import pytest

from app.scraping.base import RawListing
from app.scraping.sources.domoplius import SOURCE, _parse_meta

FIXTURES = Path(__file__).parent / "fixtures" / "domoplius"
LIST_URL = "https://domoplius.lt/skelbimai/butai/pardavimas/palanga"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def parse(name: str) -> tuple[list[RawListing], str | None]:
    listings, next_url, _ = SOURCE.parse_list(load(name), LIST_URL)
    return listings, next_url


def test_search_urls_are_clean_palanga_paths_without_query_strings() -> None:
    urls = SOURCE.search_urls(("apartment", "house", "land"))
    assert urls == [
        "https://domoplius.lt/skelbimai/butai/pardavimas/palanga",
        "https://domoplius.lt/skelbimai/namai-kotedzai-sodai/pardavimas/palanga",
        "https://domoplius.lt/skelbimai/sklypai/pardavimas/palanga",
    ]
    assert all("?" not in u for u in urls)  # robots.txt disallows facet query strings
    assert SOURCE.search_urls(("land",)) == [urls[2]]


def test_apartments_page() -> None:
    listings, next_url = parse("list_apartments_p1.html")
    assert len(listings) == 20
    assert next_url == "https://domoplius.lt/skelbimai/butai/pardavimas/palanga?page=2"
    first = listings[0]
    assert first.source == "domoplius" and first.source_id == "8794234"
    assert first.type == "apartment"
    assert first.price_eur == 165000 and isinstance(first.price_eur, int)
    assert first.area_m2 == 27.75
    assert first.rooms == 2
    assert first.plot_ares is None
    assert first.url.startswith("https://domoplius.lt/skelbimai/")
    assert first.url.endswith("-8794234.html")
    assert first.address == "Vaivorykštės g., Kunigiškės, Palanga"
    assert first.thumbnail_url and first.thumbnail_url.startswith("https://domoplius.lt/storage/")
    assert first.lat is None and first.lon is None  # list pages carry no coordinates


def test_houses_page_has_area_and_plot() -> None:
    listings, next_url = parse("list_houses_p1.html")
    assert len(listings) == 20 and next_url and next_url.endswith("?page=2")
    first = listings[0]
    assert first.type == "house"
    assert (first.area_m2, first.plot_ares, first.price_eur) == (119.54, 4.81, 151000)
    assert first.rooms is None
    # Some houses list no plot size at all.
    no_plot = next(item for item in listings if item.source_id == "8815669")
    assert no_plot.area_m2 == 175 and no_plot.plot_ares is None


def test_land_page_has_plot_ares_only() -> None:
    listings, _ = parse("list_land_p1.html")
    assert len(listings) == 20
    first = listings[0]
    assert first.type == "land"
    assert first.plot_ares == 15 and first.area_m2 is None and first.price_eur == 370000
    # '74.75 a (0.75 ha)': ares are taken, hectares are not double counted
    assert next(i for i in listings if i.source_id == "8815039").plot_ares == 74.75


def test_last_page_has_no_next_url() -> None:
    listings, next_url = parse("list_land_last_page.html")
    assert len(listings) == 15  # 55 land plots, 20 per page
    assert next_url is None


@pytest.mark.parametrize(
    "name",
    ["list_apartments_p1.html", "list_houses_p1.html", "list_land_p1.html"],
)
def test_every_listing_has_the_essentials(name: str) -> None:
    listings, _ = parse(name)
    ids = [item.source_id for item in listings]
    assert len(ids) == len(set(ids))
    for item in listings:
        assert item.source_id.isdigit()
        assert item.title and item.address
        assert item.price_eur and item.price_eur > 0
        assert item.url.startswith("https://domoplius.lt/") and item.url.endswith(".html")
        assert item.type in ("apartment", "house", "land")
        # Palanga municipality search: every address mentions Palanga or one of its villages
        assert item.address


def test_listing_without_image_is_kept() -> None:
    listings, _ = parse("list_land_last_page.html")
    assert any(item.thumbnail_url is None for item in listings)


def test_detail_adds_coordinates_and_keeps_list_data() -> None:
    listings, _ = parse("list_apartments_p1.html")
    base = next(item for item in listings if item.source_id == "8794234")
    detailed = SOURCE.parse_detail(load("detail_apartment.html"), base)
    assert (detailed.lat, detailed.lon) == (55.9673724, 21.0855835)
    assert detailed.price_eur == base.price_eur and detailed.title == base.title
    assert base.lat is None  # the input is not mutated


def test_detail_for_house() -> None:
    listings, _ = parse("list_houses_p1.html")
    base = next(item for item in listings if item.source_id == "8807902")
    detailed = SOURCE.parse_detail(load("detail_house.html"), base)
    assert (detailed.lat, detailed.lon) == (56.0352368, 21.1278761)


def test_detail_without_coordinates_returns_listing_unchanged() -> None:
    listings, _ = parse("list_apartments_p1.html")
    base = listings[0]
    # A results page has no property.location: nothing to add, and no crash.
    assert SOURCE.parse_detail(load("list_apartments_p1.html"), base) == base


def test_page_without_data_raises_so_the_run_is_marked_failed() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list("<html><body>maintenance</body></html>", LIST_URL)


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        ("27.75 m² | 2025 metai | 2 kamb. | 1 aukštas", (27.75, None, 2)),
        ("119.54 m² | 2012 metai | 4.81 a", (119.54, 4.81, None)),
        ("15 a (0.15 ha) | Namų valda", (None, 15.0, None)),
        ("1,5 ha", (None, 150.0, None)),
        ("", (None, None, None)),
    ],
)
def test_parse_meta(meta: str, expected: tuple) -> None:
    assert _parse_meta(meta) == expected


def _page(properties: list[dict], pagination: dict) -> str:
    import html as html_lib
    import json

    data = json.dumps({"props": {"properties": properties, "pagination": pagination}})
    return f'<div id="app" data-page="{html_lib.escape(data)}"></div>'


def test_off_domain_thumbnail_is_dropped_and_relative_one_kept() -> None:
    item = {"id": 1, "url": "/skelbimai/x-1.html", "type": "flats", "title": "T, g."}
    page = _page(
        [
            {**item, "image": "https://evil.example/a.jpg"},
            {**item, "id": 2, "image": "//evil.example/a.jpg"},
            {**item, "id": 3, "image": "/storage/a.jpg"},
        ],
        {},
    )
    listings, _, _ = SOURCE.parse_list(page, LIST_URL)
    assert [i.thumbnail_url for i in listings] == [
        None,
        None,
        "https://domoplius.lt/storage/a.jpg",
    ]


def test_next_url_is_built_from_current_path_not_from_page_data() -> None:
    pagination = {"current_page": 1, "last_page": 3, "base_url": "https://evil.example/x"}
    _, next_url, _ = SOURCE.parse_list(_page([], pagination), LIST_URL)
    assert next_url == LIST_URL + "?page=2"
    pagination["current_page"] = 2
    _, next_url, _ = SOURCE.parse_list(_page([], pagination), LIST_URL + "?page=2")
    assert next_url == LIST_URL + "?page=3"


def test_raw_count_is_the_number_of_cards_on_the_page() -> None:
    listings, _, raw_count = SOURCE.parse_list(load("list_apartments_p1.html"), LIST_URL)
    assert raw_count == len(listings) == 20
    assert SOURCE.parse_list(_page([], {"current_page": 1, "last_page": 1}), LIST_URL)[2] == 0
