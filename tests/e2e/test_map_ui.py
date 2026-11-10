"""Browser test of the map page against a real uvicorn process (run with `pytest -m e2e`).

Why a real server and a real browser: the CSP, the same-origin check on PUT and Leaflet-Geoman's
vertex dragging only exist in the browser, and unit tests cannot see them.
"""

import base64
import os
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect, sync_playwright

pytestmark = pytest.mark.e2e

REPO = Path(__file__).parents[2]
USER = "e2e-user"
PASSWORD = "e2e-password-123"  # noqa: S105 - throwaway test credential
# 1x1 transparent PNG, served instead of real OSM tiles so the test needs no internet.
BLANK_TILE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    port = free_port()
    env = {
        **os.environ,
        "APP_USER": USER,
        "APP_PASSWORD": PASSWORD,
        "DATA_DIR": str(tmp_path / "data"),
    }
    # cwd=tmp_path so a developer's real .env in the repo is never picked up.
    proc = subprocess.Popen(  # noqa: S603 - fixed argument list
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--app-dir",
            str(REPO),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        env=env,
        cwd=tmp_path,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            if proc.poll() is not None:
                pytest.fail(f"server exited early with code {proc.returncode}")
            try:
                urllib.request.urlopen(base + "/health", timeout=1)  # noqa: S310
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("server did not start")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture
def page(server: str) -> Iterator[Page]:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            http_credentials={"username": USER, "password": PASSWORD},
            viewport={"width": 1200, "height": 800},
        )
        context.route(
            "**/*.tile.openstreetmap.org/**",
            lambda route: route.fulfill(status=200, content_type="image/png", body=BLANK_TILE),
        )
        page = context.new_page()
        page.problems = []  # type: ignore[attr-defined]
        # CSP violations show up as console errors; failed script loads as page errors.
        page.on(
            "console",
            lambda m: page.problems.append(m.text) if m.type == "error" else None,  # type: ignore[attr-defined]
        )
        page.on("pageerror", lambda e: page.problems.append(str(e)))  # type: ignore[attr-defined]
        yield page
        browser.close()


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
