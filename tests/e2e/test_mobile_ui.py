"""The map page on a phone and tablet (run with `pytest -m e2e`).

A phone is emulated with touch input and a 390x844 screen. The data is the synthetic seed set
(tests/seed_data.py). The desktop tests are untouched; the last test here guards the desktop
layout at 1200x800 against the mobile rules.
"""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect, sync_playwright

from tests.e2e.conftest import PHONE, open_page, run_server, touch_drag
from tests.e2e.test_listings_ui import APT, prepare

pytestmark = pytest.mark.e2e


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    with run_server(tmp_path, prepare) as base:
        yield base


def open_phone(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(page.locator("#tab-count")).to_have_text("(6)")
    # Let the start-up requests finish: a late list refresh would close a popup opened meanwhile.
    page.wait_for_load_state("networkidle")


def open_tab(page: Page, view: str) -> None:
    page.locator(f'#tabbar button[data-view="{view}"]').tap()
    expect(page.locator(f'#tabbar button[data-view="{view}"]')).to_have_attribute(
        "aria-pressed", "true"
    )


def box(page: Page, selector: str) -> dict:
    found = page.locator(selector).first.bounding_box()
    assert found is not None, f"{selector} is not visible"
    return found


def zoom_to_first_pin(page: Page) -> None:
    page.evaluate(
        "([lat, lon]) => window.mapperMap.setView([lat, lon], 18, { animate: false })", APT
    )
    expect(page.locator(".leaflet-marker-icon.pin").first).to_be_visible()


def page_overflow(page: Page) -> dict:
    return page.evaluate(
        """() => ({
          x: document.documentElement.scrollWidth - window.innerWidth,
          y: document.documentElement.scrollHeight - window.innerHeight,
        })"""
    )


def too_small(page: Page, selector: str, minimum: float = 43.5) -> list[str]:
    """Visible controls under `selector` whose tap area is smaller than `minimum` px high.
    A checkbox is judged by its label (what a finger hits); the list's tick by its table cell."""
    return page.evaluate(
        """([selector, minimum]) => {
          const small = [];
          for (const node of document.querySelectorAll(selector)) {
            if (node.getClientRects().length === 0) continue;
            const isBox = node.matches('input[type=checkbox]');
            const target = isBox ? node.closest('label, td') || node : node;
            // offsetHeight ignores the brief shrink animation of a button that was just tapped
            if (target.offsetHeight < minimum) {
              small.push(target.id || target.className || target.tagName);
            }
          }
          return small;
        }""",
        [selector, minimum],
    )


CONTROLS = (
    "button, select, input[type=number], input[type=text], input[type=checkbox]:not([role=switch])"
)


def test_emulation_is_touch_and_compact(phone_page: Page, server: str) -> None:
    open_phone(phone_page, server)
    assert phone_page.evaluate("matchMedia('(hover: none)').matches")
    assert phone_page.evaluate("matchMedia('(pointer: coarse)').matches")
    assert phone_page.evaluate("window.mapperDevice.touch")
    assert phone_page.evaluate("window.mapperDevice.compact()")
    assert phone_page.problems == []  # type: ignore[attr-defined]


def test_default_view_is_the_full_screen_map(phone_page: Page, server: str) -> None:
    open_phone(phone_page, server)
    expect(phone_page.locator("#tabbar")).to_be_visible()
    expect(phone_page.locator("#side")).to_be_hidden()
    expect(phone_page.locator("#side-resizer")).to_be_hidden()
    expect(phone_page.locator("#btn-panel")).to_be_hidden()
    expect(phone_page.locator('#tabbar button[data-view="map"]')).to_have_attribute(
        "aria-pressed", "true"
    )
    # the map fills the width and most of the height; the tab bar sits at the very bottom
    m = box(phone_page, "#map")
    bar = box(phone_page, "#tabbar")
    assert m["width"] == 390 and m["height"] > 500
    assert bar["y"] + bar["height"] == pytest.approx(844, abs=1)
    assert m["y"] + m["height"] == pytest.approx(bar["y"], abs=1)
    # nothing scrolls sideways or up and down (the page is exactly one screen)
    assert page_overflow(phone_page) == {"x": 0, "y": 0}
    # the toolbar is folded away behind "Menu"
    expect(phone_page.locator("#btn-tools")).to_be_visible()
    expect(phone_page.locator("#btn-edit")).to_be_hidden()
    phone_page.locator("#btn-tools").tap()
    expect(phone_page.locator("#btn-edit")).to_be_visible()
    expect(phone_page.locator("#btn-tools")).to_have_attribute("aria-expanded", "true")
    assert page_overflow(phone_page) == {"x": 0, "y": 0}
    assert phone_page.problems == []  # type: ignore[attr-defined]


def test_listings_are_cards_and_a_tap_opens_the_popup_on_the_map(
    phone_page: Page, server: str
) -> None:
    open_phone(phone_page, server)
    open_tab(phone_page, "list")
    expect(phone_page.locator("#side")).to_be_visible()
    expect(phone_page.locator("#filters")).to_be_hidden()
    expect(phone_page.locator("#list-table thead")).to_be_hidden()
    rows = phone_page.locator("#list-body tr")
    expect(rows).to_have_count(6)
    first = rows.first
    # every part of a card is visible, including the cells a narrow desktop panel would drop
    for part in ("price", "perm2", "size", "date", "type", "source", "where", "alerts", "pick"):
        expect(first.locator(f".col-{part}")).to_be_visible()
    # a card is a tall block, not a table row squeezed into 390px
    assert first.bounding_box()["width"] > 340  # type: ignore[index]
    assert first.bounding_box()["height"] > 70  # type: ignore[index]
    assert page_overflow(phone_page)["x"] == 0

    rows.filter(has_text="€ 150 000").locator(".col-where").tap()
    # the tap switched to the map and opened the listing's popup there
    expect(phone_page.locator("#side")).to_be_hidden()
    popup = phone_page.locator(".leaflet-popup")
    expect(popup).to_be_visible()
    expect(popup).to_contain_text("€ 150 000")
    phone_page.wait_for_timeout(700)  # pan animation
    p = popup.bounding_box()
    m = box(phone_page, "#map")
    assert p is not None
    assert p["x"] >= m["x"] - 1 and p["x"] + p["width"] <= m["x"] + m["width"] + 1
    assert p["y"] >= m["y"] - 1 and p["y"] + p["height"] <= m["y"] + m["height"] + 1
    assert phone_page.problems == []  # type: ignore[attr-defined]


def test_sort_menu_replaces_the_table_headers(phone_page: Page, server: str) -> None:
    open_phone(phone_page, server)
    open_tab(phone_page, "list")

    def prices() -> list[int]:
        texts = phone_page.locator("#list-body .col-price").all_inner_texts()
        return [int(re.sub(r"\D", "", t)) for t in texts if re.search(r"\d", t)]

    phone_page.locator("#list-sort").select_option("price:1")
    low_to_high = prices()
    assert low_to_high == sorted(low_to_high) and len(low_to_high) >= 5
    phone_page.locator("#list-sort").select_option("price:-1")
    assert prices() == sorted(low_to_high, reverse=True)


def test_filters_view(phone_page: Page, server: str) -> None:
    open_phone(phone_page, server)
    open_tab(phone_page, "filters")
    expect(phone_page.locator("#filter-form")).to_be_visible()
    expect(phone_page.locator("#list-panel")).to_be_hidden()
    # 16px text: iOS zooms into smaller fields on focus
    sizes = phone_page.evaluate(
        """() => [...document.querySelectorAll(
                   '#filter-form input[type=number], #filter-form select')]
              .map((n) => getComputedStyle(n).fontSize)"""
    )
    assert sizes and set(sizes) == {"16px"}
    phone_page.locator("#filter-form label", has_text="House").tap()
    expect(phone_page.locator("#tab-count")).not_to_have_text("(6)")
    phone_page.locator("#btn-reset").tap()
    expect(phone_page.locator("#tab-count")).to_have_text("(6)")


@pytest.mark.parametrize("view", ["map", "list", "filters", "scrape"])
def test_tap_targets_are_at_least_44px_in_every_view(
    phone_page: Page, server: str, view: str
) -> None:
    open_phone(phone_page, server)
    if view == "map":
        phone_page.locator("#btn-tools").tap()  # show the toolbar buttons too
    else:
        open_tab(phone_page, view)
    if view == "scrape":
        phone_page.locator("#scrape-menu summary").tap()  # show its checkboxes
        expect(phone_page.locator("#scrape-sources input").first).to_be_visible()
    assert too_small(phone_page, CONTROLS) == []
    assert too_small(phone_page, "#tabbar button", 56) == []
    if view == "map":
        assert too_small(phone_page, ".leaflet-bar a", 44) == []
    if view == "scrape":
        assert too_small(phone_page, "#btn-scrape", 48) == []
        assert too_small(phone_page, "#scrape-menu label") == []


def test_marker_tap_gives_a_popup_and_no_tooltip(phone_page: Page, server: str) -> None:
    open_phone(phone_page, server)
    zoom_to_first_pin(phone_page)
    pin = phone_page.locator(".leaflet-marker-icon.pin").first
    # the tap box is 36px, the drawn pin is still 16px (22px box minus its 3px inset and border)
    b = pin.bounding_box()
    assert b is not None and b["width"] == 36 and b["height"] == 36
    drawn = phone_page.evaluate(
        "(n) => getComputedStyle(n, '::before').width", pin.element_handle()
    )
    assert drawn == "16px"
    pin.tap()
    expect(phone_page.locator(".leaflet-popup")).to_be_visible()
    assert phone_page.locator(".leaflet-tooltip").count() == 0
    # the popup content is capped, so a long popup scrolls inside itself
    cap = phone_page.evaluate(
        "getComputedStyle(document.querySelector('.leaflet-popup-content')).maxHeight"
    )
    assert float(cap.removesuffix("px")) == pytest.approx(0.55 * 844, abs=1)
    assert too_small(phone_page, ".leaflet-popup button", 43.5) == []
    close = box(phone_page, ".leaflet-popup-close-button")
    assert close["width"] >= 40 and close["height"] >= 40
    assert phone_page.problems == []  # type: ignore[attr-defined]


def vertex_count(page: Page) -> int:
    return page.locator(".marker-icon:not(.marker-icon-middle)").count()


def tap_a_vertex(page: Page) -> None:
    """Tap a polygon corner that is really on top at its centre (not under a pin or a control)."""
    spot = page.evaluate(
        """() => {
          const map = document.getElementById('map').getBoundingClientRect();
          const middle = [map.x + map.width / 2, map.y + map.height / 2];
          const found = [...document.querySelectorAll('.marker-icon:not(.marker-icon-middle)')]
            .map((node) => {
              const r = node.getBoundingClientRect();
              return { node, x: r.x + r.width / 2, y: r.y + r.height / 2 };
            })
            .filter((v) => v.x > map.x && v.x < map.x + map.width)
            .filter((v) => v.y > map.y && v.y < map.y + map.height)
            .filter((v) => document.elementFromPoint(v.x, v.y) === v.node)
            .sort((a, b) =>
              Math.hypot(a.x - middle[0], a.y - middle[1]) -
              Math.hypot(b.x - middle[0], b.y - middle[1]));
          return found.length ? [found[0].x, found[0].y] : null;
        }"""
    )
    assert spot is not None, "no polygon corner on screen"
    page.touchscreen.tap(spot[0], spot[1])


def remove_a_vertex(page: Page) -> None:
    """Tap a corner with Remove points on and wait until one corner less is drawn. Geoman
    redraws its handles after a removal, so a tap right after one is retried once."""
    before = vertex_count(page)
    for attempt in range(3):
        tap_a_vertex(page)
        try:
            expect(page.locator(".marker-icon:not(.marker-icon-middle)")).to_have_count(
                before - 1, timeout=1500
            )
            return
        except AssertionError:
            if attempt == 2:
                raise


def test_area_edit_by_touch_with_remove_points(phone_page: Page, server: str) -> None:
    open_phone(phone_page, server)
    phone_page.locator("#btn-tools").tap()
    phone_page.locator("#btn-edit").tap()
    # editing: the whole screen is the map, with only the editing buttons above it
    expect(phone_page.locator("#tabbar")).to_be_hidden()
    expect(phone_page.locator("#btn-save")).to_be_visible()
    expect(phone_page.locator("#btn-cancel")).to_be_visible()
    expect(phone_page.locator("#btn-remove-points")).to_be_visible()
    expect(phone_page.locator("#region-picker")).to_be_hidden()
    expect(phone_page.locator(".marker-icon").first).to_be_visible()
    # the map follows the toolbar's size (ResizeObserver), so its box never overflows the screen
    m = box(phone_page, "#map")
    assert m["y"] + m["height"] == pytest.approx(844, abs=1)
    start = vertex_count(phone_page)
    assert start > 3

    # an invisible ring makes the 14px handle a 42px tap target
    ring = phone_page.evaluate(
        """() => {
          const node = document.querySelector('.marker-icon:not(.marker-icon-middle)');
          const style = getComputedStyle(node, '::after');
          return [style.content, style.top, style.width];
        }"""
    )
    assert ring[0] == '""'

    # dragging a vertex moves it and does not delete it (Remove points is off)
    handle = phone_page.locator(".marker-icon:not(.marker-icon-middle)").first.element_handle()
    vertex = handle.bounding_box()
    centre = (vertex["x"] + vertex["width"] / 2, vertex["y"] + vertex["height"] / 2)
    touch_drag(phone_page, centre, (centre[0] + 30, centre[1]))
    assert vertex_count(phone_page) == start
    moved = handle.bounding_box()
    assert moved["x"] - vertex["x"] == pytest.approx(30, abs=6)  # the corner followed the finger

    # Remove points on: a tap deletes the point under the finger
    phone_page.locator("#btn-remove-points").tap()
    expect(phone_page.locator("#btn-remove-points")).to_have_attribute("aria-pressed", "true")
    remove_a_vertex(phone_page)
    assert vertex_count(phone_page) == start - 1

    # never below 3 points: the message says why nothing happened
    while vertex_count(phone_page) > 3:
        remove_a_vertex(phone_page)
    tap_a_vertex(phone_page)
    expect(phone_page.locator("#status")).to_contain_text("at least 3 points")
    assert vertex_count(phone_page) == 3

    phone_page.locator("#btn-cancel").tap()
    expect(phone_page.locator("#tabbar")).to_be_visible()
    expect(phone_page.locator("#btn-remove-points")).to_be_hidden()
    assert phone_page.problems == []  # type: ignore[attr-defined]


def test_fix_location_by_dragging_the_pin(phone_page: Page, server: str) -> None:
    open_phone(phone_page, server)
    zoom_to_first_pin(phone_page)
    phone_page.locator(".leaflet-marker-icon.pin").first.tap()
    phone_page.locator(".leaflet-popup .locate-btn").tap()
    bar = phone_page.locator("#locate-bar")
    expect(bar).to_be_visible()
    # the address field has the whole width, the buttons are below it
    address = box(phone_page, "#locate-address")
    assert address["width"] > 300
    assert box(phone_page, "#locate-find")["y"] > address["y"]
    phone_page.wait_for_timeout(500)  # the map resized under the bar: let it settle
    before = phone_page.evaluate("window.mapperLocate.position()")
    pin = box(phone_page, ".locate-pin")
    centre = (pin["x"] + pin["width"] / 2, pin["y"] + pin["height"] / 2)
    touch_drag(phone_page, centre, (centre[0] + 50, centre[1] - 50))
    after = phone_page.evaluate("window.mapperLocate.position()")
    assert after != before
    phone_page.locator("#locate-save").tap()
    expect(bar).to_be_hidden()
    rows = phone_page.request.get(server + "/api/listings?group_by=false").json()
    moved = next(r for r in rows if r["price"] == 150000)
    assert (moved["lat"], moved["lon"]) != (APT[0], APT[1])
    assert phone_page.problems == []  # type: ignore[attr-defined]


def test_scrape_tab_with_a_blocked_site(tmp_path: Path) -> None:
    env = {
        "MAPPER_TESTING": "1",  # the fake-block hook is ignored without this second flag
        "MAPPER_TEST_FAKE_BLOCK": "1",
        "IN_CONTAINER": "0",
        "CAPTCHA_TIMEOUT_MIN": "5",
    }
    with run_server(tmp_path, extra_env=env) as base, sync_playwright() as p:
        browser, page = open_page(p, **PHONE)
        seen: list[str] = []

        def on_dialog(dialog) -> None:  # noqa: ANN001 - playwright Dialog
            seen.append(dialog.message)
            dialog.dismiss()  # "no": the scrape is not really stopped

        page.on("dialog", on_dialog)
        page.goto(base + "/")
        open_tab(page, "scrape")
        page.locator("#btn-scrape").tap()
        # the banner is above the views, so it shows on whichever tab you are on
        banner = page.locator("#captcha-banner")
        expect(banner).to_be_visible(timeout=15_000)
        link = banner.get_by_role("link", name="Solve CAPTCHA")
        assert link.bounding_box()["height"] >= 44  # type: ignore[index]
        # the Scrape tab shows a dot while the run goes on
        expect(page.locator("#tab-running")).to_be_visible()
        # Stop is reachable: on screen, big enough, and a tap reaches its confirmation
        stop = page.locator("#btn-stop-scrape")
        expect(stop).to_be_visible()
        b = stop.bounding_box()
        assert b is not None and b["height"] >= 48 and b["y"] + b["height"] <= 844
        stop.tap()
        assert seen and "Stop the running scrape" in seen[0]
        assert page_overflow(page)["x"] == 0
        assert page.problems == []  # type: ignore[attr-defined]
        browser.close()


def test_landscape_phone(phone_page: Page, server: str) -> None:
    open_phone(phone_page, server)
    phone_page.set_viewport_size({"width": 844, "height": 390})
    assert phone_page.evaluate("window.mapperDevice.compact()")
    expect(phone_page.locator("#tabbar")).to_be_visible()
    expect(phone_page.locator("#side")).to_be_hidden()
    assert box(phone_page, "#map")["height"] > 150
    assert page_overflow(phone_page) == {"x": 0, "y": 0}
    open_tab(phone_page, "list")
    expect(phone_page.locator("#list-body tr").first).to_be_visible()
    assert page_overflow(phone_page) == {"x": 0, "y": 0}


def test_tablet_portrait_uses_the_phone_layout(phone_page: Page, server: str) -> None:
    phone_page.set_viewport_size({"width": 820, "height": 1180})
    open_phone(phone_page, server)
    assert phone_page.evaluate("window.mapperDevice.compact()")
    expect(phone_page.locator("#tabbar")).to_be_visible()
    expect(phone_page.locator("#side")).to_be_hidden()


def test_tablet_landscape_keeps_the_desktop_layout_with_a_wider_handle(
    phone_page: Page, server: str
) -> None:
    phone_page.set_viewport_size({"width": 1180, "height": 820})
    phone_page.goto(server + "/")
    expect(phone_page.locator("#list-body tr").first).to_be_visible()
    assert not phone_page.evaluate("window.mapperDevice.compact()")
    expect(phone_page.locator("#tabbar")).to_be_hidden()
    expect(phone_page.locator("#side")).to_be_visible()
    assert box(phone_page, "#side-resizer")["width"] == 24  # a finger needs more than 10px


def test_desktop_layout_is_unchanged(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(page.locator("#list-body tr")).to_have_count(6)
    assert not page.evaluate("window.mapperDevice.compact()")
    assert not page.evaluate("window.mapperDevice.touch")
    for hidden in (
        "#tabbar",
        "#btn-tools",
        "#list-sort",
        "#dup-hint",
        "#btn-remove-points",
        ".col-where",
    ):
        expect(page.locator(hidden).first).to_be_hidden()
    expect(page.locator("#side")).to_be_visible()
    assert box(page, "#side")["width"] == 520
    assert box(page, "#side-resizer")["width"] == 10
    expect(page.locator("#list-table thead")).to_be_visible()
    # the toolbar's buttons are direct, visible parts of the bar (the wrapper is display: contents)
    assert page.evaluate("getComputedStyle(document.getElementById('toolbar-tools')).display") == (
        "contents"
    )
    expect(page.locator("#btn-edit")).to_be_visible()
    expect(page.locator("#btn-panel")).to_be_visible()
    # hover cards still exist on desktop
    page.evaluate(
        "([lat, lon]) => window.mapperMap.setView([lat, lon], 18, { animate: false })", APT
    )
    page.locator(".leaflet-marker-icon.pin").first.hover()
    expect(page.locator(".leaflet-tooltip")).to_be_visible()
    assert box(page, ".leaflet-marker-icon.pin")["width"] == 22
    assert page.problems == []  # type: ignore[attr-defined]


def test_panel_hidden_on_desktop_comes_back_in_the_phone_layout(
    phone_page: Page, server: str
) -> None:
    phone_page.set_viewport_size({"width": 1180, "height": 820})
    phone_page.goto(server + "/")
    expect(phone_page.locator("#list-body tr").first).to_be_visible()
    phone_page.locator("#btn-panel").tap()
    expect(phone_page.locator("#side")).to_be_hidden()
    # rotate into the phone layout: every tab must still show its content
    phone_page.set_viewport_size({"width": 820, "height": 1180})
    open_tab(phone_page, "list")
    expect(phone_page.locator("#list-body tr").first).to_be_visible()
    open_tab(phone_page, "filters")
    expect(phone_page.locator("#filter-form")).to_be_visible()
    open_tab(phone_page, "scrape")
    expect(phone_page.locator("#btn-scrape")).to_be_visible()


def test_remove_points_is_ignored_while_drawing_a_new_shape(phone_page: Page, server: str) -> None:
    open_phone(phone_page, server)
    phone_page.locator("#btn-tools").tap()
    phone_page.locator("#btn-edit").tap()
    phone_page.locator("#btn-draw").tap()
    phone_page.locator("#btn-remove-points").tap()
    expect(phone_page.locator("#btn-remove-points")).to_have_attribute("aria-pressed", "false")
