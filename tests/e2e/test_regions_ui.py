"""Browser tests for the region picker: placement, switching, URL, per-region data, daily switch.

Palanga gets the usual synthetic listings, Kaunas gets two of its own. Run with `pytest -m e2e`.
"""

import json
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from app.db.connection import connect, migrate
from tests.e2e.conftest import PASSWORD, USER, run_server
from tests.seed_data import _values, seed_listings

pytestmark = pytest.mark.e2e

KAUNAS_CENTRE = (54.8985, 23.9036)
PALANGA_ROWS = 6  # visible Palanga listings in tests/seed_data.py


def prepare(data_dir: Path) -> None:
    from app.db import repo

    conn = connect(data_dir / "mapper.db")
    try:
        migrate(conn)
        seed_listings(conn)
        for name, lat, price in (("k-one", 54.90, 777_000), ("k-two", 54.91, 888_000)):
            repo.insert_listing(
                conn,
                _values(
                    name, region="kaunas", lat=lat, lon=23.90, address="Kaunas", in_polygon=1,
                    title=f"Kaunas flat {name}",
                    price=price,
                ),
            )  # fmt: skip
    finally:
        conn.close()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    with run_server(tmp_path, prepare) as base:
        yield base


def server_json(base: str, path: str):
    import base64

    request = urllib.request.Request(base + path)  # noqa: S310 - local test server
    token = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    request.add_header("Authorization", "Basic " + token)
    with urllib.request.urlopen(request) as response:  # noqa: S310
        return json.load(response)


def map_center(page: Page) -> tuple[float, float]:
    center = page.evaluate(
        "() => { const c = window.mapperMap.getCenter(); return [c.lat, c.lng]; }"
    )
    return center[0], center[1]


def wait_for_rows(page: Page, count: int) -> None:
    expect(page.locator("#list-body tr")).to_have_count(count)


