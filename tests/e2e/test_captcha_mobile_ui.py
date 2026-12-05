"""The CAPTCHA solve page on a phone (run with `pytest -m e2e`).

Local mode uses the fake-block server of test_captcha_ui.py. VNC mode needs a display server, so
the browser is told the solve is in "vnc" mode through stubbed API answers, and noVNC itself is
replaced by a tiny recording stand-in: the page logic (zoom, move, typing) is what is tested.
"""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e.conftest import run_server

pytestmark = pytest.mark.e2e

# Stands in for /static/vendor/novnc-1.7.0/core/rfb.js: connects at once, records key presses.
FAKE_RFB = """
window.__keys = [];
export default class RFB {
  constructor(element, url, options) {
    this.listeners = {};
    window.__rfbOptions = options;
    setTimeout(() => this.emit("connect"), 0);
  }
  addEventListener(name, handler) {
    (this.listeners[name] = this.listeners[name] || []).push(handler);
  }
  emit(name) { for (const handler of this.listeners[name] || []) handler({}); }
  sendKey(keysym, code) { window.__keys.push([keysym, code]); }
  disconnect() {}
}
"""
TYPED = "Aé€ ą1"
TYPED_KEYSYMS = [0x41, 0xE9, 0x01000000 + 0x20AC, 0x20, 0x01000105, 0x31]


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    env = {
        "MAPPER_TESTING": "1",  # the fake-block hook is ignored without this second flag
        "MAPPER_TEST_FAKE_BLOCK": "1",
        "IN_CONTAINER": "0",
        "CAPTCHA_TIMEOUT_MIN": "5",
    }
    with run_server(tmp_path, extra_env=env) as base:
        yield base


def box(page: Page, selector: str) -> dict:
    found = page.locator(selector).bounding_box()
    assert found is not None, f"{selector} is not visible"
    return found


def fake_vnc_mode(page: Page) -> None:
    def answer(body: dict) -> object:
        def handler(route: Route) -> None:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        return handler

    page.route(
        "**/api/captcha/fakeblock",
        answer({"site": "fakeblock", "host": "example.test", "seconds_left": 300, "mode": "vnc"}),
    )
    page.route(
        "**/api/captcha/fakeblock/token",
        answer({"token": "test-token", "vnc_password": "test-password"}),
    )
    page.route(
        "**/static/vendor/novnc-1.7.0/core/rfb.js",
        lambda route: route.fulfill(status=200, content_type="text/javascript", body=FAKE_RFB),
    )


def test_local_mode_fits_one_screen_with_big_buttons(phone_page: Page, server: str) -> None:
    phone_page.goto(server + "/")
    phone_page.locator('#tabbar button[data-view="scrape"]').tap()
    phone_page.locator("#btn-scrape").tap()
    expect(phone_page.locator("#captcha-banner")).to_be_visible(timeout=15_000)
    phone_page.goto(server + "/captcha/fakeblock")
    expect(phone_page.locator("#solve-help")).to_contain_text("window opened on the host")
    expect(phone_page.locator("#btn-done")).to_be_enabled()

    done = box(phone_page, "#btn-done")
    cancel = box(phone_page, "#btn-cancel-solve")
    countdown = box(phone_page, "#solve-countdown")
    assert done["height"] >= 44 and cancel["height"] >= 44
    # Cancel left, the countdown between, Done (the main action) right; all on screen
    assert cancel["x"] < countdown["x"] < done["x"]
    assert done["x"] + done["width"] <= 390 and done["y"] + done["height"] <= 844
    # the remote-screen helpers do not exist without a remote screen
    expect(phone_page.locator("#solve-tools")).to_be_hidden()
    # the page is exactly one screen: no scrolling
    overflow = phone_page.evaluate(
        "[document.documentElement.scrollWidth - innerWidth,"
        " document.documentElement.scrollHeight - innerHeight]"
    )
    assert overflow == [0, 0]
    assert phone_page.problems == []  # type: ignore[attr-defined]


