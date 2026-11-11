"""CAPTCHA flow in a real browser against a real server (run with `pytest -m e2e`).

The server runs with MAPPER_TEST_FAKE_BLOCK=1: its only source is blocked on the first fetch, so
a scrape ends in a pending solve without any real site or browser window. A tiny local HTTP
server plays Discord, which proves the notification really leaves the process.
"""

import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import run_server

pytestmark = pytest.mark.e2e


class FakeDiscord:
    def __init__(self) -> None:
        self.bodies: list[dict] = []
        bodies = self.bodies

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - http.server's naming
                length = int(self.headers.get("content-length", "0"))
                bodies.append(json.loads(self.rfile.read(length)))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_port}/api/webhooks/1/token"


@pytest.fixture
def discord() -> Iterator[FakeDiscord]:
    fake = FakeDiscord()
    yield fake
    fake.httpd.shutdown()


@pytest.fixture
def server(tmp_path: Path, discord: FakeDiscord) -> Iterator[str]:
    # Overrides the shared `server` fixture, so the shared `page` fixture uses this one.
    env = {
        "MAPPER_TESTING": "1",  # the fake-block hook is ignored without this second flag
        "MAPPER_TEST_FAKE_BLOCK": "1",
        "DISCORD_WEBHOOK_URL": discord.url,
        "IN_CONTAINER": "0",  # local mode: "a window opened on the host" instead of noVNC
        "CAPTCHA_TIMEOUT_MIN": "5",
    }
    with run_server(tmp_path, extra_env=env) as base:
        yield base


def test_block_banner_solve_page_done_and_discord(page: Page, server: str, discord: FakeDiscord):
    page.goto(server + "/")
    page.click("#btn-scrape")

    banner = page.locator("#captcha-banner")
    expect(banner).to_be_visible(timeout=15_000)
    expect(banner).to_contain_text("fakeblock")
    link = banner.get_by_role("link", name="Solve CAPTCHA")
    assert link.get_attribute("href") == "/captcha/fakeblock"
    # the run panel offers the same link for the blocked source
    expect(page.locator("a.run-captcha")).to_have_text("Solve CAPTCHA")

    page.goto(server + "/captcha/fakeblock")
    expect(page.locator("#solve-site")).to_have_text("fakeblock")
    expect(page.locator("#solve-help")).to_contain_text("window opened on the host")
    expect(page.locator("#btn-done")).to_be_enabled()
    expect(page.locator("#solve-countdown")).to_contain_text("Time left")

    # The token endpoint works through the browser (Basic auth + same-origin on the POST).
    token = page.evaluate(
        "fetch('/api/captcha/fakeblock/token', {method: 'POST', credentials: 'same-origin'})"
        ".then(r => r.json())"
    )
    assert len(token["token"]) >= 43

    page.click("#btn-done")
    expect(page.locator("#solve-message")).to_contain_text("scrape continues")
    assert page.request.get(server + "/api/captcha").json() == []

    # The run resumes the site and finishes: ok, one listing stored.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        latest = page.request.get(server + "/api/runs/latest").json()
        if not latest["running"]:
            break
        time.sleep(0.3)
    assert latest["status"] == "ok"
    assert latest["sources"][0]["status"] == "ok" and latest["sources"][0]["found"] == 1

    # Discord got the block alert with the solve link, and the new-listing message.
    texts = [json.dumps(b) for b in discord.bodies]
    assert any("/captcha/fakeblock" in t and "needs a human" in t for t in texts)
    assert any("Test flat after CAPTCHA" in t for t in texts)
    assert all(b["allowed_mentions"] == {"parse": []} for b in discord.bodies)

    assert page.problems == []  # no CSP violations or script errors on either page


def test_solve_page_without_pending_solve(page: Page, server: str) -> None:
    page.goto(server + "/captcha/fakeblock")
    expect(page.locator("#solve-message")).to_contain_text("No CAPTCHA is waiting")
    expect(page.locator("#btn-done")).to_be_disabled()
    assert page.problems == []
