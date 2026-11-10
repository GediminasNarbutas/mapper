"""Parser tests against pages saved from kampas.lt (tests/sources/fixtures/kampas/).

List fixtures keep the title, the results list and the pagination. The detail fixture is a REDUCED
copy of the real page: the real Nuxt state script carries the broker's name and phone, so only the
function parameter list, a minimal body (the ad's own `coordinates:{lng:ac,lat:ad}` plus one
related ad with the swapped `{lat,lon}` spelling) and the call arguments (phone redacted) remain.
Never regenerate a fixture just to make a test pass."""

from pathlib import Path

import pytest

from app.scraping.base import RawListing
from app.scraping.sources.kampas import SOURCE

FIXTURES = Path(__file__).parent / "fixtures" / "kampas"
BASE = "https://www.kampas.lt"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def by_id(listings: list[RawListing], source_id: str) -> RawListing:
    return next(item for item in listings if item.source_id == source_id)


def test_search_urls_are_region_paths_without_query_strings() -> None:
    urls = SOURCE.search_urls(("apartment", "house", "land"))
    assert urls == [
        f"{BASE}/butai-palangoje",
        f"{BASE}/namai-palangoje",
        f"{BASE}/sodo-namai-palangoje",
        f"{BASE}/sklypai-palangoje",
    ]
    assert all("?" not in u for u in urls)  # robots.txt: only ?page=N is allowed
    assert SOURCE.search_urls(("land",)) == [f"{BASE}/sklypai-palangoje"]


def test_apartments_first_page() -> None:
    listings, next_url, raw = SOURCE.parse_list(
        load("list_apartments_p1.html"), f"{BASE}/butai-palangoje"
    )
    assert len(listings) == 18 and raw == 18
    assert next_url == f"{BASE}/butai-palangoje?page=2"
    first = by_id(listings, "1081660")
    assert first.source == "kampas" and first.type == "apartment"
    assert first.price_eur == 279000 and isinstance(first.price_eur, int)
    assert (first.area_m2, first.rooms, first.plot_ares) == (64.0, 3, None)
    assert first.address == "Mokyklos g., Šventoji, Palanga"
    assert first.url == (
        f"{BASE}/skelbimai/butas-sventojoje-mokyklos-g-isskirtinis-3-kambariu-bustas-"
        "sventosios-centre-su-1081660"
    )
    assert first.thumbnail_url == "https://i.kampas.lt/images/2026/11/07/63297742_800x500.jpg"
    assert by_id(listings, "988599").address == "Malūno g., Palanga"  # settlement == town


def test_last_page_ignores_cards_outside_the_main_list_and_has_no_next() -> None:
    listings, next_url, raw = SOURCE.parse_list(
        load("list_apartments_p14.html"), f"{BASE}/butai-palangoje?page=14"
    )
    # The real page shows 5 cards, 3 of them unrelated "other ads" outside the main list.
    assert len(listings) == 2 and raw == 2
    assert next_url is None  # the next button is disabled and points at the page itself


def test_houses_ignore_floor_counts_and_read_plot_in_ares() -> None:
    listings, next_url, _ = SOURCE.parse_list(
        load("list_houses_p1.html"), f"{BASE}/namai-palangoje"
    )
    assert len(listings) == 18 and next_url == f"{BASE}/namai-palangoje?page=2"
    ryto = by_id(listings, "1047033")  # labels: 230 m², 2 a. (floors), 10 a (plot)
    assert (ryto.area_m2, ryto.plot_ares, ryto.rooms, ryto.type) == (230.0, 10.0, None, "house")
    assert ryto.price_eur == 370000
    assert by_id(listings, "1053426").plot_ares is None  # only "175 m²" and "2 a." (floors)
    assert by_id(listings, "1081622").address == "Žibų g., Monciškės, Palanga"
    assert by_id(listings, "1081167").address == "Kunigiškių g., Kunigiškės, Palanga"


def test_garden_houses_single_page_has_no_pagination() -> None:
    listings, next_url, raw = SOURCE.parse_list(
        load("list_garden_houses_p1.html"), f"{BASE}/sodo-namai-palangoje"
    )
    assert [item.source_id for item in listings] == ["912171"] and raw == 1
    assert next_url is None
    assert listings[0].type == "house" and listings[0].plot_ares == 6.0


