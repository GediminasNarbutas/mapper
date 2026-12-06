"""Parser tests against pages saved from capital.lt (tests/sources/fixtures/capital/).

The list fixtures are trimmed to the title and the results block; the detail fixtures keep only
the title and the map scripts (the real pages carry broker names, phones and emails). Phones and
emails in the kept parts are redacted. Never regenerate a fixture just to make a test pass."""

from pathlib import Path

import pytest

from app.scraping.base import RawListing
from app.scraping.browser import FetchedPage
from app.scraping.linkcheck import is_alive, judge
from app.scraping.sources.capital import SOURCE

FIXTURES = Path(__file__).parent / "fixtures" / "capital"
BASE = "https://www.capital.lt/lt/nekilnojamas-turtas/pirkti/palangos-m-sav/palanga"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def by_id(listings: list[RawListing], source_id: str) -> RawListing:
    return next(item for item in listings if item.source_id == source_id)


def stub() -> RawListing:
    return RawListing(
        source="capital",
        source_id="1",
        url="https://www.capital.lt/lt/x-p1",
        title="t",
        type="house",
    )


def test_search_urls_are_palanga_paths_without_query_strings() -> None:
    urls = SOURCE.search_urls(("apartment", "house", "land"))
    assert urls == [
        f"{BASE}/butai",
        f"{BASE}/namai",
        f"{BASE}/kotedzai",
        f"{BASE}/sklypai",
    ]
    assert all("?" not in u for u in urls)
    assert SOURCE.search_urls(("land",)) == [f"{BASE}/sklypai"]


def test_apartments_first_page() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_apartments_p1.html"), f"{BASE}/butai")
    assert len(listings) == 20
    assert next_url == f"{BASE}/butai?page=2"
    first = listings[0]
    assert first.source == "capital" and first.source_id == "247579"
    assert first.type == "apartment"
    assert first.price_eur == 970000 and isinstance(first.price_eur, int)
    assert (first.area_m2, first.rooms, first.plot_ares) == (305.87, 7, None)
    assert first.address == "Mokyklos g., Šventoji, Palanga"
    assert first.url.startswith("https://www.capital.lt/lt/parduodamas-butas-")
    assert first.url.endswith("-p247579")
    assert first.thumbnail_url == (
        "https://capitalcrm.lt/files/39/photos/003/265/423/files/for_export.jpg"
    )
    assert first.lat is None  # coordinates only on the detail page


def test_apartments_last_page_has_no_next() -> None:
    listings, next_url, _ = SOURCE.parse_list(
        load("list_apartments_p4.html"), f"{BASE}/butai?page=4"
    )
    assert len(listings) == 9 and next_url is None


def test_houses_page_including_missing_rooms_and_settlements() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_houses_p1.html"), f"{BASE}/namai")
    assert len(listings) == 20 and next_url == f"{BASE}/namai?page=2"
    assert {item.type for item in listings} == {"house"}
    sventoji = by_id(listings, "359036")
    assert (sventoji.price_eur, sventoji.area_m2, sventoji.rooms) == (450000, 124.0, 5)
    assert sventoji.address == "Kuršių tak., Šventoji, Palanga"
    # No rooms and no settlement ("Palangos m., Užuovėjos g."): both stay unset / minimal.
    plain = by_id(listings, "353870")
    assert plain.rooms is None and plain.area_m2 == 121.4
    assert plain.address == "Užuovėjos g., Palanga"


def test_cottages_page_maps_to_house() -> None:
    listings, next_url, _ = SOURCE.parse_list(load("list_cottages_p1.html"), f"{BASE}/kotedzai")
    assert next_url is None and len(listings) == 1
    assert listings[0].type == "house" and listings[0].address == "Šaltinio g., Monciškės, Palanga"


def test_land_plot_is_in_ares() -> None:
    listings, _, _ = SOURCE.parse_list(load("list_land_p1.html"), f"{BASE}/sklypai")
    assert len(listings) == 20 and {item.type for item in listings} == {"land"}
    first = listings[0]
    assert (first.price_eur, first.plot_ares, first.area_m2) == (120000, 11.24, None)
    assert by_id(listings, "166986").plot_ares == 3183.0  # a big Šventoji estate, in ares


