"""Link check verdicts (app/scraping/linkcheck.py): pure functions, no browser, no database.
The rule is conservative: a wrong "gone" hides a real listing, a missed one only costs a week."""

import pytest

from app.scraping import linkcheck
from app.scraping.browser import FetchedPage

URL = "https://fake.lt/skelbimai/butas-palangoje-123.html"


class Plain:
    name, domain = "fake", "fake.lt"


class WithHook(Plain):
    def listing_gone(self, html: str, source_id: str) -> str | None:
        return "site says ended" if "SITE-ENDED" in html else None


class OwnUrlRule(Plain):
    def is_listing_url(self, final_url: str, listing_url: str, source_id: str) -> bool:
        return "/special/" in final_url


def page(html: str = "", url: str = URL, status: int = 200) -> FetchedPage:
    return FetchedPage(url=url, status=status, html=html)


def judge(source, p: FetchedPage, source_id: str = "123") -> str | None:
    return linkcheck.judge(source, URL, source_id, p)


def test_a_normal_page_is_alive() -> None:
    html = "<html><head><title>Butas Palangoje</title></head><body><h1>Butas</h1></body></html>"
    assert judge(Plain(), page(html)) is None


@pytest.mark.parametrize("status", [404, 410])
def test_http_404_and_410_are_gone(status: int) -> None:
    assert judge(Plain(), page(status=status)) == f"HTTP {status}"


def test_other_http_errors_give_no_verdict() -> None:
    assert linkcheck.gone_from_status(500) is None
    assert linkcheck.gone_from_status(404) == "HTTP 404"
    assert linkcheck.gone_from_status(200) is None


def test_redirect_to_a_list_page_is_gone() -> None:
    assert judge(Plain(), page(url="https://fake.lt/skelbimai/butai/palanga")) == (
        "redirected away from the listing"
    )


def test_redirect_to_home_page_is_gone() -> None:
    assert judge(Plain(), page(url="https://fake.lt/")) is not None


def test_same_listing_with_other_slug_or_query_is_alive() -> None:
    assert judge(Plain(), page(url="https://fake.lt/skelbimai/naujas-slug-123.html?x=1")) is None


def test_id_must_match_as_a_whole_number() -> None:
    # 1234 is a different listing than 123
    assert judge(Plain(), page(url="https://fake.lt/skelbimai/x-1234.html")) is not None


def test_same_path_counts_when_the_id_is_not_in_the_url() -> None:
    """pajuriobustai ids are WordPress post ids, absent from the URL: the stored path decides."""
    same = page(url=URL + "?utm=1")
    assert linkcheck.judge(Plain(), URL, "post-9", same) is None
    other = page(url="https://fake.lt/skelbimai/")
    assert linkcheck.judge(Plain(), URL, "post-9", other) is not None


def test_a_redirect_off_the_site_gives_no_verdict() -> None:
    assert judge(Plain(), page(url="https://elsewhere.example/error")) is None


def test_the_source_can_define_its_own_url_rule() -> None:
    assert judge(OwnUrlRule(), page(url="https://fake.lt/special/1")) is None
    assert judge(OwnUrlRule(), page(url=URL)) is not None


def test_source_hook_gives_the_reason() -> None:
    assert judge(WithHook(), page("<p>SITE-ENDED</p>")) == "site says ended"
    assert judge(WithHook(), page("<p>fine</p>")) is None


@pytest.mark.parametrize(
    "html, expected",
    [
        ("<title>Skelbimas nebegalioja</title>", "skelbimas nebegalioja"),
        ("<h1>Skelbimas neaktyvus</h1>", "neaktyvus"),
        ("<h1>Skelbimo galiojimas pasibaigęs</h1>", "pasibaigęs"),
        ("<h1>PARDUOTA</h1>", "parduota"),
        ("<title>Butas parduotas - skelbiu</title>", "parduotas"),
        ("<h1>Butas išnuomota</h1>", "išnuomota"),
    ],
)
def test_generic_markers_in_title_and_first_h1(html: str, expected: str) -> None:
    assert judge(Plain(), page(f"<html><head></head><body>{html}</body></html>")).endswith(expected)


