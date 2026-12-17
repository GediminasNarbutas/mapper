"""Parser tests against pages saved from rinka.lt (tests/sources/fixtures/rinka/).

rinka.lt was rebuilt in 2026-12 (city as a URL path prefix, new card markup). Captured from the
live site and trimmed (2026-12-18): list_kaunas_apartments.html (cards of the Kaunas page),
list_apartments_kauno_r.html (the whole Kauno r. page) and detail_apartment_kauno_r.html.
HAND-ADAPTED to the new markup from the older captures (same listings, relative links, "85000 €"
prices, "Pirmyn >" link; a few cards and prices are made up): list_apartments_p1/p3.html,
list_houses_p1.html, list_land_p1.html, list_land_neringa_empty.html. The detail_apartment/house/
land.html pages are the older captures; the site's detail pages did not change.

List fixtures keep the results section; ad descriptions are replaced with "redacted" (they carry
sellers' names and phone numbers). Detail fixtures keep only the title and the attribute list.
Never regenerate a fixture just to make a test pass."""

from pathlib import Path

import pytest

from app.scraping.base import NoResults, RawListing
from app.scraping.sources.rinka import SOURCE

FIXTURES = Path(__file__).parent / "fixtures" / "rinka"
CAT = "https://www.rinka.lt/palanga/nekilnojamojo-turto-skelbimai"
FILTER = "per_page=24"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def by_id(listings: list[RawListing], source_id: str) -> RawListing:
    return next(item for item in listings if item.source_id == source_id)


def test_search_urls_put_the_city_in_the_path_and_ask_for_big_pages() -> None:
    urls = SOURCE.search_urls(("apartment", "house", "land"))
    assert urls == [
        f"{CAT}/parduodami-butai?{FILTER}",
        f"{CAT}/parduodami-namai?{FILTER}",
        f"{CAT}/parduodami-sklypai?{FILTER}",
    ]
    assert SOURCE.search_urls(("land",)) == [f"{CAT}/parduodami-sklypai?{FILTER}"]


def test_apartments_first_page_reads_relative_links_and_keeps_the_city_path() -> None:
    page_url = f"{CAT}/parduodami-butai?{FILTER}"
    listings, next_url, raw = SOURCE.parse_list(load("list_apartments_p1.html"), page_url)
    assert len(listings) == 3 and raw == 3
    assert next_url == f"{CAT}/parduodami-butai?per_page=24&page=2"
    first = listings[0]
    assert first.source == "rinka" and first.source_id == "5083765" and first.type == "apartment"
    assert first.price_eur == 85000 and isinstance(first.price_eur, int)
    assert first.rooms == 1 and first.address == "Palanga"
    assert first.url == (
        "https://www.rinka.lt/skelbimas/parduodamas-1-kambario-butas-sventojoje-mokyklos-g-id-5083765"
    )
    assert first.thumbnail_url == (
        "https://www.rinka.lt/storage/24503927/conversions/0Z7A5376-Edit-big.jpg"
    )


def test_next_url_increments_an_existing_page_parameter() -> None:
    page_url = f"{CAT}/parduodami-butai?{FILTER}&page=2"
    html = load("list_apartments_p1.html").replace("page=2&amp;", "page=3&amp;")  # a page-2 view
    _, next_url, _ = SOURCE.parse_list(html, page_url)
    assert next_url == f"{CAT}/parduodami-butai?per_page=24&page=3"


def test_pirmyn_link_that_does_not_lead_forward_is_no_next_page() -> None:
    page_url = f"{CAT}/parduodami-butai?{FILTER}"
    html = load("list_apartments_p1.html")
    # a "Pirmyn" that points at the current page, or has no href at all (disabled)
    assert SOURCE.parse_list(html.replace("page=2&amp;", "page=1&amp;"), page_url)[1] is None
    link = "/palanga/nekilnojamojo-turto-skelbimai/parduodami-butai?page=2&amp;per_page=24"
    disabled = html.replace(f'<a href="{link}">Pirmyn', "<a>Pirmyn")
    assert "<a>Pirmyn" in disabled
    assert SOURCE.parse_list(disabled, page_url)[1] is None


def test_pirmyn_text_outside_the_pagination_block_is_ignored() -> None:
    page_url = f"{CAT}/parduodami-butai?{FILTER}"
    html = load("list_apartments_p3.html").replace(
        "</main>", '<a href="/x?page=9">Pirmyn &gt;</a></main>'
    )
    assert SOURCE.parse_list(html, f"{page_url}&page=3")[1] is None