def test_vnc_mode_zoom_move_and_typing(phone_page: Page, server: str) -> None:
    fake_vnc_mode(phone_page)
    sent: list[str] = []
    phone_page.on("request", lambda r: sent.append(r.url + (r.post_data or "")))
    phone_page.goto(server + "/captcha/fakeblock")
    screen = phone_page.locator("#solve-screen")
    expect(screen).to_have_attribute("data-state", "connected")
    expect(phone_page.locator("#solve-tools")).to_be_visible()

    # Fit: the whole remote screen is shown, no scrolling inside the box
    viewport = phone_page.locator("#solve-viewport")
    assert box(phone_page, "#solve-screen")["width"] <= 390
    assert phone_page.evaluate("(n) => n.scrollWidth <= n.clientWidth", viewport.element_handle())
    expect(phone_page.locator("#btn-move")).to_be_disabled()  # nothing to move yet

    # Zoom in: the box is the remote size, 1600px, and the view starts at the browser window
    phone_page.locator("#btn-zoom").tap()
    expect(phone_page.locator("#btn-zoom")).to_have_text("Fit")
    assert box(phone_page, "#solve-screen")["width"] == 1600
    scrolled = phone_page.evaluate(
        """() => {
          const n = document.getElementById('solve-viewport');
          return { canScroll: n.scrollWidth > n.clientWidth, left: n.scrollLeft, top: n.scrollTop,
                   width: n.clientWidth, height: n.clientHeight };
        }"""
    )
    assert scrolled["canScroll"]
    # centred on the middle of the 1440x960 window at 0,0 (browser.WINDOW_ARGS)
    assert scrolled["left"] == pytest.approx(720 - scrolled["width"] / 2, abs=1)
    assert scrolled["top"] == pytest.approx(480 - scrolled["height"] / 2, abs=1)

    # Move screen: touches go through the screen so a drag scrolls the box instead of clicking
    assert (
        phone_page.evaluate(
            "getComputedStyle(document.getElementById('solve-screen')).pointerEvents"
        )
        == "auto"
    )
    phone_page.locator("#btn-move").tap()
    expect(phone_page.locator("#btn-move")).to_have_attribute("aria-pressed", "true")
    assert (
        phone_page.evaluate(
            "getComputedStyle(document.getElementById('solve-screen')).pointerEvents"
        )
        == "none"
    )

    # Typing: each character becomes a key press; Enter and Backspace have buttons
    phone_page.locator("#solve-type").fill(TYPED)
    phone_page.locator("#btn-type-send").tap()
    expect(phone_page.locator("#solve-type")).to_have_value("")
    phone_page.locator("#btn-type-enter").tap()
    phone_page.locator("#btn-type-backspace").tap()
    keys = phone_page.evaluate("window.__keys")
    assert [k[0] for k in keys] == [*TYPED_KEYSYMS, 0xFF0D, 0xFF08]
    assert keys[-2][1] == "Enter" and keys[-1][1] == "Backspace"
    # the typed text never left the page: no request to our server carries it
    leaks = ("%C3%A9", "A%C3%A9", "%E2%82%AC", "%C4%85", "é", "€", "ą")
    assert not [r for r in sent if any(piece in r for piece in leaks)]
    assert phone_page.locator("#solve-message").inner_text().find("Aé") == -1

    # Fit again: back to the overview, Move is off and disabled
    phone_page.locator("#btn-zoom").tap()
    expect(phone_page.locator("#btn-zoom")).to_have_text("Zoom in")
    expect(phone_page.locator("#btn-move")).to_be_disabled()
    expect(phone_page.locator("#btn-move")).to_have_attribute("aria-pressed", "false")
    assert box(phone_page, "#solve-screen")["width"] <= 390

    # the Done / Cancel bar was on screen the whole time
    done = box(phone_page, "#btn-done")
    assert done["height"] >= 44 and done["y"] + done["height"] <= 844
    assert phone_page.problems == []  # type: ignore[attr-defined]
