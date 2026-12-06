"""Region support of every source: golden search URLs, robots-safe forms, Kaunas parsing."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app.core.regions import REGION_KEYS
from app.scraping.base import LISTING_TYPES
from app.scraping.sources import ALL_SOURCES, aruodas, capital, domoplius, kampas, rinka, skelbiu

FIXTURES = Path(__file__).parent / "fixtures"
ALL = tuple(LISTING_TYPES)


def urls(source, region: str | None) -> list[str]:
    return ALL_SOURCES[source].search_urls(ALL, region)


def load(site: str, name: str) -> str:
    return (FIXTURES / site / name).read_text(encoding="utf-8")


# ---- golden URLs ---------------------------------------------------------------------------


def test_domoplius_urls() -> None:
    assert urls("domoplius", "kaunas") == [
        "https://domoplius.lt/skelbimai/butai/pardavimas/kaunas",
        "https://domoplius.lt/skelbimai/namai-kotedzai-sodai/pardavimas/kaunas",
        "https://domoplius.lt/skelbimai/sklypai/pardavimas/kaunas",
    ]
    slugs = {r: urls("domoplius", r)[0].rsplit("/", 1)[1] for r in REGION_KEYS}
    assert slugs == {r: r for r in REGION_KEYS}  # the site's slugs equal our keys


def test_kampas_urls() -> None:
    assert urls("kampas", "kaunas") == [
        "https://www.kampas.lt/butai-kaune",
        "https://www.kampas.lt/namai-kaune",
        "https://www.kampas.lt/sodo-namai-kaune",
        "https://www.kampas.lt/sklypai-kaune",
        # the district comes after the city; its house/land pages were loaded live 2026-12-05
        "https://www.kampas.lt/butai-kauno-rajone",
        "https://www.kampas.lt/namai-kauno-rajone",
        "https://www.kampas.lt/sklypai-kauno-rajone",
    ]
    slugs = {
        r: urls("kampas", r)[0].removeprefix("https://www.kampas.lt/butai-") for r in REGION_KEYS
    }
    assert slugs == {
        "palanga": "palangoje", "neringa": "neringoje", "vilnius": "vilniuje", "kaunas": "kaune",
        "klaipeda": "klaipedoje", "siauliai": "siauliuose", "panevezys": "panevezyje",
    }  # fmt: skip


def test_capital_urls() -> None:
    root = "https://www.capital.lt/lt/nekilnojamas-turtas/pirkti"
    assert urls("capital", "kaunas") == [
        f"{root}/kauno-m-sav/kaunas/butai",
        f"{root}/kauno-m-sav/kaunas/namai",
        f"{root}/kauno-m-sav/kaunas/kotedzai",
        f"{root}/kauno-m-sav/kaunas/sklypai",
        f"{root}/butai/kauno-r-sav",  # Kauno r. pages, all loaded live 2026-12-05
        f"{root}/kauno-r-sav/namai",
        f"{root}/kauno-r-sav/sklypai",
    ]
    assert urls("capital", "palanga")[0] == f"{root}/palangos-m-sav/palanga/butai"
    assert urls("capital", "vilnius")[0] == f"{root}/vilniaus-m-sav/vilnius/butai"
    assert urls("capital", "klaipeda")[0] == f"{root}/klaipedos-m-sav/klaipeda/butai"
    # Neringa has no city level; flats, houses and land were loaded live (2026-12-06), cottages not.
    assert urls("capital", "neringa") == [
        f"{root}/neringos-sav/{c}" for c in ("butai", "namai", "sklypai")
    ]
    for region, city in (
        ("siauliai", "siauliu-m-sav/siauliai"),
        ("panevezys", "panevezio-m-sav/panevezys"),
    ):
        assert urls("capital", region)[0] == f"{root}/{city}/butai"  # flats loaded live 2026-12-06


def test_rinka_urls() -> None:
    ids = {r: parse_qs(urlsplit(urls("rinka", r)[0]).query)["cities[]"] for r in REGION_KEYS}
    assert ids == {
        "palanga": ["89"], "neringa": ["96"], "vilnius": ["2"], "kaunas": ["21"],
        "klaipeda": ["58"], "siauliai": ["48"], "panevezys": ["38"],
    }  # fmt: skip
    base = "https://www.rinka.lt/nekilnojamojo-turto-skelbimai"
    assert urls("rinka", "kaunas") == [
        f"{base}/parduodami-butai?cities%5B%5D=21&per_page=24",
        f"{base}/parduodami-namai?cities%5B%5D=21&per_page=24",
        f"{base}/parduodami-sklypai?cities%5B%5D=21&per_page=24",
        f"{base}/parduodami-butai?cities%5B%5D=22&per_page=24",
        f"{base}/parduodami-namai?cities%5B%5D=22&per_page=24",
        f"{base}/parduodami-sklypai?cities%5B%5D=22&per_page=24",
    ]


def test_aruodas_urls() -> None:
    assert urls("aruodas", "kaunas") == [
        "https://www.aruodas.lt/butai/kaune/",
        "https://www.aruodas.lt/namai/kaune/",
        "https://www.aruodas.lt/sklypai/kaune/",
        "https://www.aruodas.lt/butai/kauno-rajone/",
        "https://www.aruodas.lt/namai/kauno-rajone/",
        "https://www.aruodas.lt/sklypai/kauno-rajone/",
    ]
    slugs = {r: urls("aruodas", r)[0].split("/")[-2] for r in REGION_KEYS}
    assert slugs == {
        "palanga": "palangoje", "neringa": "neringoje", "vilnius": "vilniuje", "kaunas": "kaune",
        "klaipeda": "klaipedoje", "siauliai": "siauliuose", "panevezys": "panevezyje",
    }  # fmt: skip


def test_skelbiu_urls() -> None:
    assert urls("skelbiu", "kaunas") == [
        "https://www.skelbiu.lt/skelbimai/?category_id=41&cities=43",
        "https://www.skelbiu.lt/skelbimai/?category_id=42&cities=43",
        "https://www.skelbiu.lt/skelbimai/?category_id=43&cities=43",
        "https://www.skelbiu.lt/skelbimai/?category_id=41&cities=63",
        "https://www.skelbiu.lt/skelbimai/?category_id=42&cities=63",
        "https://www.skelbiu.lt/skelbimai/?category_id=43&cities=63",
    ]
    ids = {r: parse_qs(urlsplit(urls("skelbiu", r)[0]).query)["cities"] for r in REGION_KEYS}
    assert ids == {
        "palanga": ["121"], "neringa": ["120"], "vilnius": ["465"], "kaunas": ["43"],
        "klaipeda": ["119"], "siauliai": ["265"], "panevezys": ["211"],
    }  # fmt: skip
    assert skelbiu.SKELBIU_CITY_IDS["palanga"] == "121"


def test_palanga_urls_are_unchanged() -> None:
    assert (
        urls("domoplius", "palanga")[0] == "https://domoplius.lt/skelbimai/butai/pardavimas/palanga"
    )
    assert urls("aruodas", "palanga")[0] == "https://www.aruodas.lt/butai/palangoje/"
    assert urls("kampas", "palanga")[0] == "https://www.kampas.lt/butai-palangoje"
    assert urls("skelbiu", "palanga")[0].endswith("?category_id=41&cities=121")


@pytest.mark.parametrize("name", ["pajuriobustai", "kurortont"])
def test_palanga_only_agencies(name: str) -> None:
    assert urls(name, "palanga") != []
    for region in REGION_KEYS[1:]:
        assert urls(name, region) == []
    assert ALL_SOURCES[name].regions == frozenset({"palanga"})


def test_ntpulsas_is_region_agnostic() -> None:
    source = ALL_SOURCES["ntpulsas"]
    assert source.region_agnostic is True
    assert source.search_urls(ALL, None) == [
        "https://www.ntpulsas.lt/butai-",
        "https://www.ntpulsas.lt/namai-",
        "https://www.ntpulsas.lt/sklypai-",
    ]
    assert source.search_urls(ALL, "kaunas") == []  # not a Kaunas source


@pytest.mark.parametrize("name", list(ALL_SOURCES))
def test_unknown_region_gives_no_urls_and_regions_are_valid_keys(name: str) -> None:
    source = ALL_SOURCES[name]
    assert source.search_urls(ALL, "mars") == []
    assert source.regions <= set(REGION_KEYS)
    for region in source.regions:
        assert source.search_urls(ALL, region) or source.region_agnostic, (name, region)


DISALLOWED = {
    "skelbiu": {"keywords", "orderBy", "detailsSearch", "mod", "facets", "mainCity", "type"},
    "kampas": {"sort", "min", "max", "region"},
    "domoplius": {"sort", "per_page", "city", "location", "settlement", "rooms", "bounds"},
}


@pytest.mark.parametrize("name", ["skelbiu", "kampas", "domoplius", "aruodas", "capital"])
def test_only_robots_allowed_query_parameters(name: str) -> None:
    allowed = {"skelbiu": {"category_id", "cities"}}.get(name, set())
    for region in ALL_SOURCES[name].regions:
        for url in urls(name, region):
            assert set(parse_qs(urlsplit(url).query)) <= allowed, url
            assert url.startswith("https://") and urlsplit(url).hostname.endswith(name + ".lt")


def test_skelbiu_next_url_keeps_the_regions_city_and_nothing_else() -> None:
    html = load("skelbiu", "list_butai.html").replace(
        "category_id=41&amp;cities=121", "category_id=41&amp;cities=43"
    )
    first = skelbiu.SOURCE.search_urls(("apartment",), "kaunas")[0]
    # The page's rel=next is only a signal; the next URL is rebuilt with Kaunas' id.
    _, next_url, _ = skelbiu.SOURCE.parse_list(html, first)
    assert next_url == "https://www.skelbiu.lt/skelbimai/2?category_id=41&cities=43"
    with pytest.raises(ValueError):
        skelbiu.SOURCE.parse_list(
            html, "https://www.skelbiu.lt/skelbimai/?category_id=41&cities=999"
        )
    with pytest.raises(ValueError):  # no city filter = whole country
        skelbiu.SOURCE.parse_list(html, "https://www.skelbiu.lt/skelbimai/?category_id=41")


def test_aruodas_pagination_stays_in_the_region() -> None:
    html = load("aruodas", "list_butai.html")
    url = "https://www.aruodas.lt/butai/kaune/"
    _, next_url, _ = aruodas.SOURCE.parse_list(html, url)
    # The fixture's own links lead to /butai/palangoje/puslapis/2/: not Kaunas' next page.
    assert next_url is None
    _, next_url, _ = aruodas.SOURCE.parse_list(html, "https://www.aruodas.lt/butai/palangoje/")
    assert next_url == "https://www.aruodas.lt/butai/palangoje/puslapis/2/"
    with pytest.raises(ValueError):
        aruodas.SOURCE.parse_list(html, "https://www.aruodas.lt/butai/mars/")


# ---- parsing real Kaunas pages (trimmed fixtures from live loads, 2026-11-10) ----------------


def test_domoplius_kaunas_page() -> None:
    listings, next_url, raw = domoplius.SOURCE.parse_list(
        load("domoplius", "list_kaunas_apartments.html"),
        "https://domoplius.lt/skelbimai/butai/pardavimas/kaunas",
    )
    assert raw == 3 and len(listings) == 3
    assert next_url == "https://domoplius.lt/skelbimai/butai/pardavimas/kaunas?page=2"
    assert all(item.address and item.address.endswith(", Kaunas") for item in listings)
    assert listings[0].address == "Savanorių pr., Žaliakalnis, Kaunas"


def test_kampas_kaunas_page() -> None:
    listings, _, raw = kampas.SOURCE.parse_list(
        load("kampas", "list_kaunas_apartments.html"), "https://www.kampas.lt/butai-kaune"
    )
    assert raw == 3 and len(listings) == 3
    assert all(item.address and item.address.endswith(", Kaunas") for item in listings)
    assert all(item.type == "apartment" and item.price_eur for item in listings)
    assert "Palanga" not in " ".join(item.address or "" for item in listings)


def test_capital_kaunas_page() -> None:
    listings, next_url, raw = capital.SOURCE.parse_list(
        load("capital", "list_kaunas_apartments.html"),
        "https://www.capital.lt/lt/nekilnojamas-turtas/pirkti/kauno-m-sav/kaunas/butai",
    )
    assert raw == 3 and len(listings) >= 1
    assert listings[0].address == "Kęstučio g., Centras, Kaunas"
    assert all(item.address and item.address.endswith("Kaunas") for item in listings)


def test_rinka_kaunas_page_and_detail_town() -> None:
    url = rinka.SOURCE.search_urls(("apartment",), "kaunas")[0]
    listings, _, raw = rinka.SOURCE.parse_list(load("rinka", "list_kaunas_apartments.html"), url)
    assert raw == 3 and len(listings) == 3
    assert {item.address for item in listings} == {"Kaunas"}
    # parse_detail names the listing's own town, not Palanga.
    import dataclasses

    detail = (FIXTURES / "rinka" / "detail_apartment.html").read_text(encoding="utf-8")
    base = dataclasses.replace(listings[0], region="kaunas", address=None)
    address = rinka.SOURCE.parse_detail(detail, base).address
    assert address is None or address.endswith("Kaunas")


# ---- districts: Kauno r. sav. and Vilniaus r. sav. belong to Kaunas and Vilnius (B1) ----------


def test_district_urls_follow_the_city_urls() -> None:
    """Per source: the city URLs first, then the district's. Vilnius and Kaunas only."""
    assert urls("aruodas", "vilnius") == [
        *(f"https://www.aruodas.lt/{c}/vilniuje/" for c in ("butai", "namai", "sklypai")),
        *(f"https://www.aruodas.lt/{c}/vilniaus-rajone/" for c in ("butai", "namai", "sklypai")),
    ]
    assert [parse_qs(urlsplit(u).query)["cities"] for u in urls("skelbiu", "vilnius")] == [
        ["465"], ["465"], ["465"], ["466"], ["466"], ["466"],  # Vilniaus r. id from the user
    ]  # fmt: skip
    assert [parse_qs(urlsplit(u).query)["cities[]"] for u in urls("rinka", "vilnius")] == [
        ["2"], ["2"], ["2"], ["3"], ["3"], ["3"],
    ]  # fmt: skip
    assert urls("kampas", "vilnius")[-3:] == [
        f"https://www.kampas.lt/{c}-vilniaus-rajone" for c in ("butai", "namai", "sklypai")
    ]
    capital_root = "https://www.capital.lt/lt/nekilnojamas-turtas/pirkti"
    assert urls("capital", "kaunas")[-3] == f"{capital_root}/butai/kauno-r-sav"  # city first