def test_empty_results_grid_with_zero_count_is_no_results() -> None:
    html = (
        '<html><body><section class="ads-listing"><div class="listControlBlock">'
        'Rasta <!-- -->0<!-- --> skelbimų</div><div id="adsBlock" class="grid"></div>'
        "</section></body></html>"
    )
    with pytest.raises(NoResults):
        SOURCE.parse_list(html, f"{CAT}/parduodami-sklypai")


def test_empty_results_grid_without_the_zero_count_is_not_an_error_by_itself() -> None:
    html = '<html><body><section class="ads-listing"><div id="adsBlock"></div></section></body>'
    assert SOURCE.parse_list(html, f"{CAT}/parduodami-sklypai") == ([], None, 0)


def test_empty_city_field_means_the_site_ignored_the_city_filter() -> None:
    html = load("list_apartments_p1.html").replace('value="Palanga"', 'value=""')
    assert 'name="city" value=""' in html
    with pytest.raises(ValueError, match="city filter"):
        SOURCE.parse_list(html, f"{CAT}/parduodami-butai?{FILTER}")


def test_missing_city_field_is_tolerated() -> None:
    html = load("list_apartments_p1.html")
    field = '<input type="text" placeholder="Miestas" readonly="" name="city" value="Palanga">'
    html = html.replace(field, "")
    assert 'name="city"' not in html
    assert SOURCE.parse_list(html, f"{CAT}/parduodami-butai?{FILTER}")[0]


def test_card_links_with_query_or_trailing_slash_still_give_an_id() -> None:
    html = load("list_apartments_p1.html").replace('-id-5083765"', '-id-5083765/?ref=x"')
    listings, _, _ = SOURCE.parse_list(html, f"{CAT}/parduodami-butai?{FILTER}")
    assert listings[0].source_id == "5083765"


def test_apartments_last_page_has_no_next() -> None:
    page_url = f"{CAT}/parduodami-butai?{FILTER}&page=3"
    listings, next_url, raw = SOURCE.parse_list(load("list_apartments_p3.html"), page_url)
    assert len(listings) == 2 and raw == 2
    assert next_url is None  # only "< Atgal" is left, no "Pirmyn >"
    flat = by_id(listings, "5039286")
    assert flat.area_m2 == 35.0 and flat.price_eur == 59500  # area read from the title
    assert by_id(listings, "5038822").rooms == 2
    assert by_id(listings, "5038822").price_eur is None  # "Nenurodyta"


def test_houses_page_maps_cottages_to_house() -> None:
    page_url = f"{CAT}/parduodami-namai?{FILTER}"
    listings, next_url, _ = SOURCE.parse_list(load("list_houses_p1.html"), page_url)
    assert len(listings) == 2
    assert next_url == f"{CAT}/parduodami-namai?per_page=24&page=2"
    assert {item.type for item in listings} == {"house"}
    first = listings[0]
    assert first.source_id == "5083942" and first.price_eur == 585000 and first.area_m2 == 295.0


def test_land_page_skips_placeholder_image_and_has_no_area_from_title() -> None:
    page_url = f"{CAT}/parduodami-sklypai?{FILTER}"
    listings, next_url, _ = SOURCE.parse_list(load("list_land_p1.html"), page_url)
    assert [item.source_id for item in listings] == ["5026087", "4950954"]
    assert next_url is None
    assert listings[0].thumbnail_url is None  # /img/default/list-big.png is the "no photo" grey box
    assert listings[1].price_eur == 25000
    assert all(item.area_m2 is None and item.type == "land" for item in listings)


def test_wanted_and_rental_titles_are_dropped_but_counted_as_raw() -> None:
    wanted = '<span itemprop="name">Perku sklypą Palangoje</span>'
    html = load("list_land_p1.html").replace('<span itemprop="name">Sklypas</span>', wanted)
    page_url = f"{CAT}/parduodami-sklypai?{FILTER}"
    listings, _, raw = SOURCE.parse_list(html, page_url)
    assert raw == 2 and [item.source_id for item in listings] == ["4950954"]