def test_urls_and_thumbnails_stay_on_declared_hosts() -> None:
    assert "capitalcrm.lt" in SOURCE.image_hosts
    for name, path in (("list_apartments_p1.html", "butai"), ("list_land_p1.html", "sklypai")):
        for item in SOURCE.parse_list(load(name), f"{BASE}/{path}")[0]:
            assert item.url.startswith("https://www.capital.lt/")
            assert item.thumbnail_url and item.thumbnail_url.startswith("https://capitalcrm.lt/")


def test_sold_cards_are_skipped_but_reserved_ones_kept() -> None:
    html = load("list_apartments_p1.html")
    assert "realty-status-reserved" in html
    reserved = html.replace("realty-status-reserved", "realty-status-sold")
    assert len(SOURCE.parse_list(reserved, f"{BASE}/butai")[0]) == 18
    assert len(SOURCE.parse_list(html, f"{BASE}/butai")[0]) == 20


def test_sold_cards_count_as_raw_cards() -> None:
    html = load("list_apartments_p1.html").replace("realty-status-reserved", "realty-status-sold")
    listings, _, raw_count = SOURCE.parse_list(html, f"{BASE}/butai")
    assert (len(listings), raw_count) == (18, 20)


def test_hectares_convert_to_ares() -> None:
    html = load("list_land_p1.html").replace("11.24 a", "1.5 ha", 1)
    listings, _, _ = SOURCE.parse_list(html, f"{BASE}/sklypai")
    assert by_id(listings, "358672").plot_ares == 150.0


def test_non_results_page_raises() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list("<html><body>blocked</body></html>", f"{BASE}/butai")


def test_unknown_category_url_raises() -> None:
    with pytest.raises(ValueError):
        SOURCE.parse_list(load("list_land_p1.html"), "https://www.capital.lt/lt/garazai")


def test_detail_reads_coordinates() -> None:
    out = SOURCE.parse_detail(load("detail_house.html"), stub())
    assert (out.lat, out.lon) == (56.0034, 21.0969)
    assert SOURCE.parse_detail(load("detail_apartment.html"), stub()).lat == 55.9715


def test_detail_without_point_or_out_of_range_keeps_listing() -> None:
    listing = stub()
    assert SOURCE.parse_detail("<html></html>", listing) == listing
    far = "<script>var point = {lat: 10.5, lng: 21.0};</script>"
    assert SOURCE.parse_detail(far, listing) == listing


# ---- live detail page (2026-12-05): full page, redacted --------------------------------------

ALIVE_URL = (
    "https://www.capital.lt/lt/parduodamas-2-kambariu-butas-palangos-centre-"
    "su-privacia-terasa-p187909"
)


def test_full_alive_detail_page_still_yields_coordinates() -> None:
    out = SOURCE.parse_detail(load("detail_full_alive.html"), stub())
    assert out.lat is not None and out.lon is not None
    assert 55.9 < out.lat < 56.1 and 20.9 < out.lon < 21.2


def test_full_alive_detail_page_is_not_gone() -> None:
    """The page's own object has no status class; the related-ad cards (other ids, some
    `realty-status-new`) and hidden "Parduota" labels must not make it look sold."""
    html = load("detail_full_alive.html")
    assert "realty-status-" in html and "label-sold" in html  # the traps are really in the page
    assert SOURCE.listing_gone(html, "187909") is None
    page = FetchedPage(url=ALIVE_URL, status=200, html=html)
    assert judge(SOURCE, ALIVE_URL, "187909", page) is None
    assert is_alive(SOURCE, ALIVE_URL, "187909", page)


def test_a_real_sold_detail_page_is_gone() -> None:
    """Loaded live 2026-12-05 (trimmed): the page keeps status 200 and an ordinary title; only the
    gallery sticker and the "Statusas" row of the info table say it is sold."""
    html = load("detail_gone_sold.html")
    url = (
        "https://www.capital.lt/lt/parduodamas-namas-pranciskoniu-5-oji-g-15-"
        "pranciskoniu-vs-12557-kvm-ploto-p359072"
    )
    assert SOURCE.listing_gone(html, "359072") == "status: sold"
    page = FetchedPage(url=url, status=200, html=html)
    assert judge(SOURCE, url, "359072", page) == "status: sold"