@pytest.mark.parametrize("name", ["aruodas", "skelbiu", "kampas", "rinka"])
def test_only_kaunas_and_vilnius_get_district_urls(name: str) -> None:
    for region in REGION_KEYS:
        count = len(urls(name, region))
        has_district = region in ("kaunas", "vilnius")
        city_only = len(ALL) if name != "kampas" else len(ALL) + 1  # kampas: + garden houses
        district_urls = len(ALL)
        expected = city_only + (district_urls if has_district else 0)
        assert count == expected, (name, region)


def test_domoplius_has_no_district_url() -> None:
    """domoplius has no district landing page (only towns such as Garliava)."""
    for region in ("kaunas", "vilnius"):
        assert not any("rajon" in u or "r-sav" in u for u in urls("domoplius", region))
    assert len(urls("domoplius", "kaunas")) == 3


def test_capital_district_urls_for_kaunas_and_vilnius_only() -> None:
    """All six pages were loaded live (2026-12-05); no cottage district page is requested."""
    root = "https://www.capital.lt/lt/nekilnojamas-turtas/pirkti"
    assert urls("capital", "vilnius")[-3:] == [
        f"{root}/vilniaus-r-sav/{c}" for c in ("butai", "namai", "sklypai")
    ]
    assert len(urls("capital", "vilnius")) == len(urls("capital", "kaunas")) == 7
    assert len(urls("capital", "palanga")) == 4


