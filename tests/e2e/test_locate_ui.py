"""Browser test: "Fix location" in a popup. Type an address (Find) or drag the pin, Save, and the
listing stays there; "Reset to scraped" brings the scraped spot back. Nominatim is never
reached: the browser's /api/geocode request is answered by the test. Run with `pytest -m e2e`."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, Route, expect

from app.db import repo
from app.db.connection import connect, migrate
from tests.e2e.conftest import run_server
from tests.seed_data import _values

pytestmark = pytest.mark.e2e

SPOT = (55.93, 21.07)  # scraped position of the listing under test
FOUND = (55.945, 21.055)  # what the stubbed geocoder "finds"; inside the Palanga area


def prepare(data_dir: Path) -> None:
    conn = connect(data_dir / "mapper.db")
    try:
        migrate(conn)
        repo.insert_listing(conn, _values("one", price=150000, lat=SPOT[0], lon=SPOT[1]))
        repo.insert_listing(conn, _values("far", price=90000, lat=55.90, lon=21.04))
        repo.recompute_groups(conn)
    finally:
        conn.close()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    with run_server(tmp_path, prepare) as base:
        yield base


def stub_geocode(page: Page, lat: float, lon: float, in_area: bool = True) -> list[dict]:
    """Answer POST /api/geocode like the server would; returns the list of request bodies."""
    bodies: list[dict] = []

    def answer(route: Route) -> None:
        bodies.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"lat": lat, "lon": lon, "in_area": in_area}),
        )

    page.route("**/api/geocode", answer)
    return bodies


def open_popup(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(page.locator("#list-body tr")).to_have_count(2)
    page.evaluate(
        "([lat, lon]) => window.mapperMap.setView([lat, lon], 18, { animate: false })", SPOT
    )
    page.locator(".leaflet-marker-icon.pin").first.click()
    expect(page.locator(".leaflet-popup .locate-btn")).to_be_visible()


def stored(page: Page, server: str) -> dict:
    rows = page.request.get(server + "/api/listings?group_by=false").json()
    return next(r for r in rows if r["price"] == 150000)


def pin_position(page: Page) -> list[float]:
    return page.evaluate("() => window.mapperLocate.position()")


def test_find_address_then_save_keeps_the_new_position(page: Page, server: str) -> None:
    bodies = stub_geocode(page, *FOUND)
    open_popup(page, server)
    page.locator(".leaflet-popup .locate-btn").click()

    bar = page.locator("#locate-bar")
    expect(bar).to_be_visible()
    expect(page.locator("#locate-reset")).to_be_hidden()  # nothing to reset yet
    assert pin_position(page) == list(SPOT)

    page.locator("#locate-address").fill("Vytauto g. 5")
    page.locator("#locate-find").click()
    expect(page.locator("#locate-message")).to_contain_text("Drag the pin")
    assert pin_position(page) == list(FOUND)
    assert bodies == [{"address": "Vytauto g. 5", "region": "palanga"}]

    page.locator("#locate-save").click()
    expect(bar).to_be_hidden()
    assert page.evaluate("() => window.mapperLocate.position()") is None
    done = stored(page, server)
    assert (done["lat"], done["lon"]) == FOUND
    assert done["location_manual"] is True and done["manual_address"] == "Vytauto g. 5"
    expect(page.locator(".leaflet-marker-icon.pin-manual")).to_have_count(1)
    assert page.problems == []  # type: ignore[attr-defined]


def test_drag_the_pin_and_save(page: Page, server: str) -> None:
    open_popup(page, server)
    page.locator(".leaflet-popup .locate-btn").click()
    expect(page.locator("#locate-bar")).to_be_visible()

    pin = page.locator(".leaflet-marker-icon.locate-pin")
    box = pin.bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 40, y - 30, steps=8)
    page.mouse.up()
    moved = pin_position(page)
    assert moved != list(SPOT)

    page.locator("#locate-save").click()
    expect(page.locator("#locate-bar")).to_be_hidden()
    done = stored(page, server)
    assert (done["lat"], done["lon"]) == pytest.approx(tuple(moved))
    assert done["location_manual"] is True and done["manual_address"] is None


def test_reset_to_scraped_restores_the_original_spot(page: Page, server: str) -> None:
    stub_geocode(page, *FOUND)
    open_popup(page, server)
    page.locator(".leaflet-popup .locate-btn").click()
    page.locator("#locate-address").fill("Vytauto g. 5")
    page.locator("#locate-find").click()
    page.locator("#locate-save").click()
    expect(page.locator("#locate-bar")).to_be_hidden()
    expect(page.locator(".leaflet-marker-icon.pin-manual")).to_have_count(1)

    page.evaluate(
        "([lat, lon]) => window.mapperMap.setView([lat, lon], 18, { animate: false })", FOUND
    )
    page.locator(".leaflet-marker-icon.pin-manual").click()
    page.locator(".leaflet-popup .locate-btn").click()
    expect(page.locator("#locate-reset")).to_be_visible()
    page.locator("#locate-reset").click()

    expect(page.locator("#locate-bar")).to_be_hidden()
    expect(page.locator(".leaflet-marker-icon.pin-manual")).to_have_count(0)
    done = stored(page, server)
    assert (done["lat"], done["lon"]) == SPOT and done["location_manual"] is False


def test_address_not_found_is_said_and_the_pin_stays(page: Page, server: str) -> None:
    page.route(
        "**/api/geocode",
        lambda route: route.fulfill(
            status=404, content_type="application/json", body='{"detail":"Address not found"}'
        ),
    )
    open_popup(page, server)
    page.locator(".leaflet-popup .locate-btn").click()
    page.locator("#locate-address").fill("Nowhere g. 1")
    page.locator("#locate-address").press("Enter")  # Enter works like the Find button
    expect(page.locator("#locate-message")).to_contain_text("Address not found")
    assert pin_position(page) == list(SPOT)


def test_cancel_leaves_everything_as_it_was(page: Page, server: str) -> None:
    stub_geocode(page, *FOUND)
    open_popup(page, server)
    page.locator(".leaflet-popup .locate-btn").click()
    page.locator("#locate-address").fill("Vytauto g. 5")
    page.locator("#locate-find").click()
    page.locator("#locate-cancel").click()
    expect(page.locator("#locate-bar")).to_be_hidden()
    expect(page.locator(".leaflet-marker-icon.locate-pin")).to_have_count(0)
    done = stored(page, server)
    assert (done["lat"], done["lon"]) == SPOT and done["location_manual"] is False


def test_point_outside_the_area_is_warned_and_can_be_undone(page: Page, server: str) -> None:
    stub_geocode(page, 55.95, 21.50, in_area=False)
    open_popup(page, server)
    page.locator(".leaflet-popup .locate-btn").click()
    page.locator("#locate-address").fill("Kampas g. 1")
    page.locator("#locate-find").click()
    expect(page.locator("#locate-message")).to_contain_text("outside the search area")

    page.locator("#locate-save").click()
    expect(page.locator("#locate-bar")).to_be_visible()  # stays: it carries the Undo
    expect(page.locator("#locate-message")).to_contain_text("hidden")
    expect(page.locator("#locate-save")).to_be_hidden()
    expect(page.locator("#list-body tr")).to_have_count(1)  # the listing left the area

    page.locator("#locate-undo").click()
    expect(page.locator("#locate-bar")).to_be_hidden()
    expect(page.locator("#list-body tr")).to_have_count(2)
    rows = page.request.get(server + "/api/listings?group_by=false").json()
    assert {(r["lat"], r["lon"]) for r in rows} >= {SPOT}


def test_fix_location_is_refused_while_the_area_is_edited(page: Page, server: str) -> None:
    open_popup(page, server)
    page.locator("#btn-edit").click()
    page.locator(".leaflet-popup .locate-btn").click()
    expect(page.locator(".leaflet-popup .locate-error")).to_contain_text("search area")
    expect(page.locator("#locate-bar")).to_be_hidden()


def test_area_editing_is_blocked_while_fixing_a_location(page: Page, server: str) -> None:
    open_popup(page, server)
    page.locator(".leaflet-popup .locate-btn").click()
    expect(page.locator("#btn-edit")).to_be_disabled()
    page.locator("#locate-cancel").click()
    expect(page.locator("#btn-edit")).to_be_enabled()


def test_undo_after_saving_outside_returns_to_the_earlier_manual_position(
    page: Page, server: str
) -> None:
    stub_geocode(page, *FOUND)
    open_popup(page, server)
    page.locator(".leaflet-popup .locate-btn").click()
    page.locator("#locate-address").fill("Vytauto g. 5")
    page.locator("#locate-find").click()
    page.locator("#locate-save").click()
    expect(page.locator(".leaflet-marker-icon.pin-manual")).to_have_count(1)

    stub_geocode(page, 55.95, 21.50, in_area=False)  # newer routes win
    page.evaluate(
        "([lat, lon]) => window.mapperMap.setView([lat, lon], 18, { animate: false })", FOUND
    )
    page.locator(".leaflet-marker-icon.pin-manual").click()
    page.locator(".leaflet-popup .locate-btn").last.click()  # an older popup may linger hidden
    page.locator("#locate-address").fill("Kampas g. 1")
    page.locator("#locate-find").click()
    page.locator("#locate-save").click()
    expect(page.locator("#locate-undo")).to_be_visible()
    expect(page.locator("#list-body tr")).to_have_count(1)

    page.locator("#locate-undo").click()
    expect(page.locator("#locate-bar")).to_be_hidden()
    expect(page.locator("#list-body tr")).to_have_count(2)
    done = stored(page, server)
    assert (done["lat"], done["lon"]) == FOUND  # the first fix, not the scraped spot
    assert done["location_manual"] is True and done["manual_address"] == "Vytauto g. 5"
