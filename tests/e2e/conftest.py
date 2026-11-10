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


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def run_server(
    tmp_path: Path,
    prepare: Callable[[Path], None] | None = None,
    extra_env: dict[str, str] | None = None,
) -> Iterator[str]:
    """Start the app on a free port with an empty temp DATA_DIR and yield its base URL.
    `extra_env` adds environment variables. `prepare(data_dir)` runs first, so a test can put
    rows/files in place before startup."""
    port = free_port()
    if prepare is not None:
        (tmp_path / "data").mkdir(parents=True, exist_ok=True)
        prepare(tmp_path / "data")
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


@pytest.fixture
def page(server: str) -> Iterator[Page]:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            http_credentials={"username": USER, "password": PASSWORD},
            viewport={"width": 1200, "height": 800},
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
        yield page
        browser.close()
