"""Parser tests against pages saved from skelbiu.lt (tests/sources/fixtures/skelbiu/).

The captures come from a manually solved Cloudflare session (category pages filtered with
`category_id` and `cities=121`). List fixtures keep the title, the `#items-list-container` cards
(scripts, user/session attributes and the loan-calculator data removed) and the `rel=next` link.
`list_butai_p2.html` is the capture of the site's own "page 1" link, which carries extra facet
parameters (`facets=1&mainCity=1&type=0`): it proves those never reach our next-page URL.
Never regenerate a fixture just to make a test pass."""

import re
from pathlib import Path

import pytest

from app.scraping.base import RawListing
from app.scraping.sources.skelbiu import SOURCE

FIXTURES = Path(__file__).parent / "fixtures" / "skelbiu"
BASE = "https://www.skelbiu.lt"
URLS = {
    "butai": f"{BASE}/skelbimai/?category_id=41&cities=121",
    "namai": f"{BASE}/skelbimai/?category_id=42&cities=121",
    "sklypai": f"{BASE}/skelbimai/?category_id=43&cities=121",
}
DISALLOWED = ("keywords", "orderby", "detailssearch", "mod=ajax", "facets", "maincity", "type=")


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def by_id(listings: list[RawListing], source_id: str) -> RawListing:
    return next(item for item in listings if item.source_id == source_id)


def test_search_urls_use_only_category_and_city() -> None:
    urls = SOURCE.search_urls(("apartment", "house", "land"))
    assert urls == list(URLS.values())
    assert SOURCE.search_urls(("land",)) == [URLS["sklypai"]]


def test_apartments_first_page() -> None:
    listings, next_url, raw = SOURCE.parse_list(load("list_butai.html"), URLS["butai"])
    assert len(listings) == 24 and raw == 24
    assert next_url == f"{BASE}/skelbimai/2?category_id=41&cities=121"
    first = by_id(listings, "74190844")
    assert first.source == "skelbiu" and first.type == "apartment"
    assert first.title == "3 kambarių butas Monciškėse"
    assert first.price_eur == 300000 and isinstance(first.price_eur, int)
    assert (first.area_m2, first.rooms, first.plot_ares) == (75.2, 3, None)  # "3/3 a." = floors
    assert first.address == "Šviesos g., Palanga"
    assert first.url == f"{BASE}/skelbimai/3-kambariu-butas-monciskese-74190844.html"
    assert (
        first.thumbnail_url
        == "https://skelbiu-img.dgn.lt/1_23_3960770508/3-kambariu-butas-monciskese.jpg"
    )
    sventoji = by_id(listings, "88048160")
    assert sventoji.address == "Mokyklos g., Šventoji, Palanga"
    assert sventoji.thumbnail_url and sventoji.thumbnail_url.startswith(
        "https://aruodas-img.dgn.lt/"
    )
    assert by_id(listings, "88128138").area_m2 == 6.73  # a single room is still category 41


def test_placeholder_image_is_ignored() -> None:
    listings, _, _ = SOURCE.parse_list(load("list_butai.html"), URLS["butai"])
    assert by_id(listings, "88127918").thumbnail_url is None  # static.skelbiu.lt door placeholder


def test_houses_have_area_and_plot_with_comma_decimals() -> None:
    listings, next_url, raw = SOURCE.parse_list(load("list_namai.html"), URLS["namai"])
    assert len(listings) == 24 and raw == 24
    assert next_url == f"{BASE}/skelbimai/2?category_id=42&cities=121"
    house = by_id(listings, "87252784")
    assert house.type == "house" and house.price_eur == 1490000
    assert (house.area_m2, house.plot_ares, house.rooms) == (311.0, 10.0, 6)
    assert by_id(listings, "87921666").plot_ares == 7.59  # "7,59 a"
    villa = by_id(listings, "87368194")  # no room count
    assert (villa.area_m2, villa.plot_ares, villa.rooms) == (182.04, 5.5, None)
    assert by_id(listings, "88127278").address == "Miško tak., Šventoji, Palanga"


def test_land_param_is_the_plot() -> None:
    listings, next_url, raw = SOURCE.parse_list(load("list_sklypai.html"), URLS["sklypai"])
    assert len(listings) == 24 and raw == 24
    assert next_url == f"{BASE}/skelbimai/2?category_id=43&cities=121"
    plot = by_id(listings, "83037322")
    assert plot.type == "land" and plot.price_eur == 420000
    assert (plot.plot_ares, plot.area_m2, plot.rooms) == (32.09, None, None)
    assert by_id(listings, "88128012").plot_ares == 17.91
    # no street in the line: "Palanga, Palanga, spalio 31 d."
    assert by_id(listings, "87949928").address == "Palanga"


def test_hectares_are_converted_to_ares() -> None:
    html = load("list_sklypai.html").replace(">32,09 a<", ">3,209 ha<")
    assert html != load("list_sklypai.html")
    listings, _, _ = SOURCE.parse_list(html, URLS["sklypai"])
    assert by_id(listings, "83037322").plot_ares == 320.9


