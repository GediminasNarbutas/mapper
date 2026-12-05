"""Browser test of the map page against a real uvicorn process (run with `pytest -m e2e`).

Why a real server and a real browser: the CSP, the same-origin check on PUT and Leaflet-Geoman's
vertex dragging only exist in the browser, and unit tests cannot see them.
"""

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def area_coordinates(page: Page, base: str) -> list:
    response = page.request.get(base + "/api/area")
    assert response.ok
    return response.json()["geojson"]["coordinates"][0]


def test_polygon_is_shown_edited_saved_and_persisted(page: Page, server: str) -> None:
    page.goto(server + "/")
    polygon = page.locator("path.leaflet-interactive")
    expect(polygon).to_have_count(1)
    original = area_coordinates(page, server)

    page.click("#btn-edit")
    vertices = page.locator(".leaflet-marker-icon.marker-icon:not(.marker-icon-middle)")
    expect(vertices.first).to_be_visible()
    box = vertices.first.bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 20, y + 20, steps=8)
    page.mouse.move(x + 40, y + 40, steps=8)
    page.mouse.up()

    page.click("#btn-save")
    expect(page.locator("#status")).to_contain_text("Saved as version")

    page.reload()
    expect(polygon).to_have_count(1)
    changed = area_coordinates(page, server)
    assert changed != original
    assert len(changed) == len(original)
    assert len(page.locator("#history option").all()) == 2
    assert page.problems == []  # type: ignore[attr-defined]  # no CSP or script errors


def test_cancel_discards_changes(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(page.locator("path.leaflet-interactive")).to_have_count(1)
    original = area_coordinates(page, server)
    page.click("#btn-edit")
    vertices = page.locator(".leaflet-marker-icon.marker-icon:not(.marker-icon-middle)")
    box = vertices.first.bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 30, y + 30, steps=10)
    page.mouse.up()
    page.click("#btn-cancel")
    expect(page.locator("#status")).to_contain_text("discarded")
    assert area_coordinates(page, server) == original
    assert page.problems == []  # type: ignore[attr-defined]


def test_osm_tiles_use_single_host_and_send_only_the_origin_as_referer(
    page: Page, server: str
) -> None:
    # OSM's tile policy blocks tile requests without a Referer (403 "Access blocked"), and our
    # page-wide Referrer-Policy is no-referrer, so the tile layer must opt back in, origin only.
    page.goto(server + "/?type=land")
    expect(page.locator(".leaflet-tile-loaded").first).to_be_visible()
    referers = page.tile_referers  # type: ignore[attr-defined]
    assert referers, "no tile was requested from https://tile.openstreetmap.org/"
    assert all(r == server + "/" for r in referers), referers
    assert not page.problems  # type: ignore[attr-defined]  (no CSP violations)


def test_reset_to_default_restores_the_seed_as_a_new_version(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(page.locator("path.leaflet-interactive")).to_have_count(1)
    original = area_coordinates(page, server)

    page.click("#btn-edit")
    vertices = page.locator(".leaflet-marker-icon.marker-icon:not(.marker-icon-middle)")
    box = vertices.first.bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 30, y + 30, steps=10)
    page.mouse.up()
    page.click("#btn-save")
    expect(page.locator("#status")).to_contain_text("Saved as version")
    assert area_coordinates(page, server) != original

    page.click("#btn-area-reset")
    expect(page.locator("#status")).to_contain_text("reset to the default")
    assert area_coordinates(page, server) == original
    expect(page.locator("#history option")).to_have_count(3)  # seed, edit, reset
    expect(page.locator("path.leaflet-interactive")).to_have_count(1)
    page.click("#btn-edit")  # no reset while editing: unsaved changes would be lost silently
    expect(page.locator("#btn-area-reset")).to_be_disabled()
    assert page.problems == []  # type: ignore[attr-defined]