@pytest.mark.parametrize(
    "html",
    [
        "<title>Parduodamas 3 kambarių butas</title><h1>Parduodamas butas</h1>",
        "<h1>Butas</h1><p class='description'>Pasibaigė statybos, namas parduotas vienas</p>",
        "<h1>Butas</h1><div class='desc'>Skelbimas nebegalioja kitam</div>",
        "<h1>Butas</h1><div class='alert'>Rezervuota</div>",
        "<h1>Butas rezervuota</h1>",
        "<h1>Butas</h1><h2>Panašūs: Parduota</h2>",  # related ads / second headings
        '<h1>Butas</h1><div class="alert">Šis skelbimas neaktyvus</div>',  # notices are not read
        '<h1>Butas</h1><span class="realty-status-sold">Parduota</span>',  # hidden labels
        "<h1>Butas</h1><h1>Parduota</h1>",  # only the FIRST h1
        "<h1>Sklypas</h1><div class='notice-board'>"
        + "labai ilgas tekstas " * 20
        + " parduota</div>",
    ],
)
def test_markers_in_the_description_or_reserved_never_count(html: str) -> None:
    assert judge(Plain(), page(f"<html><body>{html}</body></html>")) is None


def test_garbage_html_is_alive() -> None:
    assert judge(Plain(), page("")) is None
    assert judge(Plain(), page("<<<not html")) is None


# ---- real fixtures and URL shapes ----------------------------------------------------------

from pathlib import Path  # noqa: E402

from app.scraping.sources import ALL_SOURCES  # noqa: E402

FIXTURES = Path(__file__).parents[1] / "sources" / "fixtures"
ALL_FIXTURES = sorted(FIXTURES.glob("*/*.html"))


