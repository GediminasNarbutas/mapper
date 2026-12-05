"""Parser tests against pages saved from aruodas.lt (tests/sources/fixtures/aruodas/).

The captures come from a manually solved PerimeterX session and were served in English
(`en.aruodas.lt` URLs, English labels): the parser must not depend on label text. List fixtures
keep the title, the `div.list-row-v2` cards and the pagination, with scripts, user/session
attributes and developer names removed. The detail fixtures are REDUCED to the single "directions"
link the parser reads: a real detail page carries the seller's name and phone.
Never regenerate a fixture just to make a test pass."""

import re
from pathlib import Path

import pytest

from app.scraping.base import NoResults, RawListing
from app.scraping.sources.aruodas import SOURCE

FIXTURES = Path(__file__).parent / "fixtures" / "aruodas"
BASE = "https://www.aruodas.lt"
NEXT_LINK = re.compile(r'(<a class="page-bt" href=")[^"]*(">»</a>)')


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def by_id(listings: list[RawListing], source_id: str) -> RawListing:
    return next(item for item in listings if item.source_id == source_id)


NUMBERED_LINK = re.compile(r'<a class="page-bt" href="[^"]*">\s*\d+</a>')


def only_arrow_link(html: str) -> str:
    """Page 2 without its numbered pagination links, leaving just the "»" arrow."""
    stripped = NUMBERED_LINK.sub("", html)
    assert stripped != html
    return stripped


def with_next_href(href: str) -> str:
    html = NEXT_LINK.sub(
        lambda m: m.group(1) + href + m.group(2), only_arrow_link(load("list_butai_p2.html"))
    )
    return html


def test_search_urls_are_landing_pages_without_query_strings() -> None:
    urls = SOURCE.search_urls(("apartment", "house", "land"))
    assert urls == [
        f"{BASE}/butai/palangoje/",
        f"{BASE}/namai/palangoje/",
        f"{BASE}/sklypai/palangoje/",
    ]
    assert all("?" not in u for u in urls)  # robots.txt: no query strings
    assert SOURCE.search_urls(("land",)) == [f"{BASE}/sklypai/palangoje/"]


def test_apartments_first_page_includes_project_flats() -> None:
    listings, next_url, raw = SOURCE.parse_list(load("list_butai.html"), f"{BASE}/butai/palangoje/")
    # 25 cards (17 plain/promoted + 8 projects) plus 24 "more flats in the project" rows
    assert len(listings) == 49 and raw == 49
    assert len({item.source_id for item in listings}) == 49
    assert next_url == f"{BASE}/butai/palangoje/puslapis/2/"
    card = by_id(listings, "1-3346517")
    assert card.source == "aruodas" and card.type == "apartment"
    assert card.price_eur == 525000 and isinstance(card.price_eur, int)
    assert (card.area_m2, card.rooms, card.plot_ares) == (73.0, 4, None)
    assert card.address == "S. Daukanto g., Palanga"
    assert card.url == (
        f"{BASE}/butai-palangoje-palangoje-s-daukanto-g-palangos-sirdyje-prabangiausioje-"
        "palangos-1-3346517/"
    )  # www host, no ?search_pos
    assert card.thumbnail_url == (
        "https://aruodas-img.dgn.lt/object_67_125942089/palanga-s-daukanto-g.jpg"
    )
    assert by_id(listings, "1-3706252").area_m2 == 20.7  # decimals and a promoted card
    assert by_id(listings, "1-3719806").address == "Mokyklos g., Šventoji, Palanga"


def test_project_flat_rows_inherit_the_cards_address() -> None:
    listings, _, _ = SOURCE.parse_list(load("list_butai.html"), f"{BASE}/butai/palangoje/")
    card = by_id(listings, "1-3713740")
    assert (card.price_eur, card.area_m2, card.rooms) == (225000, 53.4, 2)
    flat = by_id(listings, "1-3713864")
    assert flat.url == f"{BASE}/1-3713864/"  # the table only has the short link
    assert (flat.price_eur, flat.area_m2, flat.rooms) == (235000, 57.41, 2)  # "57,41 m²" comma
    assert flat.type == "apartment" and flat.plot_ares is None
    assert flat.address == card.address == "Vanagupės g., Palanga"


def test_apartments_second_page_links_to_the_third() -> None:
    listings, next_url, raw = SOURCE.parse_list(
        load("list_butai_p2.html"), f"{BASE}/butai/palangoje/puslapis/2/"
    )
    assert len(listings) == 25 and raw == 25
    assert next_url == f"{BASE}/butai/palangoje/puslapis/3/"