def test_rent_ads_are_skipped_but_counted() -> None:
    html = load("list_butai.html").replace(">300 000 €<", ">300 €/mėn.<")
    assert html != load("list_butai.html")
    listings, _, raw = SOURCE.parse_list(html, URLS["butai"])
    assert raw == 24 and len(listings) == 23
    assert all(item.source_id != "74190844" for item in listings)


def test_next_url_drops_the_sites_extra_facet_parameters() -> None:
    html = load("list_butai_p2.html")
    assert "facets=1" in html  # the site's own link carries them
    _, next_url, _ = SOURCE.parse_list(html, f"{BASE}/skelbimai/1?category_id=41&cities=121")
    assert next_url == f"{BASE}/skelbimai/2?category_id=41&cities=121"


def test_next_url_from_a_later_page_and_the_last_page() -> None:
    html = load("list_butai.html").replace(
        "/skelbimai/2?category_id=41&amp;cities=121", "/skelbimai/6?category_id=41&amp;cities=121"
    )
    assert "skelbimai/6?" in html
    page5 = f"{BASE}/skelbimai/5?category_id=41&cities=121"
    assert SOURCE.parse_list(html, page5)[1] == f"{BASE}/skelbimai/6?category_id=41&cities=121"
    last = re.sub(r"<link[^>]*rel=\"next\"[^>]*/>", "", load("list_butai.html"))
    assert last != load("list_butai.html")
    assert SOURCE.parse_list(last, page5)[1] is None


@pytest.mark.parametrize(
    "name", ["list_butai.html", "list_namai.html", "list_sklypai.html", "list_butai_p2.html"]
)
def test_next_url_never_has_disallowed_parameters(name: str) -> None:
    category = {"list_butai.html": "41", "list_namai.html": "42", "list_sklypai.html": "43"}.get(
        name, "41"
    )
    _, next_url, _ = SOURCE.parse_list(
        load(name), f"{BASE}/skelbimai/?category_id={category}&cities=121"
    )
    assert next_url is not None
    assert next_url.startswith(f"{BASE}/skelbimai/2?category_id={category}&cities=121")
    assert next_url.count("&") == 1 and not any(bad in next_url.lower() for bad in DISALLOWED)
    for url in SOURCE.search_urls(("apartment", "house", "land")):
        assert not any(bad in url.lower() for bad in DISALLOWED)


def test_foreign_or_parameterised_page_urls_are_rejected() -> None:
    for url in (
        f"{BASE}/skelbimai/?category_id=99&cities=121",  # not one of our categories
        f"{BASE}/skelbimai/?category_id=41",  # no city filter would walk the whole country
        f"{BASE}/ajax/?category_id=41&cities=121",
    ):
        with pytest.raises(ValueError):
            SOURCE.parse_list(load("list_butai.html"), url)


def test_every_url_is_https_on_the_www_host() -> None:
    for name, key in (
        ("list_butai.html", "butai"),
        ("list_namai.html", "namai"),
        ("list_sklypai.html", "sklypai"),
    ):
        listings, _, _ = SOURCE.parse_list(load(name), URLS[key])
        assert all(i.url.startswith(f"{BASE}/skelbimai/") and "?" not in i.url for i in listings)


def test_no_personal_data_in_parsed_fields() -> None:
    for name, key in (("list_butai.html", "butai"), ("list_namai.html", "namai")):
        listings, _, _ = SOURCE.parse_list(load(name), URLS[key])
        text = " ".join(f"{i.title} {i.address} {i.url}" for i in listings)
        assert "@" not in text and "tel:" not in text
        assert not re.search(r"\+?370\d{6}|\b86\d{7}\b", text)


def test_page_without_results_raises() -> None:
    blocked = "<html><head><title>Just a moment...</title></head><body></body></html>"
    with pytest.raises(ValueError):
        SOURCE.parse_list(blocked, URLS["butai"])


@pytest.mark.parametrize(
    "url",
    [
        "https://m.skelbiu.lt/skelbimai/?category_id=41&cities=121&mobile_version=1",
        "https://www.skelbiu.lt/skelbimai/?category_id=41&cities=121&mobile_version=1",
    ],
)
def test_mobile_site_raises_a_clear_error(url: str) -> None:
    with pytest.raises(ValueError, match="mobile site.*1280 px"):
        SOURCE.parse_list("<html><body>mobile</body></html>", url)


def test_kauno_r_district_page() -> None:
    """Loaded live 2026-12-05 in a visible window (trimmed to five cards)."""
    url = f"{BASE}/skelbimai/?category_id=41&cities=63"
    listings, next_url, raw = SOURCE.parse_list(load("list_butai_kauno_r.html"), url)
    assert raw == len(listings) == 5
    assert next_url == f"{BASE}/skelbimai/2?category_id=41&cities=63"
    first = listings[0]
    assert first.source_id == "87889816" and first.type == "apartment"
    assert first.address == "Akacijų al., Kulautuvos mstl., Kauno r."
    assert (first.price_eur, first.area_m2, first.rooms) == (54000, 67.03, 3)
    assert all(item.address and item.address.endswith(", Kauno r.") for item in listings)