@pytest.mark.parametrize("path", ALL_FIXTURES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_no_saved_page_is_judged_gone(path: Path) -> None:
    """Every saved list and detail page is a live page: with an alive status and an unchanged URL
    no rule may call it gone (hidden status labels, related cards, headings ...)."""
    source = ALL_SOURCES[path.parent.name]
    url = f"https://www.{source.domain}/some/listing-99"
    live = FetchedPage(url=url, status=200, html=path.read_text(encoding="utf-8"))
    assert linkcheck.judge(source, url, "99", live) is None


# (source, real-shape URL, id, same listing with another slug)
SHAPES = [
    ("domoplius", "https://domoplius.lt/skelbimai/parduodamas-butas-8794234.html", "8794234",
     "https://domoplius.lt/skelbimai/naujas-pavadinimas-8794234.html"),
    ("capital", "https://www.capital.lt/lt/parduodamas-butas-sodu-g-10-palangoje-p358698", "358698",
     "https://www.capital.lt/lt/kitas-slug-p358698"),
    ("kampas", "https://www.kampas.lt/skelbimai/butas-palangoje-1081667", "1081667",
     "https://www.kampas.lt/skelbimai/kitas-1081667"),
    ("kurortont", "https://www.kurortont.lt/lt/nta/1725-butas-palanga-maluno-g", "1725",
     "https://www.kurortont.lt/lt/nta/1725-kitas"),
    ("ntpulsas", "https://www.ntpulsas.lt/objekto-informacija/8321-butas-palanga", "8321",
     "https://www.ntpulsas.lt/objekto-informacija/8321-kitas"),
    ("rinka", "https://www.rinka.lt/skelbimas/parduodamas-butas-id-5083765", "5083765",
     "https://www.rinka.lt/skelbimas/kitas-id-5083765"),
    ("skelbiu", "https://www.skelbiu.lt/skelbimai/butas-palangoje-88008344.html", "88008344",
     "https://www.skelbiu.lt/skelbimai/kitas-88008344.html"),
    ("aruodas", "https://www.aruodas.lt/butai-palangoje-veziu-g-1-3719100/", "1-3719100",
     "https://en.aruodas.lt/butai-palangoje-kitas-1-3719100/"),
]  # fmt: skip


@pytest.mark.parametrize("name, url, source_id, renamed", SHAPES, ids=[s[0] for s in SHAPES])
def test_url_rule_per_source_shape(name: str, url: str, source_id: str, renamed: str) -> None:
    source = ALL_SOURCES[name]
    other = url.replace(source_id.split("-")[-1], "5")  # another listing's id
    assert linkcheck.judge(source, url, source_id, page(url=url)) is None
    assert linkcheck.judge(source, url, source_id, page(url=renamed)) is None  # slug changed
    assert linkcheck.judge(source, url, source_id, page(url=other)) is not None


def test_pajuriobustai_slug_change_is_alive_through_the_body_postid() -> None:
    source = ALL_SOURCES["pajuriobustai"]
    url = "https://pajuriobustai.lt/properties/old-slug/"
    moved = "https://pajuriobustai.lt/properties/new-slug/"
    body = '<html><body class="single postid-20071 wp-theme"><h1>Namas</h1></body></html>'
    assert linkcheck.judge(source, url, "20071", page(body, url=moved)) is None
    other = '<html><body class="single postid-5"><h1>Namas</h1></body></html>'
    assert linkcheck.judge(source, url, "20071", page(other, url=moved)) is not None
    assert linkcheck.judge(source, url, "20071", page(other, url=url)) is None  # same path


def test_capital_hook_reads_the_listings_own_status_not_related_cards() -> None:
    capital = ALL_SOURCES["capital"]
    hook = capital.listing_gone
    sold = '<div id="item-5" class="realty-view realty-status-sold"><h1>Butas</h1></div>'
    assert hook(f"<body>{sold}</body>", "5") == "status: sold"
    assert hook(f"<body>{sold}</body>", "6") is None  # somebody else's object
    wrapped = '<div id="item-5"><div class="realty-status-rented"></div></div>'
    assert hook(wrapped, "5") == "status: rented"  # the id on an ancestor
    linked = '<div class="realty-status-sold"><a href="/lt/butas-p5">x</a></div>'
    assert hook(linked, "5") == "status: sold"  # a link carrying the id inside
    assert hook(linked, "55") is None
    anonymous = '<div class="realty-view realty-status-sold"></div>'
    assert hook(anonymous, "5") is None  # no id match: unverifiable, so alive
    main = '<div id="item-5" class="realty-status-"></div>'
    card = '<a href="/x-p9" id="item-9" class="realty-item realty-status-sold"></a>'
    assert hook(f"<body>{main}{card}</body>", "5") is None  # only the card is sold
    assert hook('<div id="item-5" class="realty-status-reserved"></div>', "5") is None
    assert hook("<p>nothing</p>", "5") is None


def test_the_postid_is_found_deep_in_a_big_page() -> None:
    source = ALL_SOURCES["pajuriobustai"]
    url = "https://pajuriobustai.lt/properties/old-slug/"
    moved = "https://pajuriobustai.lt/properties/new-slug/"
    head = "<html><head>" + "<script>" + "x" * 50_000 + "</script></head>"
    html = head + '<body class="single postid-20071"><h1>Namas</h1></body></html>'
    assert linkcheck.judge(source, url, "20071", page(html, url=moved)) is None


def test_alive_needs_positive_evidence() -> None:
    live = page("<h1>Butas</h1>")
    assert linkcheck.is_alive(Plain(), URL, "123", live)
    off_site = page(url="https://elsewhere.example/x")
    assert linkcheck.judge(Plain(), URL, "123", off_site) is None  # no verdict ...
    assert not linkcheck.is_alive(Plain(), URL, "123", off_site)  # ... and not alive either
    assert not linkcheck.is_alive(Plain(), URL, "123", page(url="https://fake.lt/list"))
    assert not linkcheck.is_alive(Plain(), URL, "123", page(status=500))
