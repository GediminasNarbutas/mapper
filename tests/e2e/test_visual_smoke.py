"""Visual smoke check: the main screens render with the dark theme and without CSP errors.

Screenshots are written only when MAPPER_SHOTS_DIR is set, so a normal run leaves no files:
    MAPPER_SHOTS_DIR=some/dir uv run pytest -m e2e tests/e2e/test_visual_smoke.py
Data is the synthetic seed set from tests/seed_data.py.
"""

import os
import re
import struct
import zlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import run_server
from tests.e2e.test_listings_ui import prepare

pytestmark = pytest.mark.e2e

SHOTS = os.environ.get("MAPPER_SHOTS_DIR")


def shot(page: Page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / name))


PNG_SIGNATURE = bytes([0x89]) + b"PNG\r\n" + bytes([0x1A]) + b"\n"


def fake_tile(x: int, y: int) -> bytes:
    """A deterministic map-like 256px PNG (beige land, a park, two roads) so screenshots do not
    show the 1x1 stub as a flat colour. Purely cosmetic; no real map data."""
    size = 256
    land, park, road, edge = (242, 239, 233), (200, 225, 190), (255, 255, 255), (214, 208, 196)
    road_x = 40 + (x * 53 + y * 17) % 170
    road_y = 30 + (x * 31 + y * 71) % 180
    park_x, park_y = (x * 37) % 120, (y * 59) % 120
    rows = bytearray()
    for py in range(size):
        rows.append(0)  # PNG filter type: none
        for px in range(size):
            colour = land
            if park_x <= px < park_x + 110 and park_y <= py < park_y + 90:
                colour = park
            if abs(px - road_x) <= 5 or abs(py - road_y) <= 5:
                colour = edge
            if abs(px - road_x) <= 3 or abs(py - road_y) <= 3:
                colour = road
            rows.extend(colour)

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    return (
        PNG_SIGNATURE
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
        + chunk(b"IEND", b"")
    )


def use_fake_tiles(page: Page) -> None:
    def handler(route) -> None:  # noqa: ANN001 - playwright Route
        found = re.search(r"/(\d+)/(\d+)/(\d+)\.png", route.request.url)
        x, y = (int(found.group(2)), int(found.group(3))) if found else (0, 0)
        route.fulfill(status=200, content_type="image/png", body=fake_tile(x, y))

    page.context.route("https://tile.openstreetmap.org/**", handler)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    with run_server(tmp_path, prepare) as base:
        yield base


def test_dark_theme_map_list_and_popup(page: Page, server: str) -> None:
    page.set_viewport_size({"width": 1440, "height": 860})
    use_fake_tiles(page)
    page.add_init_script("localStorage.setItem('mapper.lastVisit', '2024-01-01T00:00:00.000Z');")
    page.goto(server + "/")
    expect(page.locator("#list-body tr")).not_to_have_count(0)
    expect(page.locator(".marker-cluster").first).to_be_visible()

    # Always dark, whatever the system setting is.
    assert page.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(0, 0, 0)"
    assert page.evaluate("getComputedStyle(document.getElementById('side')).width") == "520px"
    tile_filter = page.evaluate(
        "getComputedStyle(document.querySelector('.leaflet-tile-pane')).filter"
    )
    assert "brightness" in tile_filter
    shot(page, "01-map-clusters.png")

    # Open a popup from the list (zooms into the cluster, opens the marker's popup).
    page.locator("#list-body tr").first.click()
    expect(page.locator(".leaflet-popup")).to_be_visible()
    page.wait_for_timeout(600)  # let the zoom/pan animation settle
    shot(page, "02-popup-list.png")
    assert page.problems == []  # type: ignore[attr-defined]


def test_narrow_panel_hides_extra_columns(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(page.locator("#list-body tr")).not_to_have_count(0)
    # Widest panel first: at the default width the columns that fit depend on the font.
    page.locator("#side-resizer").focus()
    page.keyboard.press("End")
    expect(page.locator("#list-table th[data-sort=source]")).to_be_visible()
    page.keyboard.press("Home")
    expect(page.locator("#list-table th[data-sort=source]")).to_be_hidden()
    expect(page.locator("#list-table th[data-sort=price]")).to_be_visible()
    shot(page, "03-narrow-panel.png")


def test_captcha_page_screenshot(tmp_path: Path, page: Page) -> None:
    env = {
        "MAPPER_TESTING": "1",
        "MAPPER_TEST_FAKE_BLOCK": "1",
        "IN_CONTAINER": "0",
        "CAPTCHA_TIMEOUT_MIN": "5",
    }
    with run_server(tmp_path, extra_env=env) as base:
        page.goto(base + "/")
        page.click("#btn-scrape")
        expect(page.locator("#captcha-banner")).to_be_visible()
        shot(page, "04-captcha-banner.png")
        page.goto(base + "/captcha/fakeblock")
        expect(page.locator("#solve-site")).to_have_text("fakeblock")
        page.wait_for_timeout(500)
        shot(page, "05-captcha-page.png")
    assert page.problems == []  # type: ignore[attr-defined]