def test_district_urls_use_only_robots_allowed_forms() -> None:
    for name in ("aruodas", "skelbiu", "kampas", "rinka", "capital"):
        for url in urls(name, "kaunas")[-3:]:
            query = set(parse_qs(urlsplit(url).query))
            assert query <= {
                "skelbiu": {"category_id", "cities"},
                "rinka": {"cities[]", "per_page"},
            }.get(name, set()), url


def test_aruodas_district_page_parses_and_paginates_inside_the_district() -> None:
    html = load("aruodas", "list_butai.html").replace("palangoje", "kauno-rajone")
    url = "https://www.aruodas.lt/butai/kauno-rajone/"
    listings, next_url, _ = aruodas.SOURCE.parse_list(html, url)
    assert listings
    assert next_url == "https://www.aruodas.lt/butai/kauno-rajone/puslapis/2/"
    assert all(item.address and item.address.endswith(", Kauno r.") for item in listings)
    # The city's pagination link does not lead the district crawl to the city, or the reverse.
    _, wrong, _ = aruodas.SOURCE.parse_list(
        load("aruodas", "list_butai.html").replace("palangoje", "kaune"), url
    )
    assert wrong is None


def test_aruodas_empty_district_search_is_no_results() -> None:
    from app.scraping.base import NoResults

    with pytest.raises(NoResults):
        aruodas.SOURCE.parse_list(
            load("aruodas", "list_sklypai_neringa_empty.html"),
            "https://www.aruodas.lt/sklypai/vilniaus-rajone/",
        )


