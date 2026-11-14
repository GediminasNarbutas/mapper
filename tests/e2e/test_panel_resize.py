"""The side panel's drag handle: pointer + keyboard resizing, limits, persistence, map re-layout.

Viewport is 1200px wide (see conftest), so the 70% limit is 840px. Run with `pytest -m e2e`.
"""

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e

MIN_WIDTH = 280
MAX_WIDTH = 840  # 70% of the 1200px test viewport


def panel_width(page: Page) -> float:
    box = page.locator("#side").bounding_box()
    assert box is not None
    return box["width"]


def drag_handle_by(page: Page, dx: float) -> None:
    box = page.locator("#side-resizer").bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx / 2, y, steps=5)
    page.mouse.move(x + dx, y, steps=5)
    page.mouse.up()


def test_handle_is_an_accessible_separator(page: Page, server: str) -> None:
    page.goto(server + "/")
    handle = page.locator("#side-resizer")
    expect(handle).to_have_attribute("role", "separator")
    expect(handle).to_have_attribute("aria-orientation", "vertical")
    expect(handle).to_have_attribute("aria-valuemin", str(MIN_WIDTH))
    expect(handle).to_have_attribute("aria-valuemax", str(MAX_WIDTH))
    expect(handle).to_have_attribute("aria-valuenow", "520")
    assert handle.bounding_box()["width"] >= 8  # type: ignore[index]
    assert page.problems == []  # type: ignore[attr-defined]


def test_dragging_resizes_within_limits_and_map_follows(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(page.locator(".leaflet-tile-loaded").first).to_be_attached()
    assert panel_width(page) == 520

    drag_handle_by(page, -100)  # left = wider panel
    assert panel_width(page) == 620
    expect(page.locator("#side-resizer")).to_have_attribute("aria-valuenow", "620")

    drag_handle_by(page, -2000)
    assert panel_width(page) == MAX_WIDTH
    drag_handle_by(page, 2000)
    assert panel_width(page) == MIN_WIDTH

    # Leaflet was told about the new size and still shows tiles.
    page.wait_for_function(
        "() => window.mapperMap.getSize().x === document.getElementById('map').clientWidth"
    )
    expect(page.locator(".leaflet-tile-loaded").first).to_be_attached()
    assert page.problems == []  # type: ignore[attr-defined]  # no CSP or script errors


def test_width_persists_after_reload(page: Page, server: str) -> None:
    page.goto(server + "/")
    drag_handle_by(page, -140)
    assert panel_width(page) == 660
    page.reload()
    expect(page.locator("#side-resizer")).to_have_attribute("aria-valuenow", "660")
    assert panel_width(page) == 660
    assert page.problems == []  # type: ignore[attr-defined]


def test_keyboard_resizing(page: Page, server: str) -> None:
    page.goto(server + "/")
    handle = page.locator("#side-resizer")
    handle.focus()
    page.keyboard.press("ArrowLeft")
    assert panel_width(page) == 536
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    assert panel_width(page) == 504
    page.keyboard.press("Home")
    assert panel_width(page) == MIN_WIDTH
    page.keyboard.press("ArrowRight")  # cannot go below the minimum
    assert panel_width(page) == MIN_WIDTH
    page.keyboard.press("End")
    assert panel_width(page) == MAX_WIDTH
    expect(handle).to_have_attribute("aria-valuenow", str(MAX_WIDTH))
    assert page.problems == []  # type: ignore[attr-defined]


def test_hide_panel_keeps_and_restores_width(page: Page, server: str) -> None:
    page.goto(server + "/")
    drag_handle_by(page, -60)
    assert panel_width(page) == 580
    page.click("#btn-panel")
    expect(page.locator("#side")).to_be_hidden()
    expect(page.locator("#side-resizer")).to_be_hidden()
    page.click("#btn-panel")
    expect(page.locator("#side-resizer")).to_be_visible()
    assert panel_width(page) == 580
    page.wait_for_function(
        "() => window.mapperMap.getSize().x === document.getElementById('map').clientWidth"
    )
    assert page.problems == []  # type: ignore[attr-defined]
