"""CAPTCHA flow in a real browser against a real server (run with `pytest -m e2e`).

The server runs with MAPPER_TEST_FAKE_BLOCK=1: its only source is blocked on the first fetch, so
a scrape ends in a pending solve without any real site or browser window. A tiny local HTTP
server plays Discord, which proves the notification really leaves the process.
"""

import json
import re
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
    assert link.get_attribute("href").startswith("/captcha/fakeblock#t=")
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
    expect(page.locator("#solve-message")).to_contain_text("no longer waiting")
    expect(page.locator("#btn-done")).to_be_disabled()
    # the details call answers 404 on purpose; the browser logs that as a console error
    assert all("404" in problem for problem in page.problems)


def test_phone_opens_discord_link_without_password(page: Page, server: str, discord) -> None:
    page.goto(server + "/")
    page.click("#btn-scrape")
    expect(page.locator("#captcha-banner")).to_be_visible(timeout=15_000)
    description = next(
        e["description"]
        for b in discord.bodies
        for e in b.get("embeds", [])
        if "Solve it" in e["description"]
    )
    found = re.search(r"http://\S+/captcha/fakeblock#t=(\S+)", description)
    assert found and "?" not in found.group(0)  # a fragment: never in a request line or log
    # PUBLIC_BASE_URL is not this test server's port, so rebuild the link on the real origin
    link = server + "/captcha/fakeblock#t=" + found.group(1)

    # A phone: touch, small screen, and no http_credentials at all.
    context = page.context.browser.new_context(
        viewport={"width": 390, "height": 760}, has_touch=True
    )
    phone = context.new_page()
    problems: list[str] = []
    phone.on("pageerror", lambda e: problems.append(str(e)))
    phone.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    phone.goto(link)
    expect(phone.locator("#solve-site")).to_have_text("fakeblock")
    expect(phone.locator("#solve-help")).to_contain_text("window opened on the host")
    expect(phone.locator("#btn-done")).to_be_enabled()
    # everything else is still locked for this browser
    assert phone.request.get(server + "/api/captcha").status == 401
    assert phone.request.get(server + "/api/listings").status == 401
    # the same URL without its fragment gets nowhere
    bare = context.new_page()
    bare.goto(server + "/captcha/fakeblock")
    expect(bare.locator("#solve-message")).to_contain_text("no longer waiting")
    expect(bare.locator("#btn-done")).to_be_disabled()
    phone.click("#btn-done")
    expect(phone.locator("#solve-message")).to_contain_text("scrape continues")
    context.close()
    # 401s on purpose appear as console errors; only script errors would be a real problem
    assert not [p for p in problems if "401" not in p and "Unauthorized" not in p]
    assert page.request.get(server + "/api/captcha").json() == []