def test_skelbiu_district_page_keeps_its_own_city_id() -> None:
    html = load("skelbiu", "list_butai.html")
    first = skelbiu.SOURCE.search_urls(("apartment",), "vilnius")[1]
    assert first.endswith("cities=466")
    listings, next_url, _ = skelbiu.SOURCE.parse_list(html, first)
    assert listings
    assert next_url == "https://www.skelbiu.lt/skelbimai/2?category_id=41&cities=466"
    assert all(item.address and item.address.endswith(", Vilniaus r.") for item in listings)
    city_page, _, _ = skelbiu.SOURCE.parse_list(
        html, skelbiu.SOURCE.search_urls(("apartment",), "vilnius")[0]
    )
    assert all(item.address and item.address.endswith(", Vilnius") for item in city_page)


def test_kampas_district_page_gets_the_district_label() -> None:
    html = load("kampas", "list_kaunas_apartments.html")
    listings, _, raw = kampas.SOURCE.parse_list(html, "https://www.kampas.lt/butai-kauno-rajone")
    assert raw == 3 and len(listings) == 3
    assert all(item.address and item.address.endswith(", Kauno r.") for item in listings)
    with pytest.raises(ValueError):  # a district slug of a region without one
        kampas.SOURCE.parse_list(html, "https://www.kampas.lt/butai-klaipedos-rajone")


