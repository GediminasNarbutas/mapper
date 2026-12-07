"""Fixtures shared by the browser tests: a real uvicorn process and a Chromium page.

Importing this needs no browser; they only run with `pytest -m e2e`.
"""

import base64
import os
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from playwright.sync_api import Page, sync_playwright

REPO = Path(__file__).parents[2]
USER = "e2e-user"
PASSWORD = "e2e-password-123"  # noqa: S105 - throwaway test credential
# 1x1 transparent PNG, served instead of real OSM tiles so the test needs no internet.
BLANK_TILE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


# Ports Chromium refuses to open (net::ERR_UNSAFE_PORT), from its kRestrictedPorts list.
# Windows can hand out low ports such as 1723, which made random e2e tests fail.
CHROMIUM_BLOCKED_PORTS = frozenset(
    {1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667,
     6668, 6669, 6679, 6697, 10080}
)  # fmt: skip


def free_port() -> int:
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        # Everything at or below 1024 is either privileged or on Chromium's blocked list.
        if port > 1024 and port not in CHROMIUM_BLOCKED_PORTS:
            return port


@contextmanager
def run_server(
    tmp_path: Path,
    prepare: Callable[[Path], None] | None = None,
    extra_env: dict[str, str] | None = None,
    fresh: bool = False,
) -> Iterator[str]:
    """Start the app on a free port with an empty temp DATA_DIR and yield its base URL.
    `extra_env` adds environment variables. `prepare(data_dir)` runs first, so a test can put
    rows/files in place before startup. Most tests were written around Palanga, so the database
    starts in a Palanga state; `fresh=True` leaves it to the app's real first-start defaults
    (Kaunas)."""
    port = free_port()
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)  # also the server's working directory
    if not fresh:
        from app.db.connection import connect, migrate
        from tests.conftest import pin_palanga

        db = connect(data_dir / "mapper.db")
        try:
            migrate(db)
            pin_palanga(db)
        finally:
            db.close()
    if prepare is not None:
        prepare(data_dir)
    env = {
        **os.environ,
        "APP_USER": USER,
        "APP_PASSWORD": PASSWORD,
        "DATA_DIR": str(tmp_path / "data"),
        "SCHEDULER_ENABLED": "false",  # no cron thread in browser tests
        **(extra_env or {}),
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
def server(tmp_path: Path) -> Iterator[str]:
    with run_server(tmp_path) as base:
        yield base


def open_page(playwright_, **context_args) -> tuple:  # noqa: ANN001, ANN003 - playwright objects
    """Launch Chromium and return (browser, page) with the shared test setup: Basic-auth
    credentials, stubbed OSM tiles, and `page.problems` collecting console errors/CSP violations."""
    browser = playwright_.chromium.launch()
    context = browser.new_context(
        http_credentials={"username": USER, "password": PASSWORD}, **context_args
    )
    tile_referers: list[str | None] = []

    def stub_tile(route) -> None:  # noqa: ANN001 - playwright Route
        # Record what OSM would see: its tile policy blocks requests without a Referer.
        tile_referers.append(route.request.headers.get("referer"))
        route.fulfill(status=200, content_type="image/png", body=BLANK_TILE)

    context.route("https://tile.openstreetmap.org/**", stub_tile)
    page = context.new_page()
    page.problems = []  # type: ignore[attr-defined]
    page.tile_referers = tile_referers  # type: ignore[attr-defined]
    # CSP violations show up as console errors; failed script loads as page errors.
    page.on(
        "console",
        lambda m: page.problems.append(m.text) if m.type == "error" else None,  # type: ignore[attr-defined]
    )
    page.on("pageerror", lambda e: page.problems.append(str(e)))  # type: ignore[attr-defined]
    return browser, page


@pytest.fixture
def page(server: str) -> Iterator[Page]:
    with sync_playwright() as p:
        browser, page = open_page(p, viewport={"width": 1200, "height": 800})
        yield page
        browser.close()


# A phone: 390x844, touch, mobile emulation (hover: none, pointer: coarse), 2x pixels.
PHONE = {
    "viewport": {"width": 390, "height": 844},
    "has_touch": True,
    "is_mobile": True,
    "device_scale_factor": 2,
}


@pytest.fixture
def phone_page(server: str) -> Iterator[Page]:
    with sync_playwright() as p:
        browser, page = open_page(p, **PHONE)
        yield page
        browser.close()


def touch_drag(page: Page, start: tuple[float, float], end: tuple[float, float], steps: int = 8):
    """Drag one finger from `start` to `end` (viewport CSS pixels) with real touch events."""
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {
        "type": "touchStart", "touchPoints": [{"x": start[0], "y": start[1]}],
    })  # fmt: skip
    for i in range(1, steps + 1):
        x = start[0] + (end[0] - start[0]) * i / steps
        y = start[1] + (end[1] - start[1]) * i / steps
        cdp.send(
            "Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y}]}
        )
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()


def settled_center(page: Page, locator) -> tuple[float, float]:  # noqa: ANN001 - Locator
    """Centre of `locator` once it has stopped moving (same spot over several frames in a row).

    The map can still be animating (fit-to-polygon zoom) or resizing (the toolbar swaps buttons
    when editing starts) when an element first appears; a drag aimed at the first position then
    grabs nothing. Waiting for a stable position is the real condition, not a fixed sleep."""
    locator.first.wait_for(state="visible")
    last = None
    stable = 0
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        box = locator.first.bounding_box()
        page.evaluate("() => new Promise((resolve) => requestAnimationFrame(resolve))")
        if box is not None:
            now = (round(box["x"] + box["width"] / 2, 1), round(box["y"] + box["height"] / 2, 1))
            stable = stable + 1 if now == last else 0
            last = now
            if stable >= 5:
                return now
    raise AssertionError(f"{locator} kept moving for 10 s")
