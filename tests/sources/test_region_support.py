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
    ]
    assert urls("capital", "palanga")[0] == f"{root}/palangos-m-sav/palanga/butai"
    assert urls("capital", "vilnius")[0] == f"{root}/vilniaus-m-sav/vilnius/butai"
    assert urls("capital", "klaipeda")[0] == f"{root}/klaipedos-m-sav/klaipeda/butai"
    assert urls("capital", "neringa") == []  # slug unknown: not guessed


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
    ]


def test_aruodas_urls() -> None:
    assert urls("aruodas", "kaunas") == [
        "https://www.aruodas.lt/butai/kaune/",
        "https://www.aruodas.lt/namai/kaune/",
        "https://www.aruodas.lt/sklypai/kaune/",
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