def test_only_the_listings_own_status_counts() -> None:
    def info(status: str) -> str:
        return (
            f'<table><tr class="realty-info-line"><td>Statusas</td><td>{status}</td></tr></table>'
        )

    assert SOURCE.listing_gone(info("Parduotas"), "1") == "status: sold"
    assert SOURCE.listing_gone(info("Parduota"), "1") == "status: sold"
    assert SOURCE.listing_gone(info("Išnuomotas"), "1") == "status: rented"
    assert SOURCE.listing_gone(info("Aktyvus"), "1") is None
    assert SOURCE.listing_gone(info("Rezervuotas"), "1") is None  # may come back on the market
    related = f'<div class="realty-similars">{info("Parduotas")}</div>'
    assert SOURCE.listing_gone(info("Aktyvus") + related, "1") is None
    sticker = (
        '<div class="realty-sticker realty-sticker-sold"><span>Parduotas objektas</span></div>'
    )
    assert SOURCE.listing_gone(sticker, "1") == "status: sold"
    assert SOURCE.listing_gone(f'<div class="realty-similars">{sticker}</div>', "1") is None


# ---- Kauno r. sav. (district) apartments, loaded live 2026-12-05 -----------------------------

DISTRICT_URL = "https://www.capital.lt/lt/nekilnojamas-turtas/pirkti/butai/kauno-r-sav"


@pytest.mark.parametrize(
    ("fixture", "category", "kind"),
    [
        ("list_houses_vilniaus_r.html", "namai", "house"),
        ("list_land_vilniaus_r.html", "sklypai", "land"),
    ],
)
def test_vilnius_district_pages_get_vilniaus_r_addresses(fixture, category, kind) -> None:
    url = f"https://www.capital.lt/lt/nekilnojamas-turtas/pirkti/vilniaus-r-sav/{category}"
    listings, next_url, raw = SOURCE.parse_list(load(fixture), url)
    assert raw == 4 and listings
    assert next_url == f"{url}?page=2"
    assert all(item.type == kind for item in listings)
    assert all(item.address and item.address.endswith(", Vilniaus r.") for item in listings)


def test_district_page_gets_kauno_r_addresses() -> None:
    listings, next_url, raw = SOURCE.parse_list(
        load("list_apartments_kauno_r.html"), DISTRICT_URL + "?page=1"
    )
    assert raw == len(listings) == 8
    assert next_url == f"{DISTRICT_URL}?page=2"
    first = listings[0]
    assert first.source_id == "359758" and first.type == "apartment"
    assert first.address == "Versmės g., Jonučių II k., Kauno r."
    assert (first.rooms, first.area_m2) == (2, 53.93)
    assert all(item.address and item.address.endswith(", Kauno r.") for item in listings)
    assert all("Kaunas" not in (item.address or "") for item in listings)


NERINGA = "https://www.capital.lt/lt/nekilnojamas-turtas/pirkti/neringos-sav"


@pytest.mark.parametrize(
    ("fixture", "category", "kind", "count"),
    [
        ("list_apartments_neringa.html", "butai", "apartment", 20),
        ("list_houses_neringa.html", "namai", "house", 7),
    ],
)
def test_neringa_pages_are_neringa_addresses(fixture, category, kind, count) -> None:
    """Loaded live 2026-12-06: no city level, cards "Neringos sav., Neringos m., <street>"."""
    url = f"{NERINGA}/{category}"
    listings, next_url, raw = SOURCE.parse_list(load(fixture), url)
    assert raw == count and listings
    assert all(item.type == kind for item in listings)
    assert all(item.address and item.address.endswith(", Neringa") for item in listings)
    assert (next_url is not None) == (category == "butai")  # 20 flats fill a page, 7 houses do not


def test_neringa_empty_land_search_is_no_results() -> None:
    from app.scraping.base import NoResults

    with pytest.raises(NoResults):
        SOURCE.parse_list(load("list_land_neringa_empty.html"), f"{NERINGA}/sklypai")


def test_zero_cards_without_the_empty_marker_is_not_no_results() -> None:
    """A results block that is simply empty may be a block or changed markup: not "no ads"."""
    html = load("list_land_neringa_empty.html").replace("Objektų nerasta", "")
    assert SOURCE.parse_list(html, f"{NERINGA}/sklypai") == ([], None, 0)