def test_price_not_given_is_none_and_old_decimal_prices_still_parse() -> None:
    html = load("list_land_p1.html").replace("10000 €", "Nenurodyta")
    listings, _, _ = SOURCE.parse_list(html, f"{CAT}/parduodami-sklypai?{FILTER}")
    assert listings[0].price_eur is None
    html = load("list_land_p1.html").replace("10000 €", "10000,00 €")
    listings, _, _ = SOURCE.parse_list(html, f"{CAT}/parduodami-sklypai?{FILTER}")
    assert listings[0].price_eur == 10000


def test_page_without_results_block_raises() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list("<html><body>Cloudflare</body></html>", f"{CAT}/parduodami-butai")


def test_no_results_page_raises_no_results_and_ignores_the_newest_strip() -> None:
    # A region with no ads in the category (Neringa plots). The fixture ends with a synthetic
    # `.ad` card outside the results section (the unfiltered newest strip): not read.
    page_url = "https://www.rinka.lt/neringa/nekilnojamojo-turto-skelbimai/parduodami-sklypai"
    html = load("list_land_neringa_empty.html")
    assert 'class="ad"' in html
    with pytest.raises(NoResults):
        SOURCE.parse_list(html, page_url + "?per_page=24")


def test_header_only_zero_count_is_also_a_no_results_page() -> None:
    # The live page splits the count with HTML comments ("Rasta <!-- -->0<!-- --> skelbimų").
    html = (
        '<html><body><section class="ads-listing"><div class="listControlBlock">'
        "Rasta <!-- -->0<!-- --> skelbimų</div></section></body></html>"
    )
    with pytest.raises(NoResults):
        SOURCE.parse_list(html, f"{CAT}/parduodami-sklypai")


def test_results_section_without_the_no_results_notice_still_raises() -> None:
    html = '<html><body><section class="ads-listing"><p>Something else</p></section></body></html>'
    with pytest.raises(ValueError):
        SOURCE.parse_list(html, f"{CAT}/parduodami-sklypai")


def test_unknown_category_url_raises() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list(load("list_land_p1.html"), "https://www.rinka.lt/x")


def test_old_query_filter_url_is_not_a_known_page() -> None:
    # The city filter in the query is ignored by the site now (it would list all of Lithuania).
    url = "https://www.rinka.lt/nekilnojamojo-turto-skelbimai/parduodami-butai?cities%5B%5D=89"
    with pytest.raises(ValueError):
        SOURCE.parse_list(load("list_apartments_p1.html"), url)


def stub(kind: str = "apartment") -> RawListing:
    return RawListing(
        source="rinka",
        source_id="1",
        url="https://www.rinka.lt/skelbimas/x-id-1",
        title="t",
        type=kind,  # type: ignore[arg-type]
        address="Palanga",
    )


def test_detail_apartment_gives_area_rooms_and_street_address() -> None:
    out = SOURCE.parse_detail(load("detail_apartment.html"), stub())
    assert (out.area_m2, out.rooms, out.plot_ares) == (25.0, 1, None)
    assert out.address == "Mokyklos g., Šventoji, Palanga"


def test_detail_of_the_rebuilt_site_has_comment_split_labels() -> None:
    listing = stub()
    listing.region = "kaunas"
    listing.address = "Kauno r."
    out = SOURCE.parse_detail(load("detail_apartment_kauno_r.html"), listing)
    assert (out.area_m2, out.rooms) == (33.5, 1)
    assert out.address == "Sausio 13-osios g., Sitkūnai, Kauno r."


def test_detail_house_gives_plot_in_ares() -> None:
    out = SOURCE.parse_detail(load("detail_house.html"), stub("house"))
    assert (out.area_m2, out.rooms, out.plot_ares) == (65.0, 3, 5.0)
    assert out.address == "Austrinio g., Palanga"


def test_detail_land_gives_plot_and_keeps_missing_fields() -> None:
    listing = stub("land")
    listing.area_m2 = 7.0  # whatever the list page knew survives when the detail lacks it
    out = SOURCE.parse_detail(load("detail_land.html"), listing)
    assert out.plot_ares == 12.0 and out.area_m2 == 7.0
    assert out.address == "Svarainių 5-asis tak., Šventoji, Palanga"


def test_detail_land_never_sets_area_m2() -> None:
    html = load("detail_land.html").replace("Sklypo plotas arais", "Bendras plotas, m²")
    out = SOURCE.parse_detail(html, stub("land"))
    assert out.area_m2 is None


def test_detail_without_attributes_returns_listing_unchanged() -> None:
    listing = stub()
    assert SOURCE.parse_detail("<html></html>", listing) == listing