def test_houses_have_building_area_and_plot() -> None:
    listings, next_url, raw = SOURCE.parse_list(load("list_namai.html"), f"{BASE}/namai/palangoje/")
    assert len(listings) == 30 and raw == 30
    assert next_url == f"{BASE}/namai/palangoje/puslapis/2/"
    house = by_id(listings, "2-1771310")
    assert house.type == "house" and house.price_eur == 259200
    assert (house.area_m2, house.plot_ares, house.rooms) == (81.0, 2.0, 4)
    assert by_id(listings, "2-1803018").plot_ares == 3.44
    assert by_id(listings, "2-1797249").address == "Priešaušrio g., Palanga"


def test_land_area_is_the_plot_in_ares() -> None:
    listings, next_url, raw = SOURCE.parse_list(
        load("list_sklypai.html"), f"{BASE}/sklypai/palangoje/"
    )
    assert len(listings) == 25 and raw == 25
    assert next_url == f"{BASE}/sklypai/palangoje/puslapis/2/"
    plot = by_id(listings, "11-1467016")
    assert plot.type == "land" and plot.price_eur == 77000
    assert (plot.plot_ares, plot.area_m2, plot.rooms) == (5.0, None, None)
    assert by_id(listings, "11-1445906").plot_ares == 32.09  # commercial land is still land
    big = by_id(listings, "11-1482248")
    assert big.plot_ares == 312.0 and big.address == "Šventoji, Palanga"
    assert by_id(listings, "11-1448555").price_eur == 1198098  # "1 198 098 €"


def test_hectares_are_converted_to_ares() -> None:
    html = load("list_sklypai.html").replace("312 a<", "3.12 ha<")
    assert html != load("list_sklypai.html")
    listings, _, _ = SOURCE.parse_list(html, f"{BASE}/sklypai/palangoje/")
    assert by_id(listings, "11-1482248").plot_ares == 312.0


def test_parser_reads_structure_not_labels() -> None:
    # The same page with other labels and units: the CSS classes and the digits decide.
    url = f"{BASE}/butai/palangoje/puslapis/2/"
    original = load("list_butai_p2.html")
    relabelled = original.replace(" rooms<", " kamb.<").replace("Rooms", "Kambariu sk.")
    assert relabelled != original
    assert SOURCE.parse_list(original, url) == SOURCE.parse_list(relabelled, url)


def test_last_page_has_no_next() -> None:
    html = NEXT_LINK.sub('<a class="page-bt-disabled">»</a>', load("list_butai_p2.html"))
    html = re.sub(r'<a class="page-bt" href="[^"]*puslapis/([3-9]|\d\d)/">\s*\d+</a>', "", html)
    assert html != load("list_butai_p2.html") and "puslapis/3/" not in html
    _, next_url, _ = SOURCE.parse_list(html, f"{BASE}/butai/palangoje/puslapis/2/")
    assert next_url is None


def test_next_page_is_found_without_the_arrow_text() -> None:
    page = f"{BASE}/butai/palangoje/puslapis/2/"
    expected = f"{BASE}/butai/palangoje/puslapis/3/"
    # Arrow relabelled: the numbered link to page 3 still leads there.
    relabelled = NEXT_LINK.sub(
        lambda m: m.group(1) + "/x/" + '">Kitas</a>', load("list_butai_p2.html")
    )
    assert SOURCE.parse_list(relabelled, page)[1] == expected
    # Numbered links gone and arrow relabelled, but a rel="next" link exists.
    bare = NEXT_LINK.sub(
        '<a rel="next" href="/butai/palangoje/puslapis/3/">Kitas</a>',
        only_arrow_link(load("list_butai_p2.html")),
    )
    assert SOURCE.parse_list(bare, page)[1] == expected
    # Neither arrow nor any link to page 3: pagination stops.
    nothing = NEXT_LINK.sub("", only_arrow_link(load("list_butai_p2.html")))
    assert SOURCE.parse_list(nothing, page)[1] is None


@pytest.mark.parametrize(
    "href",
    [
        "https://www.aruodas.lt/butai/palangoje/puslapis/9/",  # not the next page
        "//evil.example/butai/palangoje/puslapis/3/",  # other host: path alone would match
    ],
)
def test_next_link_must_be_this_site_and_exactly_next(href: str) -> None:
    html = NEXT_LINK.sub(
        lambda m: m.group(1) + href + m.group(2), only_arrow_link(load("list_butai_p2.html"))
    )
    assert SOURCE.parse_list(html, f"{BASE}/butai/palangoje/puslapis/2/")[1] is None


@pytest.mark.parametrize(
    "href",
    [
        "/butai/palangoje/puslapis/9/",  # not the next page
        "/namai/palangoje/puslapis/3/",  # another category
        "/sklypai-mieste/puslapis/3/",  # robots.txt disallows it
        "/u/puslapis/3/",
    ],
)
def test_unexpected_next_links_are_ignored(href: str) -> None:
    _, next_url, _ = SOURCE.parse_list(with_next_href(href), f"{BASE}/butai/palangoje/puslapis/2/")
    assert next_url is None