def test_rinka_empty_district_search_is_no_results() -> None:
    from app.scraping.base import NoResults

    url = rinka.SOURCE.search_urls(("land",), "kaunas")[-1]
    assert url.endswith("cities%5B%5D=22&per_page=24")
    with pytest.raises(NoResults):
        rinka.SOURCE.parse_list(load("rinka", "list_land_neringa_empty.html"), url)


def test_rinka_district_pagination_keeps_the_district_filter() -> None:
    url = rinka.SOURCE.search_urls(("apartment",), "kaunas")[-1]
    _, next_url, _ = rinka.SOURCE.parse_list(load("rinka", "list_apartments_p1.html"), url)
    assert next_url is not None and "cities%5B%5D=22" in next_url and "page=2" in next_url


# ---- district addresses reach the geocoder as "..., Kauno r." (never as the city) ---------------


def test_rinka_district_cards_and_details_carry_the_district_town() -> None:
    import dataclasses

    city_url, district_url = (
        rinka.SOURCE.search_urls(("apartment",), "kaunas")[0],
        rinka.SOURCE.search_urls(("apartment",), "kaunas")[-1],
    )
    html = load("rinka", "list_kaunas_apartments.html")
    city_cards, _, _ = rinka.SOURCE.parse_list(html, city_url)
    district_cards, _, _ = rinka.SOURCE.parse_list(html, district_url)
    assert {c.address for c in city_cards} == {"Kaunas"}
    assert all(c.address and c.address.endswith("Kauno r.") for c in district_cards)

    detail = load("rinka", "detail_apartment.html")
    from_district = dataclasses.replace(district_cards[0], region="kaunas")
    address = rinka.SOURCE.parse_detail(detail, from_district).address
    assert address is not None and address.endswith(", Kauno r.")
    from_city = dataclasses.replace(city_cards[0], region="kaunas", address="Kaunas")
    address = rinka.SOURCE.parse_detail(detail, from_city).address
    assert address is None or address.endswith(", Kaunas")
    # The detail page's own "Miestas / Rajonas" field can name the district too.
    named = detail.replace("Palanga / ", "Kauno r. / ")
    address = rinka.SOURCE.parse_detail(named, from_city).address
    assert address is None or address.endswith(", Kauno r.")


