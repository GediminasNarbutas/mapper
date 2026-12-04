"""The "Stop scrape" button in a real browser against a real server (run with `pytest -m e2e`).

Uses the fake-block hook (as test_captcha_ui.py): the scrape ends up waiting for a CAPTCHA solve,
which is a genuine in-progress run with no real site or browser window. Stopping it must release
that wait and end the run as "stopped".
"""

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import run_server

pytestmark = pytest.mark.e2e


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    env = {
        "MAPPER_TESTING": "1",
        "MAPPER_TEST_FAKE_BLOCK": "1",
        "IN_CONTAINER": "0",
        "CAPTCHA_TIMEOUT_MIN": "5",
    }
    with run_server(tmp_path, extra_env=env) as base:
        yield base


def test_stop_button_only_while_running_and_stops_the_run(page: Page, server: str) -> None:
    stop_posts: list[str] = []
    page.on(
        "request",
        lambda r: (
            stop_posts.append(r.url) if r.method == "POST" and r.url.endswith("/stop") else None
        ),
    )
    page.goto(server + "/")
    expect(page.locator("#btn-scrape")).to_be_enabled()
    expect(page.locator("#btn-stop-scrape")).to_be_hidden()

    page.click("#btn-scrape")
    expect(page.locator("#captcha-banner")).to_be_visible(timeout=15_000)  # the run is waiting
    stop = page.locator("#btn-stop-scrape")
    expect(stop).to_be_visible()

    # Cancelling the confirm() sends nothing and the run goes on.
    page.once("dialog", lambda dialog: dialog.dismiss())
    stop.click()
    assert stop_posts == []
    assert page.request.get(server + "/api/runs/latest").json()["running"] is True

    page.once("dialog", lambda dialog: dialog.accept())
    stop.click()
    assert len(stop_posts) == 1
    expect(page.locator("#run-message")).to_contain_text("Stopping")

    # The CAPTCHA wait is released; polling sees the run end and the controls go back.
    expect(stop).to_be_hidden(timeout=20_000)
    expect(page.locator("#btn-scrape")).to_be_enabled()
    expect(page.locator("#run-message")).to_have_text("")
    deadline = time.monotonic() + 10
    while True:
        latest = page.request.get(server + "/api/runs/latest").json()
        if not latest["running"] or time.monotonic() > deadline:
            break
        time.sleep(0.3)
    assert latest["status"] == "stopped"
    assert latest["sources"][0]["status"] == "stopped"
    assert page.request.get(server + "/api/captcha").json() == []
    expect(page.locator("#run-sources .badge.st-stopped")).to_have_count(1)
    assert page.problems == []