def test_land_converts_hectares_to_ares_and_has_no_building_area() -> None:
    listings, _, _ = SOURCE.parse_list(load("list_land_p1.html"), f"{BASE}/sklypai-palangoje")
    assert len(listings) == 18 and {item.type for item in listings} == {"land"}
    assert by_id(listings, "1051831").plot_ares == 10.0
    assert by_id(listings, "1079494").plot_ares == 11.24
    assert by_id(listings, "1069075").plot_ares == pytest.approx(246.6)  # 2.466 ha
    assert by_id(listings, "1032886").plot_ares == 138.0  # 1.38 ha
    assert all(item.area_m2 is None for item in listings)


def test_missing_price_is_none() -> None:
    html = load("list_land_p1.html").replace("67 000 €", "Kaina sutartinė")
    listings, _, _ = SOURCE.parse_list(html, f"{BASE}/sklypai-palangoje")
    assert by_id(listings, "1051831").price_eur is None


def test_page_without_results_list_raises() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list("<html><body>Cloudflare</body></html>", f"{BASE}/butai-palangoje")


def test_unknown_category_url_raises() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list(load("list_land_p1.html"), f"{BASE}/butai-nezinomas")


def stub() -> RawListing:
    return RawListing(
        source="kampas",
        source_id="1081660",
        url=f"{BASE}/skelbimai/x-1081660",
        title="t",
        type="apartment",
    )


def test_detail_resolves_minified_nuxt_coordinates_not_the_related_ads() -> None:
    out = SOURCE.parse_detail(load("detail_apartment.html"), stub())
    assert out.lat == pytest.approx(56.0210711) and out.lon == pytest.approx(21.0853747)


def test_detail_without_coordinates_returns_listing_unchanged() -> None:
    listing = stub()
    assert SOURCE.parse_detail("<html><script>nothing</script></html>", listing) == listing


def test_detail_rejects_coordinates_outside_lithuania() -> None:
    html = load("detail_apartment.html").replace(
        "coordinates:{lng:ac,lat:ad}", "coordinates:{lng:5,lat:6}"
    )
    assert SOURCE.parse_detail(html, stub()).lat is None


def test_detail_survives_strings_with_call_and_brace_tokens_in_arguments() -> None:
    # Hoisted string arguments may contain "));" and "}(" (e.g. in a description).
    html = load("detail_apartment.html").replace('"~1900x1900~"', '"a));b}(c"', 1)
    out = SOURCE.parse_detail(html, stub())
    assert out.lat == pytest.approx(56.0210711) and out.lon == pytest.approx(21.0853747)


def test_detail_rejects_coordinates_outside_every_region() -> None:
    html = load("detail_apartment.html").replace(
        "coordinates:{lng:ac,lat:ad}",
        "coordinates:{lng:22.5,lat:55.0}",  # inland, near no region
    )
    assert SOURCE.parse_detail(html, stub()).lat is None


def _list_with_next_href(href: str) -> str | None:
    html = load("list_apartments_p1.html").replace(
        'href="/butai-palangoje?page=2"', f'href="{href}"'
    )
    return SOURCE.parse_list(html, f"{BASE}/butai-palangoje")[1]


@pytest.mark.parametrize(
    "href",
    [
        "/butai-palangoje?priceFrom=1",
        "/butai-palangoje?page=2&priceFrom=1",
        "/butai-palangoje?page=abc",
        "/butai-palangoje?page=",
        "/namai-palangoje?page=2",
        "/butai-kaune?page=2",
    ],
)
def test_next_href_outside_page_param_or_other_path_is_rejected(href: str) -> None:
    assert _list_with_next_href(href) is None


def test_next_href_with_numeric_page_is_accepted() -> None:
    assert _list_with_next_href("/butai-palangoje?page=3") == f"{BASE}/butai-palangoje?page=3"


def test_relative_thumbnail_is_joined_against_the_page_url() -> None:
    html = load("list_apartments_p1.html").replace(
        "https://i.kampas.lt/images/2026/11/07/63297742_800x500.jpg",
        "//i.kampas.lt/images/2026/11/07/63297742_800x500.jpg",
    )
    listings, _, _ = SOURCE.parse_list(html, f"{BASE}/butai-palangoje")
    assert by_id(listings, "1081660").thumbnail_url == (
        "https://i.kampas.lt/images/2026/11/07/63297742_800x500.jpg"
    )