def test_dropdown_sits_left_of_search_area_and_lists_all_regions(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(page.locator("#region option")).to_have_count(7)
    names = page.locator("#region option").all_text_contents()
    assert names == ["Palanga", "Neringa", "Vilnius", "Kaunas", "Klaipėda", "Šiauliai", "Panevėžys"]
    expect(page.locator("#region")).to_have_value("palanga")  # this fixture starts on Palanga
    select = page.locator("#region").bounding_box()
    heading = page.locator("#toolbar strong").bounding_box()
    assert select and heading
    assert select["x"] + select["width"] <= heading["x"]
    assert abs(select["y"] - heading["y"]) < 40  # same toolbar row
    switch = page.locator("#region-active")
    expect(switch).to_be_checked()  # this fixture's Palanga is active
    expect(switch).to_have_attribute("role", "switch")
    expect(page.get_by_text("Scrape daily")).to_be_visible()
    assert page.problems == []  # type: ignore[attr-defined]


def test_switching_to_kaunas_moves_map_loads_area_and_listings(page: Page, server: str) -> None:
    page.goto(server + "/")
    wait_for_rows(page, PALANGA_ROWS)
    lat, _ = map_center(page)
    assert 55.8 < lat < 56.1

    page.locator("#region").select_option("kaunas")

    page.wait_for_function(
        "() => { const c = window.mapperMap.getCenter(); return Math.abs(c.lat - 54.8985) < 0.1 "
        "&& Math.abs(c.lng - 23.9036) < 0.15; }",
        timeout=15000,
    )
    wait_for_rows(page, 2)
    text = page.locator("#list-body").inner_text()
    assert "777 000" in text and "888 000" in text  # Kaunas' own listings
    assert "100 000" not in text and "150 000" not in text  # none of Palanga's
    # The polygon on the map is Kaunas' seed area (city + Kauno r. sav.: it spans the city centre
    # at 54.90 N), and its history has the one seed version.
    bounds = page.evaluate(
        "() => { let b = null; window.mapperMap.eachLayer(l => {"
        " if (l.getBounds && l instanceof L.Polygon) b = l.getBounds(); });"
        " return b && [b.getSouth(), b.getNorth()]; }"
    )
    assert bounds and 54.6 < bounds[0] < 54.8 and 55.1 < bounds[1] < 55.3
    expect(page.locator("#history option")).to_have_count(1)
    assert "region=kaunas" in page.url
    # First selection activated the region and offers a scrape.
    expect(page.locator("#region-hint")).to_be_visible()
    expect(page.locator("#region-hint-text")).to_contain_text("Kaunas activated")
    expect(page.locator("#region-active")).to_be_checked()
    # The server remembers it.
    assert server_json(server, "/api/regions/selected")["region"] == "kaunas"
    assert page.problems == []  # type: ignore[attr-defined]


def test_region_in_url_survives_reload_and_wins_over_the_saved_one(page: Page, server: str) -> None:
    page.goto(server + "/")
    page.locator("#region").select_option("kaunas")
    wait_for_rows(page, 2)
    page.reload()
    expect(page.locator("#region")).to_have_value("kaunas")
    wait_for_rows(page, 2)
    assert "region=kaunas" in page.url

    # Server remembers kaunas, but the URL asks for palanga: the URL wins.
    page.goto(server + "/?region=palanga")
    expect(page.locator("#region")).to_have_value("palanga")
    wait_for_rows(page, PALANGA_ROWS)
    assert server_json(server, "/api/regions/selected")["region"] == "palanga"
    # With no region in the URL the saved one is restored and put in the URL.
    page.goto(server + "/")
    expect(page.locator("#region")).to_have_value("palanga")
    page.wait_for_function("() => location.search.includes('region=palanga')")
    assert page.problems == []  # type: ignore[attr-defined]


def test_scrape_daily_switch_and_last_active_region_guard(page: Page, server: str) -> None:
    page.goto(server + "/")
    switch = page.locator("#region-active")
    expect(switch).to_be_checked()
    # Palanga is the only active region: switching it off is refused and the switch snaps back.
    page.locator(".switch").click()
    expect(page.locator("#status")).to_contain_text("At least one region")
    expect(switch).to_be_checked()

    page.locator("#region").select_option("kaunas")  # activates kaunas
    # Palanga was already active, so the switch stays checked throughout and proves nothing by
    # itself; wait for the "activated" hint instead. It only appears once the server has
    # confirmed the switch to kaunas, so the daily-scrape toggle below really acts on kaunas
    # and not on a still-in-flight palanga (a race that showed up as flaky CI failures: the
    # switch click fired before the region switch committed, toggled palanga off, got refused,
    # and a later "mapper:region-changed" handler then wiped #status back to blank).
    expect(page.locator("#region-hint")).to_be_visible()
    expect(switch).to_be_checked()
    page.locator(".switch").click()
    expect(switch).not_to_be_checked()
    expect(page.locator("#status")).to_contain_text("no longer scraped daily")
    states = {r["key"]: r["active"] for r in server_json(server, "/api/regions")}
    assert states["kaunas"] is False and states["palanga"] is True
    page.locator(".switch").click()
    expect(switch).to_be_checked()
    assert server_json(server, "/api/regions")[3]["active"] is True
    assert page.problems == [] or all("409" in p for p in page.problems)  # type: ignore[attr-defined]


def test_picker_is_locked_while_editing_the_area(page: Page, server: str) -> None:
    page.goto(server + "/")
    page.locator("#btn-edit").click()
    expect(page.locator("#region")).to_be_disabled()
    expect(page.locator("#region-active")).to_be_disabled()
    page.locator("#btn-cancel").click()
    expect(page.locator("#region")).to_be_enabled()


def test_a_new_install_starts_on_kaunas(page: Page, tmp_path: Path) -> None:
    # Its own folder: the `page` fixture already started a server on tmp_path itself.
    with run_server(tmp_path / "fresh", fresh=True) as base:
        page.goto(base + "/")
        expect(page.locator("#region")).to_have_value("kaunas")
        expect(page.locator("#region-active")).to_be_checked()
        expect(page.locator(".leaflet-overlay-pane path").first).to_be_attached()  # area drawn
        lat = page.evaluate("window.mapperMap.getCenter().lat")
        assert 54.7 < lat < 55.1  # Kaunas, not the Baltic coast