def test_next_url_never_carries_a_query_string() -> None:
    html = with_next_href("/butai/palangoje/puslapis/3/?x=1")
    _, next_url, _ = SOURCE.parse_list(html, f"{BASE}/butai/palangoje/puslapis/2/")
    assert next_url == f"{BASE}/butai/palangoje/puslapis/3/"


def test_every_url_is_https_on_the_www_host() -> None:
    for name, path in (
        ("list_butai.html", "butai"),
        ("list_namai.html", "namai"),
        ("list_sklypai.html", "sklypai"),
    ):
        listings, _, _ = SOURCE.parse_list(load(name), f"{BASE}/{path}/palangoje/")
        assert all(i.url.startswith(f"{BASE}/") and "?" not in i.url for i in listings)
        assert all(
            i.thumbnail_url is None or i.thumbnail_url.startswith("https://aruodas-img.dgn.lt/")
            for i in listings
        )


def test_no_personal_data_in_parsed_fields() -> None:
    for name, path in (("list_butai.html", "butai"), ("list_namai.html", "namai")):
        listings, _, _ = SOURCE.parse_list(load(name), f"{BASE}/{path}/palangoje/")
        text = " ".join(f"{i.title} {i.address} {i.url}" for i in listings)
        assert "@" not in text and "tel:" not in text
        assert not re.search(r"\+?370\d{6}|\b86\d{7}\b", text)


def test_kauno_r_district_page() -> None:
    """Loaded live 2026-12-05 in a visible window (trimmed to five cards, developer blocks cut)."""
    url = f"{BASE}/butai/kauno-rajone/"
    listings, next_url, _ = SOURCE.parse_list(load("list_butai_kauno_r.html"), url)
    assert len(listings) == 5
    assert next_url == f"{BASE}/butai/kauno-rajone/puslapis/2/"
    first = listings[0]
    assert first.source_id == "1-3708228" and first.type == "apartment"
    assert first.address == "Šiaudinės g., Raudondvario k., Kauno r."
    assert (first.price_eur, first.area_m2, first.rooms) == (184870, 86.3, 3)
    assert all(item.address and item.address.endswith(", Kauno r.") for item in listings)


def test_page_without_results_raises() -> None:
    blocked = "<html><head><title>Access to this page has been denied</title></head></html>"
    with pytest.raises(ValueError):
        SOURCE.parse_list(blocked, f"{BASE}/butai/palangoje/")


def test_foreign_list_url_is_rejected() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list(load("list_butai.html"), f"{BASE}/sklypai-mieste/")


@pytest.mark.parametrize(
    ("name", "lat", "lon"),
    [
        ("detail_butai.html", 55.940573, 21.07042),
        ("detail_namai.html", 55.970932, 21.083847),
        ("detail_sklypai.html", 55.95429, 21.126217),
    ],
)
def test_detail_gives_coordinates(name: str, lat: float, lon: float) -> None:
    base = RawListing("aruodas", "1-1", f"{BASE}/x-1-1/", "t", "apartment", price_eur=1)
    out = SOURCE.parse_detail(load(name), base)
    assert (out.lat, out.lon) == (lat, lon)
    assert out.price_eur == 1  # nothing else is touched


def test_detail_without_a_trusted_position_keeps_the_listing() -> None:
    base = RawListing("aruodas", "1-1", f"{BASE}/x-1-1/", "t", "apartment")
    far = '<a id="thumbdirections" href="https://maps.google.lt?daddr=(55.0, 22.5)">x</a>'
    assert SOURCE.parse_detail(far, base) == base
    assert SOURCE.parse_detail("<html></html>", base) == base


@pytest.mark.parametrize(
    "href",
    [
        "https://evilaruodas.lt/skelbimai/butai-palanga-1-123456/",
        "https://aruodas.lt.evil.example/skelbimai/butai-palanga-1-123456/",
        "http://www.aruodas.lt/skelbimai/butai-palanga-1-123456/",
        "https://user@www.aruodas.lt/skelbimai/butai-palanga-1-123456/",
    ],
)
def test_ad_links_on_foreign_or_non_https_hosts_are_rejected(href: str) -> None:
    from app.scraping.sources.aruodas import _ad_of

    assert _ad_of(href) is None


def test_no_results_page_raises_no_results() -> None:
    # Saved from a real run (Neringa has no land ads): the results list is replaced by the
    # "Skelbimų pagal Jūsų paieškos kriterijus neradome" block. That is an empty search, not a
    # markup change or a block.
    with pytest.raises(NoResults):
        SOURCE.parse_list(load("list_sklypai_neringa_empty.html"), f"{BASE}/sklypai/neringoje/")


def test_empty_block_without_the_no_results_title_still_raises_value_error() -> None:
    html = (
        '<html><body><div class="ar-empty">'
        '<h2 class="ar-empty__title">Klaida</h2></div></body></html>'
    )
    with pytest.raises(ValueError):
        SOURCE.parse_list(html, f"{BASE}/sklypai/neringoje/")
