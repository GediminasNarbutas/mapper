"""Browser tests for the listing markers, hover cards, filters, list and status panel.

The database is seeded with synthetic listings (tests/seed_data.py) BEFORE the server starts, so
what the browser shows is exactly what the API serves. Includes hostile data: an XSS payload
in title/address and a javascript: URL. Run with `pytest -m e2e`.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from app.db import repo
from app.db.connection import connect, migrate
from tests.e2e.conftest import run_server
from tests.seed_data import XSS_ADDRESS, XSS_TITLE, seed_listings, write_thumbnail

pytestmark = pytest.mark.e2e

BLOCKED_ERROR = "CAPTCHA <b>detected</b>"

# Where the seeded listings are (lat, lon); matches tests/seed_data.py.
APT = (55.92, 21.06)
LAND = (55.96, 21.08)
XSS = (55.93, 21.05)
OFFSITE = (55.91, 21.09)
FRESH = (55.95, 21.06)


def prepare(data_dir: Path) -> None:
    conn = connect(data_dir / "mapper.db")
    try:
        migrate(conn)
        seed_listings(conn)
        write_thumbnail(data_dir)
        run_id = repo.create_run(conn, "manual")
        ok = repo.create_run_source(conn, run_id, "domoplius", "palanga")
        repo.finish_run_source(
            conn, ok, status="ok", found=6, new_count=1, updated=5, price_changed=1, removed=0,
            error=None,
        )  # fmt: skip
        blocked = repo.create_run_source(conn, run_id, "kurortont", "palanga")
        repo.finish_run_source(
            conn, blocked, status="blocked", found=0, new_count=0, updated=0, price_changed=0,
            removed=0, error=BLOCKED_ERROR,
        )  # fmt: skip
        repo.finish_run(conn, run_id, "ok")
    finally:
        conn.close()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    # Overrides the empty-database fixture from conftest.py for this module.
    with run_server(tmp_path, prepare) as base:
        yield base


@pytest.fixture
def dialogs(page: Page) -> list[str]:
    """Any alert()/confirm() means injected script ran. Record it and dismiss."""
    seen: list[str] = []

    def on_dialog(dialog) -> None:  # noqa: ANN001
        seen.append(dialog.message)
        dialog.dismiss()

    page.on("dialog", on_dialog)
    return seen


def open_map(page: Page, server: str, query: str = "") -> None:
    # A fixed "last visit" in the past: only the listing seeded "now" counts as new.
    page.add_init_script(
        "if (!localStorage.getItem('mapper.lastVisit'))"
        " localStorage.setItem('mapper.lastVisit', '2024-01-01T00:00:00.000Z');"
    )
    page.goto(server + "/" + query)
    expect(page.locator("#list-body tr")).not_to_have_count(0)
    # The map starts on Kaunas and jumps to the region's area once that is drawn; the marker
    # layer is still re-clustering for a moment afterwards, and a row click made in that moment
    # opens no popup. Wait until the view has stood still for 400 ms.
    expect(page.locator(".leaflet-overlay-pane path").first).to_be_attached()
    page.wait_for_function(
        """() => {
            const map = window.mapperMap;
            const key = map.getCenter().toString() + map.getZoom();
            const last = window.__settled;
            if (!last || last.key !== key) window.__settled = { key, since: Date.now() };
            return Date.now() - window.__settled.since > 400;
        }""",
        polling=100,
    )


def show(page: Page, where: tuple[float, float]) -> None:
    """Zoom far in on one spot so its marker is a plain pin and not part of a cluster."""
    page.evaluate(
        "([lat, lon]) => window.mapperMap.setView([lat, lon], 18, { animate: false })", where
    )


# Listings drawn on the map right now: lone pins plus the counts printed on clusters.
MARKER_TOTAL_JS = """() => {
  let total = document.querySelectorAll('.leaflet-marker-icon.pin').length;
  for (const c of document.querySelectorAll('.marker-cluster span')) {
    total += Number(c.textContent);
  }
  return total;
}"""


def marker_total(page: Page) -> int:
    return page.evaluate(MARKER_TOTAL_JS)


def check_clean(page: Page, dialogs: list[str]) -> None:
    assert dialogs == [], "injected script ran"
    assert page.problems == []  # type: ignore[attr-defined]  # no CSP or script errors


def test_markers_cluster_and_list_agree(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server)
    # 6 listings are inside the area, not removed, and have coordinates.
    expect(page.locator("#list-body tr")).to_have_count(6)
    expect(page.locator("#list-count")).to_have_text("(6)")
    expect(page.locator(".marker-cluster")).not_to_have_count(0)  # close pins are clustered
    assert marker_total(page) == 6
    show(page, APT)
    pin = page.locator(".leaflet-marker-icon.pin-apartment.pin-drop")
    expect(pin).to_have_count(1)
    check_clean(page, dialogs)


def test_list_table_never_overflows_its_panel(page: Page, server: str) -> None:
    """Column widths depend on the font (Linux fallbacks are wider), so a fixed-width guess hid
    the bell column under the panel scrollbar. The table must fit, dropping columns if needed."""
    open_map(page, server)
    overflow = page.evaluate(
        "document.getElementById('list-table').scrollWidth"
        " - document.getElementById('list-wrap').clientWidth"
    )
    assert overflow <= 0


def test_hover_shows_card(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server)
    show(page, APT)
    page.locator(".leaflet-marker-icon.pin-apartment").hover()
    tip = page.locator(".leaflet-tooltip")
    expect(tip).to_contain_text("€ 150 000")
    expect(tip).to_contain_text("€ 160 000")  # previous price, struck through
    expect(tip).to_contain_text("Apartment")
    expect(tip).to_contain_text("55 m²")
    expect(tip).to_contain_text("3 rooms")
    expect(tip).to_contain_text("domoplius")
    expect(tip.locator("img")).to_have_attribute("src", "/thumbs/domoplius/apt.png")
    check_clean(page, dialogs)


def test_hostile_text_is_rendered_as_text(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server)
    show(page, XSS)
    page.locator(".leaflet-marker-icon.pin-apartment").hover()
    tip = page.locator(".leaflet-tooltip")
    expect(tip).to_contain_text(XSS_TITLE)  # literally, as characters
    expect(tip).to_contain_text(XSS_ADDRESS)
    page.locator(".leaflet-marker-icon.pin-apartment").click()
    popup = page.locator(".leaflet-popup")
    expect(popup).to_contain_text(XSS_TITLE)
    # javascript: URL: no link at all
    expect(popup.locator("a.card-link")).to_have_count(0)
    # The payload must not have become elements anywhere on the page.
    assert page.locator("img[src='x']").count() == 0
    assert page.locator("#map script").count() == 0
    # ...also not in the list (it is shown there as a tooltip attribute).
    expect(page.locator("#list-body tr[title*='onerror']")).to_have_count(1)
    page.wait_for_timeout(300)  # an onerror handler would have fired by now
    check_clean(page, dialogs)


def test_popup_link_and_history(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server)
    show(page, APT)
    page.locator(".leaflet-marker-icon.pin-apartment").click()
    link = page.locator(".leaflet-popup a.card-link")
    expect(link).to_have_count(1)
    expect(link).to_have_text("Open listing on domoplius")
    expect(link).to_have_attribute("href", "https://domoplius.lt/skelbimai/apt.html")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    expect(page.locator(".leaflet-popup .card-history-list li")).to_have_count(2)
    expect(page.locator(".leaflet-popup .card-history-list")).to_contain_text("€ 160 000")
    check_clean(page, dialogs)


def test_off_domain_url_gets_no_link(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server)
    show(page, OFFSITE)
    page.locator(".leaflet-marker-icon.pin-house").click()
    expect(page.locator(".leaflet-popup")).to_contain_text("€ 210 000")
    expect(page.locator(".leaflet-popup a.card-link")).to_have_count(0)
    check_clean(page, dialogs)


def test_type_filter_updates_map_list_and_url(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server)
    page.check("input[name=type][value=house]")
    expect(page.locator("#list-body tr")).to_have_count(2)  # house + off-domain house
    assert "type=house" in page.url
    page.wait_for_function(f"({MARKER_TOTAL_JS})() === 2")
    # A reload keeps the filter because it lives in the URL.
    page.reload()
    expect(page.locator("#list-body tr")).to_have_count(2)
    expect(page.locator("input[name=type][value=house]")).to_be_checked()
    page.click("#btn-reset")
    expect(page.locator("#list-body tr")).to_have_count(6)
    assert "type=" not in page.url
    check_clean(page, dialogs)


def test_price_filter_and_bad_range_message(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server, "?price_max=100000")
    expect(page.locator("input[name=price_max]")).to_have_value("100000")
    expect(page.locator("#list-body tr")).to_have_count(2)  # land 80k, xss 99k
    page.fill("input[name=price_min]", "200000")  # min above max: server says 422
    expect(page.locator("#filter-message")).to_contain_text("price_min is greater")
    page.fill("input[name=price_min]", "")
    expect(page.locator("#filter-message")).to_have_text("")
    expect(page.locator("#list-body tr")).to_have_count(2)
    # The 422 above is an expected failed request, so Chromium logs it as a console error.
    page.problems.clear()  # type: ignore[attr-defined]
    check_clean(page, dialogs)


def test_status_filters(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server)
    page.select_option("select[name=status]", "price_dropped")
    expect(page.locator("#list-body tr")).to_have_count(1)
    page.select_option("select[name=status]", "removed")
    expect(page.locator("#list-body tr")).to_have_count(1)
    expect(page.locator("#list-body tr.row-removed")).to_have_count(1)
    page.select_option("select[name=status]", "new")
    expect(page.locator("#list-body tr")).to_have_count(1)
    expect(page.locator("#list-body tr.row-new")).to_have_count(1)
    assert "status=new" in page.url
    check_clean(page, dialogs)


def test_new_since_last_visit_and_mark_all_seen(
    page: Page, server: str, dialogs: list[str]
) -> None:
    open_map(page, server)
    expect(page.locator("#list-body tr.row-new")).to_have_count(1)
    show(page, FRESH)
    expect(page.locator(".leaflet-marker-icon.pin-new")).to_have_count(1)
    page.click("#btn-seen")
    expect(page.locator("#list-body tr.row-new")).to_have_count(0)
    expect(page.locator(".leaflet-marker-icon.pin-new")).to_have_count(0)
    stored = page.evaluate("localStorage.getItem('mapper.lastVisit')")
    assert stored and not stored.startswith("2024")
    check_clean(page, dialogs)


def test_row_click_opens_popup_and_marker_click_selects_row(
    page: Page, server: str, dialogs: list[str]
) -> None:
    open_map(page, server)
    page.locator("#list-body tr", has_text="€ 150 000").click()
    expect(page.locator(".leaflet-popup")).to_contain_text("€ 150 000")
    # Selecting a row zooms in; now click another listing's pin on the map.
    show(page, LAND)
    page.locator(".leaflet-marker-icon.pin-land").click()
    expect(page.locator("#list-body tr.selected")).to_contain_text("€ 80 000")
    check_clean(page, dialogs)


def test_sorting_by_price(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server)
    page.click("#list-table th[data-sort=price]")
    expect(page.locator("#list-body tr").first).to_contain_text("€ 80 000")
    page.click("#list-table th[data-sort=price]")
    expect(page.locator("#list-body tr").first).to_contain_text("€ 320 000")
    check_clean(page, dialogs)


def test_status_panel_shows_last_run(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server)
    expect(page.locator("#run-summary")).to_contain_text("Last run")
    sources = page.locator("#run-sources")
    expect(sources).to_contain_text("domoplius")
    expect(sources).to_contain_text("found 6 · new 1 · price changes 1 · removed 0")
    # Error text is shown as text, not parsed as markup.
    expect(sources).to_contain_text(BLOCKED_ERROR)
    assert page.locator("#run-sources b").count() == 0
    # kurortont is blocked in the seeded run, but no solve is pending: no dead link.
    expect(sources.locator("a.run-captcha")).to_have_count(0)
    check_clean(page, dialogs)


def mock_captcha(page: Page, pending: list[dict]) -> None:
    page.route(
        "**/api/captcha",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(pending)
        ),
    )


def mock_latest_run(page: Page, *, running: bool, error: str) -> None:
    """The seeded run, but running or not and with the given error on the blocked row."""

    def patch(route) -> None:  # noqa: ANN001 - playwright Route
        run = route.fetch().json()
        run["running"] = running
        run["progress"] = (  # a running scrape reports its progress (see runner.Progress)
            {"run_id": run["id"], "total": 2, "done": 2, "current": None,
             "waiting_captcha": [], "stopping": False}
            if running
            else None
        )  # fmt: skip
        for row in run["sources"]:
            if row["blocked"]:
                row["error"] = error
        route.fulfill(status=200, content_type="application/json", body=json.dumps(run))

    page.route("**/api/runs/latest*", patch)


def test_solve_link_shown_only_when_the_solve_is_pending(
    page: Page, server: str, dialogs: list[str]
) -> None:
    mock_captcha(page, [{"site": "kurortont", "host": "kurortont.lt", "seconds_left": 600}])
    open_map(page, server)
    link = page.locator("#run-sources a.run-captcha")
    expect(link).to_have_attribute("href", "/captcha/kurortont")
    expect(link).to_have_text("Solve CAPTCHA")
    check_clean(page, dialogs)


def test_blocked_row_without_pending_solve_explains_itself(
    page: Page, server: str, dialogs: list[str]
) -> None:
    mock_captcha(page, [])
    mock_latest_run(page, running=False, error="HTTP 403")
    open_map(page, server)
    sources = page.locator("#run-sources")
    expect(sources).to_contain_text("CAPTCHA not solved in this run")
    expect(sources.locator("a.run-captcha")).to_have_count(0)
    check_clean(page, dialogs)


def test_blocked_row_of_a_running_scrape_waits_for_the_window(
    page: Page, server: str, dialogs: list[str]
) -> None:
    mock_captcha(page, [])
    mock_latest_run(page, running=True, error="HTTP 403")
    open_map(page, server)
    sources = page.locator("#run-sources")
    expect(sources).to_contain_text("waiting for the CAPTCHA window")
    expect(sources.locator("a.run-captcha")).to_have_count(0)


def test_version_is_in_the_top_bar(page: Page, server: str) -> None:
    open_map(page, server)
    label = page.locator("#toolbar #build-version")
    expect(label).to_have_text(re.compile(r"^v\S+ · \S{1,7}$"))
    expect(label).to_have_attribute("title", re.compile("^commit .*built "))
    # Right side, before "Mark all seen" in reading order (the toolbar may wrap to a second row).
    mine, seen = label.bounding_box(), page.locator("#btn-seen").bounding_box()
    # Compare vertical CENTRES: a short label and a tall button on one row differ by a few px.
    mine_mid = mine["y"] + mine["height"] / 2
    seen_mid = seen["y"] + seen["height"] / 2
    same_row = abs(mine_mid - seen_mid) < 12
    assert mine["x"] < seen["x"] if same_row else mine_mid < seen_mid
    assert page.locator("#run-panel #build-version").count() == 0


@pytest.mark.parametrize("size", [(1690, 1280), (1280, 800)])
def test_version_label_is_visible_at_desktop_widths(page: Page, server: str, size) -> None:
    page.set_viewport_size({"width": size[0], "height": size[1]})
    open_map(page, server)
    label = page.locator("#toolbar #build-version")
    expect(label).to_be_visible()
    box = label.bounding_box()
    # Fully inside the window: not pushed off the right edge or clipped by the toolbar.
    assert box["width"] > 20 and box["x"] >= 0 and box["x"] + box["width"] <= size[0]
    assert 0 <= box["y"] and box["y"] + box["height"] <= size[1]


def test_scrape_now_handles_409(page: Page, server: str, dialogs: list[str]) -> None:
    # The real scraper must never run in a test, so the POST is answered by the test itself.
    page.route(
        "**/api/runs?*",  # "Scrape now" always sends the ticked regions as a query
        lambda route: (
            route.fulfill(status=409, content_type="application/json", body='{"detail":"busy"}')
            if route.request.method == "POST"
            else route.continue_()
        ),
    )
    open_map(page, server)
    page.click("#btn-scrape")
    expect(page.locator("#run-message")).to_have_text("A run is already in progress.")
    expect(page.locator("#btn-scrape")).to_be_enabled()  # polling ended: latest run is not running
    page.problems.clear()  # type: ignore[attr-defined]  # Chromium logs the 409 as an error
    check_clean(page, dialogs)


def test_panel_can_be_hidden(page: Page, server: str, dialogs: list[str]) -> None:
    open_map(page, server)
    expect(page.locator("#side")).to_be_visible()
    page.click("#btn-panel")
    expect(page.locator("#side")).to_be_hidden()
    expect(page.locator("#btn-panel")).to_have_text("Show panel")
    check_clean(page, dialogs)


def test_popup_shows_the_link_check_reason(page: Page, server: str, dialogs: list[str]) -> None:
    def add_reason(route) -> None:  # noqa: ANN001 - playwright Route
        response = route.fetch()
        items = response.json()
        for item in items:
            item["gone_reason"] = "HTTP 404 <b>x</b>"
        route.fulfill(response=response, json=items)

    page.route("**/api/listings?*", add_reason)
    open_map(page, server)
    page.locator("#list-body tr").first.click()
    gone = page.locator(".leaflet-popup .card-gone")
    expect(gone).to_have_text("Link check: HTTP 404 <b>x</b>")  # literal text, not markup
    assert dialogs == []