def test_district_addresses_of_every_source_do_not_land_in_the_city_when_unresolved(
    tmp_path,
) -> None:
    """No geocode hit + a district address = no position (stored, not shown), never the city
    centre inside the city polygon."""
    import httpx

    from app.db.connection import connect, migrate
    from app.scraping.geocode import Geocoder

    cases = [
        ("aruodas", "list_butai.html", "https://www.aruodas.lt/butai/kauno-rajone/"),
        ("kampas", "list_kaunas_apartments.html", "https://www.kampas.lt/butai-kauno-rajone"),
        ("skelbiu", "list_butai.html", skelbiu.SOURCE.search_urls(("apartment",), "kaunas")[1]),
        (
            "rinka",
            "list_kaunas_apartments.html",
            rinka.SOURCE.search_urls(("apartment",), "kaunas")[1],
        ),
    ]
    conn = connect(tmp_path / "t.db")
    migrate(conn)
    miss = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[])))
    geocoder = Geocoder(conn, miss, clock=lambda: 0.0, sleep=lambda s: None)
    for name, fixture, url in cases:
        # The Palanga fixtures name Palanga/Šventoji, known settlements that would (rightly) win.
        html = load(name, fixture).replace("Palanga", "Garliava").replace("Šventoji", "Dvaras")
        listings, _, _ = ALL_SOURCES[name].parse_list(html, url)
        assert listings, name
        for item in listings:
            item.region = "kaunas"
            item.title = "Namas"  # the fixtures' titles name other places
            assert item.address and item.address.endswith("Kauno r."), (name, item.address)
            assert geocoder.resolve(item) is None, (name, item.address)
    conn.close()


# ---- live district pages, 2026-12-05 (trimmed + redacted fixtures) -----------------------------


@pytest.mark.parametrize(
    ("kind", "fixture", "ids"),
    [
        ("house", "list_houses_kauno_r.html", ["1085940", "1085336", "1085916", "1085912"]),
        ("land", "list_land_kauno_r.html", ["1085595", "1085594", "1085475", "1085365"]),
    ],
)
def test_kampas_district_house_and_land_pages(kind: str, fixture: str, ids: list[str]) -> None:
    url = f"https://www.kampas.lt/{'namai' if kind == 'house' else 'sklypai'}-kauno-rajone"
    assert url in urls("kampas", "kaunas")
    listings, next_url, raw = kampas.SOURCE.parse_list(load("kampas", fixture), url)
    assert raw == 4 and [item.source_id for item in listings] == ids
    assert next_url == f"{url}?page=2"
    assert all(item.type == kind and item.price_eur for item in listings)
    # "Kauno r. sav., Drąseikiai, Šaltinėlio tak." -> street, village, the district's label.
    assert all(item.address and item.address.endswith(", Kauno r.") for item in listings)
    assert not any("sav." in (item.address or "") or "Kaunas" in item.address for item in listings)
    assert listings[0].address in {
        "Šaltinėlio tak., Drąseikiai, Kauno r.",
        "Miško g., Viršužiglis, Kauno r.",
    }


def test_kampas_district_prefix_is_dropped_but_city_cards_are_unchanged() -> None:
    assert kampas._address("Kauno r. sav., Vilkija, Kauno g.", "Kauno r.") == (
        "Kauno g., Vilkija, Kauno r."
    )
    assert kampas._address("Centras, Kęstučio g.", "Kaunas") == "Kęstučio g., Centras, Kaunas"


def test_rinka_district_page_cards_get_the_district_town() -> None:
    url = rinka.SOURCE.search_urls(("apartment",), "kaunas")[1]
    assert "cities%5B%5D=22" in url
    listings, next_url, raw = rinka.SOURCE.parse_list(
        load("rinka", "list_apartments_kauno_r.html"), url
    )
    assert raw == len(listings) == 3 and next_url is None
    assert [item.source_id for item in listings] == ["5020562", "4986860", "4985804"]
    assert all(item.address == "Kauno r." for item in listings)  # cards carry only the town
    assert all(item.type == "apartment" for item in listings)
