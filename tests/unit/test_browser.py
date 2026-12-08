from pathlib import Path

import pytest

from app.scraping.browser import BrowserFetcher, RateLimiter, SiteBlocked, detect_block


class FakeClock:
    """Time only moves when somebody sleeps, so tests are instant and exact."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_limiter(clock: FakeClock, jitter_value: float = 1.5) -> RateLimiter:
    return RateLimiter(
        min_delay=3.0,
        jitter=3.0,
        clock=clock.clock,
        sleep=clock.sleep,
        uniform=lambda low, high: jitter_value,
    )


def test_first_load_of_a_site_does_not_wait() -> None:
    clock = FakeClock()
    assert make_limiter(clock).wait("a") == 0.0
    assert clock.sleeps == []


def test_second_load_waits_min_delay_plus_jitter() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock, jitter_value=1.5)
    limiter.wait("a")
    limiter.wait("a")
    assert clock.sleeps == [pytest.approx(4.5)]


def test_time_already_elapsed_counts_towards_the_delay() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock, jitter_value=1.0)
    limiter.wait("a")
    clock.now += 3.5  # the page took a while to process
    limiter.wait("a")
    assert clock.sleeps == [pytest.approx(0.5)]


def test_no_wait_when_enough_time_passed() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    limiter.wait("a")
    clock.now += 60
    limiter.wait("a")
    assert clock.sleeps == []


def test_sites_are_limited_independently() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    limiter.wait("a")
    limiter.wait("b")
    assert clock.sleeps == []


def test_real_jitter_stays_within_bounds() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock=clock.clock, sleep=clock.sleep)
    limiter.wait("a")
    for _ in range(20):
        limiter.wait("a")
    assert all(3.0 <= s <= 6.0 for s in clock.sleeps)


@pytest.mark.parametrize("status", [403, 429, 503])
def test_block_statuses(status: int) -> None:
    assert detect_block(status, "<html></html>") == f"HTTP {status}"


@pytest.mark.parametrize(
    "html",
    [
        '<div class="cf-turnstile" data-sitekey="x"></div>',
        '<div class="g-recaptcha"></div>',
        '<div class="h-captcha"></div>',
        "<title>Just a moment...</title>",
        '<form id="challenge-form" class="cf-challenge">',
        '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script>',
        "<title>Access to this page has been denied</title>",  # PerimeterX (aruodas.lt)
        '<div id="px-captcha-wrapper" dir="auto"></div>',
    ],
)
def test_challenge_markers(html: str) -> None:
    assert detect_block(200, html) is not None


def test_recaptcha_form_on_a_big_normal_page_is_not_a_block() -> None:
    # aruodas.lt detail pages embed a reCAPTCHA contact form in ~300 KB of real content.
    html = '<button class="g-recaptcha"></button>' + "<p>listing</p>" * 20_000
    assert detect_block(200, html) is None


def test_cloudflare_beacon_script_alone_is_not_a_block() -> None:
    # Present on every normal page of a Cloudflare-fronted site (seen on domoplius.lt).
    html = '<script>var u="/cdn-cgi/challenge-platform/scripts/jsd/main.js";</script>'
    assert detect_block(200, html) is None


def test_normal_page_is_not_a_block() -> None:
    assert detect_block(200, "<html><body>Listings</body></html>") is None
    assert detect_block(404, "<html>nothing here</html>") is None


def test_invalid_site_name_is_rejected(tmp_path) -> None:
    # The name becomes a directory under browser_dir: no path traversal.
    fetcher = BrowserFetcher(tmp_path)
    with pytest.raises(ValueError):
        fetcher.fetch("../evil", "https://example.com")


def test_site_blocked_carries_reason() -> None:
    assert SiteBlocked("HTTP 403").reason == "HTTP 403"


# ---- minimal browser environment (M5 security review) ----------------------------------------

SECRETS = {
    "APP_PASSWORD": "super-secret-password",
    "APP_USER": "admin",
    "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/1/TOKEN",
    "SOME_OTHER_TOKEN": "x",
}


def test_browser_env_has_only_what_chromium_needs() -> None:
    from app.scraping.browser import browser_env

    environ = {
        **SECRETS,
        "PATH": "/usr/bin",
        "HOME": "/app/data/home",
        "LANG": "C.UTF-8",
        "TZ": "Europe/Vilnius",
        "PLAYWRIGHT_BROWSERS_PATH": "/ms-playwright",
        "DISPLAY": ":0",
    }
    env = browser_env(":99", environ)
    assert env["DISPLAY"] == ":99"  # the solve display wins over the inherited one
    assert env["PATH"] == "/usr/bin" and env["HOME"] == "/app/data/home"
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == "/ms-playwright"
    for name in SECRETS:
        assert name not in env
    assert set(env) <= set(environ) | {"DISPLAY"}


def test_browser_env_without_display_keeps_inherited_one_only_if_listed() -> None:
    from app.scraping.browser import browser_env

    assert "DISPLAY" not in browser_env(None, {"PATH": "/bin"})
    assert browser_env(None, {"PATH": "/bin", "DISPLAY": ":0"})["DISPLAY"] == ":0"


@pytest.mark.parametrize("headed", [False, True])
def test_launch_never_inherits_the_app_environment(
    tmp_path, monkeypatch: pytest.MonkeyPatch, headed: bool
) -> None:
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    launched: dict = {}

    class FakeChromium:
        def launch_persistent_context(self, profile, **kwargs):
            launched.update(kwargs)

            class Ctx:
                def set_default_navigation_timeout(self, ms):
                    pass

            return Ctx()

    class FakePlaywright:
        chromium = FakeChromium()

    fetcher = BrowserFetcher(tmp_path)
    fetcher._playwright = FakePlaywright()
    if headed:
        fetcher._headed.add("site")
        fetcher._display = ":99"
    fetcher._context("site")
    assert "env" in launched
    assert not set(SECRETS) & set(launched["env"])
    assert not any("super-secret" in v or "TOKEN" in v for v in launched["env"].values())


# ---- headed scraping for bot-protected sites -------------------------------------------------


class _LaunchRecorder:
    """Stands in for Playwright: records every launch_persistent_context call."""

    def __init__(self) -> None:
        self.launches: list[dict] = []
        self.events: list[str] = []  # 'launch' / 'close', in order
        recorder = self

        class Ctx:
            pages: list = []

            def set_default_navigation_timeout(self, ms):
                pass

            def close(self):
                recorder.events.append("close")

            def new_page(self):
                class Page:
                    def goto(self, *a, **k):
                        pass

                return Page()

        class Chromium:
            def launch_persistent_context(self, profile, **kwargs):
                recorder.launches.append(kwargs)
                recorder.events.append("launch")
                return Ctx()

        self.chromium = Chromium()

    def stop(self) -> None:
        pass


def _fetcher(
    tmp_path, headed_sites=frozenset({"aruodas"})
) -> tuple[BrowserFetcher, _LaunchRecorder]:
    fetcher = BrowserFetcher(tmp_path, headed_sites=headed_sites)
    recorder = _LaunchRecorder()
    fetcher._playwright = recorder
    return fetcher, recorder


def test_headed_site_scrapes_headed_with_the_solve_window_args(tmp_path) -> None:
    from app.scraping.browser import WINDOW_ARGS

    fetcher, rec = _fetcher(tmp_path)
    fetcher._context("aruodas")
    launch = rec.launches[0]
    assert launch["headless"] is False
    assert launch["no_viewport"] is True
    assert launch["args"] == list(WINDOW_ARGS)  # no --app= for a scrape
    assert not any(a.startswith("--app") for a in launch["args"])
    assert "user_agent" not in launch  # identity is never overridden


def test_solve_window_uses_the_same_args_plus_app_mode(tmp_path) -> None:
    from app.scraping.browser import WINDOW_ARGS

    fetcher, rec = _fetcher(tmp_path)
    fetcher.begin_solve("aruodas", "https://example.com/x", None)
    args = rec.launches[0]["args"]
    assert rec.launches[0]["headless"] is False
    assert args[: len(WINDOW_ARGS)] == list(WINDOW_ARGS)
    assert args[len(WINDOW_ARGS) :] == ["--app=https://example.com/x"]


def test_other_sites_stay_headless(tmp_path) -> None:
    fetcher, rec = _fetcher(tmp_path)
    fetcher._context("domoplius")
    launch = rec.launches[0]
    assert launch["headless"] is True
    assert "args" not in launch and "no_viewport" not in launch


def test_headed_site_relaunches_headed_after_a_solve(tmp_path) -> None:
    fetcher, rec = _fetcher(tmp_path)
    fetcher.begin_solve("aruodas", "https://example.com/x", None)
    fetcher.end_solve("aruodas")
    fetcher._context("aruodas")
    assert [launch["headless"] for launch in rec.launches] == [False, False]
    assert not any(a.startswith("--app") for a in rec.launches[1]["args"])


def test_container_scrape_uses_its_own_xvfb_and_stops_it(tmp_path, monkeypatch) -> None:
    from app.scraping import display

    started, stopped = [], []
    monkeypatch.setattr(display, "start_scrape_display", lambda: started.append(1) or "proc")
    monkeypatch.setattr(display, "stop_scrape_display", stopped.append)
    fetcher, rec = _fetcher(tmp_path, frozenset({"aruodas", "skelbiu"}))
    fetcher.in_container = True
    fetcher._context("aruodas")
    fetcher._context("skelbiu")
    assert len(started) == 1  # one Xvfb shared by all headed scrapes
    assert rec.launches[0]["env"]["DISPLAY"] == display.SCRAPE_DISPLAY_NAME
    fetcher.close()
    assert stopped == ["proc"]


def test_container_xvfb_failure_raises_instead_of_going_headless(tmp_path, monkeypatch) -> None:
    from app.scraping import display

    def boom():
        raise RuntimeError("Xvfb did not start")

    monkeypatch.setattr(display, "start_scrape_display", boom)
    fetcher, rec = _fetcher(tmp_path)
    fetcher.in_container = True
    with pytest.raises(RuntimeError):
        fetcher._context("aruodas")
    assert rec.launches == []


def test_dev_scrape_uses_the_desktop(tmp_path) -> None:
    fetcher, rec = _fetcher(tmp_path)  # in_container False
    fetcher._context("aruodas")
    assert rec.launches[0]["headless"] is False


def test_solve_after_a_scrape_closes_it_first_and_uses_the_vnc_display(
    tmp_path, monkeypatch
) -> None:
    from app.scraping import display

    started = []
    monkeypatch.setattr(display, "start_scrape_display", lambda: started.append(1) or "proc")
    monkeypatch.setattr(display, "stop_scrape_display", lambda proc: None)
    fetcher, rec = _fetcher(tmp_path)
    fetcher.in_container = True
    fetcher._context("aruodas")  # scrape window on :98
    assert rec.launches[0]["env"]["DISPLAY"] == display.SCRAPE_DISPLAY_NAME
    started.clear()
    fetcher.begin_solve("aruodas", "https://example.com/x", display.DISPLAY_NAME)
    assert rec.events == ["launch", "close", "launch"]  # same profile never open twice
    assert rec.launches[1]["env"]["DISPLAY"] == display.DISPLAY_NAME
    assert started == []  # the solve does not start the scrape Xvfb again


def test_window_is_wide_enough_for_skelbius_desktop_site_and_fits_the_screen() -> None:
    # skelbiu.lt serves its mobile site below window.innerWidth 1280.
    from app.scraping import display
    from app.scraping.browser import WINDOW_ARGS

    size = next(a for a in WINDOW_ARGS if a.startswith("--window-size=")).split("=")[1]
    width, height = (int(n) for n in size.split(","))
    assert width - 40 >= 1280  # generous allowance for window chrome
    screen_w, screen_h, _ = (int(n) for n in display.SCREEN.split("x"))
    assert screen_w >= width and screen_h >= height


# ---- unautomated sources: plain Chromium process + CDP attach --------------------------------


class _FakeProc:
    def __init__(self, events: list, wait_raises: bool = False) -> None:
        self.events = events
        self.terminated = False
        self.killed = False
        self.exited = False  # set when Chromium "exits" by itself
        self._wait_raises = wait_raises

    def poll(self):
        return 0 if self.exited else None

    def terminate(self):
        self.terminated = True
        self.events.append("terminate")

    def kill(self):
        self.killed = True
        self.events.append("kill")

    def wait(self, timeout=None):
        if self._wait_raises and not self.killed and not self.exited:
            import subprocess

            raise subprocess.TimeoutExpired("chrome", timeout)


WS_URL = "ws://127.0.0.1:9333/devtools/browser/abc-123"
TARGETS = [
    {
        "type": "page",
        "url": "data:text/html,<title>Loading the challenge</title>",
        "title": "Loading",
    },
    {"type": "service_worker", "url": "https://example.com/sw.js", "title": ""},
]


class _CdpHarness:
    """Fake playwright (+ Popen and port wait) that records the plain-process launch."""

    def __init__(
        self,
        monkeypatch,
        *,
        port_ready: bool = True,
        connect_fails: int = 0,  # how many connect attempts fail (any truthy: all of them)
        empty_pages: bool = False,
        cdp_close: str = "ignored",  # "ignored" | "exits" | "fails"
    ):
        import app.scraping.browser as mod

        self.popen_calls: list[tuple[list, dict]] = []
        self.events: list[str] = []
        self.waited_events: list[tuple[str, float]] = []
        self.proc = _FakeProc(self.events)
        self.connected: list[str] = []
        self.connect_timeouts: list[float | None] = []
        self.first_page_waits: list[tuple[str, str | None]] = []
        self.browser_closed = 0
        self.persistent_launches = 0
        h = self

        class Page:
            def goto(self, *a, **k):
                pass

        class Ctx:
            pages = [] if empty_pages else [Page()]

            def set_default_navigation_timeout(self, ms):
                pass

            def new_page(self):
                return Page()

            def wait_for_event(self, event, timeout):
                h.waited_events.append((event, timeout))
                raise TimeoutError("no page")

            def close(self):
                pass

        class CdpSession:
            def send(self, method):
                h.events.append(method)
                if cdp_close == "fails":
                    raise RuntimeError("cdp gone")
                if cdp_close == "exits":
                    h.proc.exited = True

        class Browser:
            contexts = [Ctx()]

            def new_browser_cdp_session(self):
                return CdpSession()

            def close(self):
                h.browser_closed += 1
                h.events.append("disconnect")

        class Chromium:
            executable_path = "/fake/chrome"

            def connect_over_cdp(self, url, timeout=None):
                h.connected.append(url)
                h.connect_timeouts.append(timeout)
                if len(h.connected) <= int(connect_fails):
                    raise RuntimeError("cdp refused\n  - <ws preparing> retrieving websocket url")
                return Browser()

            def launch_persistent_context(self, *a, **k):
                h.persistent_launches += 1
                return Ctx()

        class Playwright:
            chromium = Chromium()

            def stop(self):
                pass

        def fake_popen(args, **kwargs):
            h.popen_calls.append((args, kwargs))
            return h.proc

        def fake_wait(proc, port, timeout, profile=None, log=None):
            if not port_ready:
                raise RuntimeError("browser did not open its debugging port")
            return {"webSocketDebuggerUrl": WS_URL, "Browser": "Chrome/156.0"}

        def fake_devtools_get(port, path, timeout=2.0):
            assert path == "/json/list"
            return TARGETS

        monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)
        monkeypatch.setattr(mod, "_free_port", lambda: 9333)
        monkeypatch.setattr(mod, "_wait_for_devtools", fake_wait)
        monkeypatch.setattr(mod, "_devtools_get", fake_devtools_get)

        def fake_first_page(proc, port, *, site, app_url, timeout=0):
            h.first_page_waits.append((site, app_url))
            return True

        monkeypatch.setattr(mod, "_wait_for_first_page", fake_first_page)
        self.playwright = Playwright()


def _unauto(tmp_path, harness) -> BrowserFetcher:
    fetcher = BrowserFetcher(tmp_path, unautomated_sites=frozenset({"aruodas"}))
    fetcher._playwright = harness.playwright
    return fetcher


def test_unautomated_site_starts_a_plain_chromium_and_attaches_over_cdp(
    tmp_path, monkeypatch
) -> None:
    from app.scraping.browser import WINDOW_ARGS

    monkeypatch.delenv("IN_CONTAINER", raising=False)
    h = _CdpHarness(monkeypatch)
    fetcher = _unauto(tmp_path, h)
    ctx = fetcher._context("aruodas")
    args, kwargs = h.popen_calls[0]
    assert args[0] == "/fake/chrome"
    assert f"--user-data-dir={tmp_path / 'aruodas'}" in args
    assert "--remote-debugging-port=9333" in args
    # Regression: port 0 makes Chromium set navigator.webdriver = true (verified 2026-12-04).
    assert "--remote-debugging-port=0" not in args
    assert "--remote-debugging-address=127.0.0.1" in args
    assert {"--no-first-run", "--no-default-browser-check", "--lang=lt-LT"} <= set(args)
    assert set(WINDOW_ARGS) <= set(args)
    assert "--no-sandbox" not in args
    assert not any("automation" in a for a in args)
    assert args[-1] == "about:blank"
    assert not any(a.startswith("--app") for a in args)
    assert h.connected == [WS_URL]
    assert h.connect_timeouts == [30_000.0]
    assert h.persistent_launches == 0
    assert fetcher._context("aruodas") is ctx  # cached
    assert len(h.popen_calls) == 1


def test_unautomated_popen_logs_output_to_a_file_and_uses_the_filtered_env(
    tmp_path, monkeypatch
) -> None:
    import subprocess

    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    h = _CdpHarness(monkeypatch)
    _unauto(tmp_path, h)._context("aruodas")
    _, kwargs = h.popen_calls[0]
    # Chromium's own output goes to a log next to the profile, so an early exit can be explained.
    assert kwargs["stdout"].name == str(tmp_path / "aruodas.chromium.log")
    assert kwargs["stderr"] is subprocess.STDOUT
    assert not set(SECRETS) & set(kwargs["env"])


def test_unautomated_adds_no_sandbox_only_in_the_container(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IN_CONTAINER", "1")
    h = _CdpHarness(monkeypatch)
    _unauto(tmp_path, h)._context("aruodas")
    assert "--no-sandbox" in h.popen_calls[0][0]


def test_unautomated_solve_window_opens_app_mode_on_a_placeholder(tmp_path, monkeypatch) -> None:
    import app.scraping.browser as mod

    h = _CdpHarness(monkeypatch)
    fetcher = _unauto(tmp_path, h)
    fetcher.begin_solve("aruodas", "https://example.com/x", ":99")
    args, kwargs = h.popen_calls[0]
    # A real web page as app start page is never seen by the attached Playwright, so the
    # window opens on a local placeholder and begin_solve navigates it to the blocked page.
    assert f"--app={mod.SOLVE_PLACEHOLDER_PAGE}" in args
    # The blocked page is not an argument: no argument (not even after "--app=") is a web URL.
    assert not any(a.removeprefix("--app=").startswith(("http://", "https://")) for a in args)
    assert "about:blank" not in args
    assert kwargs["env"]["DISPLAY"] == ":99"


def test_unautomated_solve_waits_for_the_app_page_then_falls_back(
    tmp_path, monkeypatch, caplog
) -> None:
    import app.scraping.browser as mod

    h = _CdpHarness(monkeypatch, empty_pages=True)
    with caplog.at_level("WARNING"):
        _unauto(tmp_path, h).begin_solve("aruodas", "https://example.com/x", None)
    # It waited for Playwright's page event (a sleep loop would never see the page appear).
    assert h.waited_events == [("page", mod.APP_PAGE_WAIT_S * 1000)]
    assert "event=solve_app_page_missing site=aruodas" in caplog.text


def test_solve_argv_differs_from_scrape_argv_only_in_the_start_page(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch)
    _unauto(tmp_path, h)._context("aruodas")
    _unauto(tmp_path, h).begin_solve("aruodas", "https://example.com/x", None)
    scrape, solve = h.popen_calls[0][0], h.popen_calls[1][0]
    assert scrape[:-1] == solve[:-1]
    assert scrape[-1] == "about:blank"
    assert solve[-1].startswith("--app=data:")


def test_close_disconnects_then_terminates_the_process(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch)
    fetcher = _unauto(tmp_path, h)
    fetcher._context("aruodas")
    fetcher.close()
    assert h.browser_closed == 1
    assert h.proc.terminated and not h.proc.killed


def test_end_solve_terminates_the_process_and_next_fetch_starts_a_new_one(
    tmp_path, monkeypatch
) -> None:
    h = _CdpHarness(monkeypatch)
    fetcher = _unauto(tmp_path, h)
    fetcher.begin_solve("aruodas", "https://example.com/x", None)
    fetcher.end_solve("aruodas")
    assert h.proc.terminated and h.browser_closed == 1
    fetcher._context("aruodas")
    assert len(h.popen_calls) == 2
    assert "--app=https://example.com/x" not in h.popen_calls[1][0]
    assert h.popen_calls[1][0][-1] == "about:blank"


def test_close_asks_chromium_to_exit_cleanly_before_terminating(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch)
    fetcher = _unauto(tmp_path, h)
    fetcher._context("aruodas")
    fetcher.close()
    assert h.events.index("Browser.close") < h.events.index("terminate")


def test_clean_exit_means_no_terminate(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch, cdp_close="exits")
    fetcher = _unauto(tmp_path, h)
    fetcher._context("aruodas")
    fetcher.close()
    assert "Browser.close" in h.events and not h.proc.terminated


def test_failing_cdp_close_still_terminates(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch, cdp_close="fails")
    fetcher = _unauto(tmp_path, h)
    fetcher._context("aruodas")
    fetcher.close()
    assert h.proc.terminated


def test_a_stuck_process_is_killed_and_close_never_raises(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch)
    h.proc = _FakeProc(h.events, wait_raises=True)
    fetcher = _unauto(tmp_path, h)
    fetcher._context("aruodas")
    fetcher.close()
    assert h.proc.terminated and h.proc.killed


def test_connect_failure_terminates_the_process(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch, connect_fails=2)
    fetcher = _unauto(tmp_path, h)
    with pytest.raises(RuntimeError, match="cdp refused"):
        fetcher._context("aruodas")
    assert h.proc.terminated
    assert "aruodas" not in fetcher._contexts and not fetcher._unautomated


def test_port_timeout_terminates_the_process_and_raises(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch, port_ready=False)
    fetcher = _unauto(tmp_path, h)
    with pytest.raises(RuntimeError, match="debugging port"):
        fetcher._context("aruodas")
    assert h.proc.terminated
    assert h.connected == []


def test_sites_not_listed_still_use_launch_persistent_context(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch)
    fetcher = _unauto(tmp_path, h)
    fetcher._context("domoplius")
    assert h.persistent_launches == 1
    assert h.popen_calls == []


def test_unautomated_sites_are_headed_even_when_not_in_headed_sites(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch)
    fetcher = BrowserFetcher(tmp_path, headed_sites=frozenset(), unautomated_sites=frozenset({"x"}))
    fetcher._playwright = h.playwright
    fetcher._context("x")
    assert h.popen_calls and h.persistent_launches == 0
    assert not any("headless" in a for a in h.popen_calls[0][0])


class _DevtoolsServer:
    """A real loopback HTTP server that answers like Chromium's DevTools endpoint."""

    def __init__(self, version: dict | None) -> None:
        import http.server
        import json
        import threading

        body = json.dumps(version or {}).encode()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_wait_for_devtools_returns_the_parsed_version_once_http_answers() -> None:
    from app.scraping.browser import _wait_for_devtools

    version = {"Browser": "Chrome/156.0", "webSocketDebuggerUrl": WS_URL}
    server = _DevtoolsServer(version)
    try:
        assert _wait_for_devtools(_FakeProc([]), server.port, 5.0) == version
    finally:
        server.close()


def test_wait_for_devtools_ignores_an_answer_without_websocket_url(monkeypatch) -> None:
    import app.scraping.browser as mod

    answers = iter([{}, {"webSocketDebuggerUrl": WS_URL}])
    monkeypatch.setattr(mod, "_devtools_get", lambda port, path, timeout=2.0: next(answers))
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    assert mod._wait_for_devtools(_FakeProc([]), 1, 5.0)["webSocketDebuggerUrl"] == WS_URL


def test_wait_for_devtools_fails_fast_when_chromium_exited() -> None:
    from app.scraping.browser import _wait_for_devtools

    proc = _FakeProc([])
    proc.exited = True
    with pytest.raises(RuntimeError, match=r"exited \(code \d+\) before opening its debugging"):
        _wait_for_devtools(proc, 1, 60.0)


def test_wait_for_devtools_times_out_when_nothing_answers(monkeypatch) -> None:
    import app.scraping.browser as mod

    def refuse(*args, **kwargs):
        raise ConnectionRefusedError

    monkeypatch.setattr(mod, "_devtools_get", refuse)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    ticks = iter(range(0, 1000))
    monkeypatch.setattr(mod.time, "monotonic", lambda: next(ticks) * 1.0)
    with pytest.raises(RuntimeError, match="did not open its debugging port within 5.0s"):
        mod._wait_for_devtools(_FakeProc([]), 41234, 5.0)


def test_devtools_requests_bypass_environment_proxies(monkeypatch) -> None:
    from app.scraping.browser import _devtools_get

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    server = _DevtoolsServer({"Browser": "x"})
    try:
        assert _devtools_get(server.port, "/json/version") == {"Browser": "x"}
    finally:
        server.close()


def _cdp_events(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "event=cdp_connect_failed" in r.getMessage()]


def test_first_connect_failure_records_evidence_and_the_retry_succeeds(
    tmp_path, monkeypatch, caplog
) -> None:
    import json

    h = _CdpHarness(monkeypatch, connect_fails=1)
    fetcher = _unauto(tmp_path, h)
    fetcher.debug_dir = tmp_path / "debug"
    with caplog.at_level("WARNING", logger="app.scraping.browser"):
        ctx = fetcher._context("aruodas")
    assert fetcher._contexts["aruodas"] is ctx
    assert len(h.popen_calls) == 2 and h.connected == [WS_URL, WS_URL]
    assert h.proc.terminated  # the failed attempt's process was stopped before the retry
    [line] = _cdp_events(caplog)
    assert "site=aruodas attempt=1 alive=True" in line
    assert "page data:text/html,<title>Loading the challenge</title>" in line
    assert "service_worker https://example.com/sw.js" in line
    assert "error=cdp refused | - <ws preparing> retrieving websocket url" in line
    folder = tmp_path / "debug" / "aruodas" / "cdp"
    [report] = folder.glob("*-cdp-connect-?.json")
    data = json.loads(report.read_text())
    assert data["port"] == 9333 and data["attempt"] == 1 and data["alive"] is True
    assert data["browser"] == "Chrome/156.0" and data["targets"] == TARGETS
    assert "cdp refused" in data["error"] and "/fake/chrome" in data["chromium_args"]
    assert report.with_suffix(".log").exists()


def test_both_connect_attempts_failing_raises_with_the_evidence(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch, connect_fails=2)
    (tmp_path / "aruodas.chromium.log").write_text("boom: gpu process crashed\n")
    fetcher = _unauto(tmp_path, h)
    fetcher.debug_dir = tmp_path / "debug"
    with pytest.raises(RuntimeError) as info:
        fetcher._context("aruodas")
    text = str(info.value)
    assert text.startswith(
        "could not attach to Chromium (2 attempts, 30 s limit each) — details debug/aruodas/cdp/"
    )
    assert "-cdp-connect-2.json" in text
    assert "open targets: page data:text/html" in text and "cdp refused" in text
    assert info.value.__cause__ is not None
    assert len(h.popen_calls) == 2 and h.connected == [WS_URL, WS_URL]
    assert h.events.count("terminate") == 2  # no process left running
    assert "aruodas" not in fetcher._contexts and not fetcher._unautomated
    assert len(list((tmp_path / "debug" / "aruodas" / "cdp").glob("*-cdp-connect-?.json"))) == 2


def test_connect_failure_without_a_writable_debug_dir_still_reports_the_error(
    tmp_path, monkeypatch
) -> None:
    h = _CdpHarness(monkeypatch, connect_fails=2)
    fetcher = _unauto(tmp_path, h)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    fetcher.debug_dir = blocker  # mkdir below a file fails
    with pytest.raises(RuntimeError, match=r"2 attempts, 30 s limit each\); open targets") as info:
        fetcher._context("aruodas")
    assert "details" not in str(info.value)


def test_post_connect_failure_also_triggers_the_retry(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch)
    calls = {"n": 0}

    class Boom(Exception):
        pass

    real = h.playwright.chromium.connect_over_cdp

    def flaky(url, timeout=None):
        browser = real(url, timeout=timeout)
        calls["n"] += 1
        if calls["n"] == 1:
            browser.contexts = []  # contexts[0] raises IndexError
        return browser

    monkeypatch.setattr(h.playwright.chromium, "connect_over_cdp", flaky)
    _unauto(tmp_path, h)._context("aruodas")
    assert len(h.popen_calls) == 2


def test_prune_handles_cdp_connect_artifacts_with_log_files(tmp_path) -> None:
    from app.scraping.browser import SNAPSHOT_KEEP, _prune_snapshots

    folder = tmp_path / "aruodas"
    folder.mkdir()
    stems = [f"20261204T1428{i:02d}000Z-cdp-connect-1" for i in range(SNAPSHOT_KEEP + 3)]
    for stem in stems:
        for suffix in (".json", ".log"):
            (folder / f"{stem}{suffix}").write_text("x")
    _prune_snapshots(folder, SNAPSHOT_KEEP)
    assert sorted({p.name.split(".")[0] for p in folder.iterdir()}) == stems[-SNAPSHOT_KEEP:]
    assert len(list(folder.iterdir())) == SNAPSHOT_KEEP * 2


def test_free_port_returns_a_usable_loopback_port() -> None:
    from app.scraping.browser import _free_port

    assert 0 < _free_port() < 65536


# ---- stale Chromium profile lock --------------------------------------------------------------

_LOCK_NAMES = ("SingletonLock", "SingletonSocket", "SingletonCookie")


def _make_lock(profile, target: str, *, symlink: bool) -> None:
    import os

    profile.mkdir(parents=True, exist_ok=True)
    for name in _LOCK_NAMES:
        path = profile / name
        if symlink:
            os.symlink(target if name == "SingletonLock" else "/nonexistent/x", path)
        else:
            path.write_text(target)


def _can_symlink(tmp_path) -> bool:
    import os

    try:
        os.symlink("x", tmp_path / "probe")
    except (OSError, NotImplementedError, AttributeError):
        return False
    (tmp_path / "probe").unlink()
    return True


def _left(profile) -> list[str]:
    import os

    return [n for n in _LOCK_NAMES if os.path.lexists(profile / n)]


def test_lock_from_another_host_is_removed(tmp_path, caplog) -> None:
    import logging

    from app.scraping.browser import _clear_stale_profile_lock

    profile = tmp_path / "aruodas"
    _make_lock(profile, "some-old-container-123", symlink=False)
    with caplog.at_level(logging.INFO):
        _clear_stale_profile_lock(profile)
    assert _left(profile) == []
    assert "event=stale_profile_lock_removed site=aruodas" in caplog.text
    assert "holder=some-old-container-123" in caplog.text


def test_symlink_lock_from_another_host_is_removed_without_touching_target(tmp_path) -> None:
    from app.scraping.browser import _clear_stale_profile_lock

    if not _can_symlink(tmp_path):
        pytest.skip("symlinks unavailable")
    profile = tmp_path / "aruodas"
    _make_lock(profile, "old-host-1", symlink=True)
    _clear_stale_profile_lock(profile)
    assert _left(profile) == []


def test_lock_of_dead_pid_on_this_host_is_removed(tmp_path, monkeypatch) -> None:
    import socket

    import app.scraping.browser as mod

    monkeypatch.setattr(mod, "_pid_running", lambda pid: False)
    profile = tmp_path / "aruodas"
    _make_lock(profile, f"{socket.gethostname()}-4242", symlink=False)
    mod._clear_stale_profile_lock(profile)
    assert _left(profile) == []


def test_lock_of_a_live_pid_on_this_host_is_kept(tmp_path, monkeypatch) -> None:
    import socket

    import app.scraping.browser as mod

    monkeypatch.setattr(mod, "_pid_running", lambda pid: True)
    profile = tmp_path / "aruodas"
    _make_lock(profile, f"{socket.gethostname()}-4242", symlink=False)
    mod._clear_stale_profile_lock(profile)
    assert _left(profile) == list(_LOCK_NAMES)


@pytest.mark.parametrize("target", ["garbage", "host-notanumber", ""])
def test_unparseable_lock_is_removed(tmp_path, target) -> None:
    from app.scraping.browser import _clear_stale_profile_lock

    profile = tmp_path / "aruodas"
    _make_lock(profile, target, symlink=False)
    _clear_stale_profile_lock(profile)
    assert _left(profile) == []


def test_profile_without_lock_is_left_alone(tmp_path) -> None:
    from app.scraping.browser import _clear_stale_profile_lock

    profile = tmp_path / "aruodas"
    profile.mkdir()
    (profile / "Cookies").write_text("x")
    _clear_stale_profile_lock(profile)
    _clear_stale_profile_lock(tmp_path / "missing")  # no directory: no crash
    assert (profile / "Cookies").exists()


def test_unautomated_launch_clears_a_stale_lock_first(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch)
    _make_lock(tmp_path / "aruodas", "old-host-1", symlink=False)
    _unauto(tmp_path, h)._context("aruodas")
    assert _left(tmp_path / "aruodas") == []
    assert h.popen_calls


def test_persistent_launch_clears_a_stale_lock_first(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch)
    _make_lock(tmp_path / "other", "old-host-1", symlink=False)
    fetcher = BrowserFetcher(tmp_path)
    fetcher._playwright = h.playwright
    fetcher._context("other")
    assert h.persistent_launches == 1
    assert _left(tmp_path / "other") == []


def test_fail_fast_message_names_the_lock_and_the_fix() -> None:
    from app.scraping.browser import _wait_for_devtools

    class Dead:
        def poll(self):
            return 1

    with pytest.raises(RuntimeError, match=r"profile locked by another Chromium.*Singleton\*"):
        _wait_for_devtools(Dead(), 9, 1.0, profile=Path("/p/aruodas"))


def test_early_exit_error_quotes_what_chromium_printed(tmp_path) -> None:
    from app.scraping.browser import _wait_for_devtools

    log = tmp_path / "aruodas.chromium.log"
    log.write_text("line one\nERROR: Missing X server or $DISPLAY\n")
    proc = _FakeProc([])
    proc.exited = True
    with pytest.raises(RuntimeError, match=r"Chromium said: .*Missing X server"):
        _wait_for_devtools(proc, 1, 60.0, tmp_path / "aruodas", log)


# ---- settling a page that navigates by itself (PerimeterX reloads, client-side redirects) ------
#
# FakePage plays a scripted site: `docs` are the documents the main frame goes through, in order
# (the first one is what goto loads). Each content() call takes the next word of `reads`:
#   "ok"         -> returns the current document's HTML
#   "navigating" -> the site starts its next navigation and content() fails like Playwright does;
#                   the navigation completes during the following wait_for_timeout.
# `redirect_on_wait` lists the wait_for_timeout calls (0-based) during which the site performs a
# complete client-side navigation (e.g. location.href = ... in a load handler).

NAVIGATING = (
    "Page.content: Unable to retrieve content because the page is navigating and changing the "
    "content."
)


class FakePlaywrightError(Exception):
    pass


class FakeTimeout(Exception):
    pass


FakeTimeout.__name__ = "TimeoutError"  # how browser.py recognises Playwright's TimeoutError


class _Frame:
    url = "about:blank"


class _Request:
    def __init__(self, url: str, frame: _Frame) -> None:
        self.url = url
        self.frame = frame

    def is_navigation_request(self) -> bool:
        return True


class _Response:
    def __init__(self, request: _Request, status: int) -> None:
        self.request = request
        self.frame = request.frame
        self.url = request.url
        self.status = status


class FakePage:
    def __init__(
        self,
        clock: FakeClock,
        docs: list[tuple[str, int, str]],
        reads: list[str],
        redirect_on_wait: tuple[int, ...] = (),
        goto_error: str | None = None,
        screenshot_fails: bool = False,
    ) -> None:
        self.clock = clock
        self.docs = docs
        self.reads = list(reads)
        self.redirect_on_wait = redirect_on_wait
        self.goto_error = goto_error
        self.screenshot_fails = screenshot_fails
        self.main_frame = _Frame()
        self.listeners: dict[str, list] = {}
        self.doc = -1  # index of the committed document
        self.pending: tuple[_Request, int] | None = None
        self.waits = 0
        self.content_calls = 0

    # -- the Playwright surface browser.py uses
    def on(self, event: str, handler) -> None:
        self.listeners.setdefault(event, []).append(handler)

    def remove_listener(self, event: str, handler) -> None:
        self.listeners[event].remove(handler)

    @property
    def url(self) -> str:
        return self.main_frame.url

    def goto(self, url: str, wait_until: str = "load"):
        response = self._navigate()
        if self.goto_error:
            self._start_next()
            raise FakePlaywrightError(self.goto_error)
        return response

    def wait_for_load_state(self, state: str = "load", timeout: float | None = None) -> None:
        assert timeout is None or timeout > 0  # 0 would mean "no timeout" in Playwright

    def wait_for_timeout(self, ms: float) -> None:
        self.clock.now += ms / 1000
        if self.pending:
            self._finish_pending()
        if self.waits in self.redirect_on_wait:
            self._navigate()
        self.waits += 1

    def content(self) -> str:
        self.content_calls += 1
        word = self.reads.pop(0) if self.reads else "navigating"
        if word == "navigating":
            self._start_next()
            raise FakePlaywrightError(NAVIGATING)
        if word != "ok":
            raise FakePlaywrightError(word)
        return self.docs[self.doc][2]

    def evaluate(self, script: str):
        assert "navigator.userAgent" in script and "navigator.webdriver" in script
        return {"userAgent": "FakeChrome/1", "webdriver": False}

    def screenshot(self, path: str, timeout: float) -> None:
        if self.screenshot_fails:
            raise FakePlaywrightError("screenshot failed")
        Path(path).write_bytes(b"png")

    # -- scripted site behaviour
    def _emit(self, event: str, arg) -> None:
        for handler in list(self.listeners.get(event, [])):
            handler(arg)

    def _next_doc(self) -> int:
        # Past the end of `docs` the last document reloads itself (a page that never settles).
        return min(self.doc + 1, len(self.docs) - 1)

    def _start_next(self) -> None:
        index = self._next_doc()
        request = _Request(self.docs[index][0], self.main_frame)
        self.pending = (request, index)
        self._emit("request", request)

    def _finish_pending(self) -> _Response:
        request, index = self.pending
        self.pending = None
        response = _Response(request, self.docs[index][1])
        self._emit("response", response)
        self.doc = index
        self.main_frame.url = request.url
        self._emit("framenavigated", self.main_frame)
        return response

    def _navigate(self) -> _Response:
        self._start_next()
        return self._finish_pending()


class _PageCtx:
    def __init__(self, page: FakePage) -> None:
        self.pages = [page]

    def close(self) -> None:
        pass


LISTINGS = "<html><head><title>Listings</title></head><body>listing</body></html>"
CHALLENGE = "<html><title>Checking</title><body>please wait</body></html>"


def _settle_fetcher(tmp_path, page: FakePage, clock: FakeClock) -> BrowserFetcher:
    fetcher = BrowserFetcher(
        tmp_path / "browser", limiter=RateLimiter(min_delay=0, jitter=0, sleep=lambda s: None)
    )
    fetcher._clock = clock.clock
    fetcher._contexts["aruodas"] = _PageCtx(page)
    return fetcher


def _snapshots(tmp_path, suffix: str) -> list[Path]:
    return sorted((tmp_path / "debug" / "aruodas").glob(f"*{suffix}"))


def test_fetch_retries_the_read_when_the_page_is_navigating(tmp_path) -> None:
    # The production failure: the 403 challenge page redirected while we read it.
    clock = FakeClock()
    docs = [("https://x.lt/a", 403, CHALLENGE), ("https://x.lt/b", 200, LISTINGS)]
    page = FakePage(clock, docs, reads=["navigating", "ok"])
    got = _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/a")
    assert got.html == LISTINGS
    assert got.url == "https://x.lt/b"
    assert got.status == 200  # the final document's status, not the first 403


def test_a_client_side_redirect_during_the_quiet_wait_is_followed(tmp_path) -> None:
    clock = FakeClock()
    docs = [("https://x.lt/a", 403, CHALLENGE), ("https://x.lt/b", 200, LISTINGS)]
    page = FakePage(clock, docs, reads=["ok", "ok"], redirect_on_wait=(0,))
    got = _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/a")
    assert (got.status, got.url, got.html) == (200, "https://x.lt/b", LISTINGS)


def test_a_redirect_to_a_block_page_is_judged_by_the_final_status(tmp_path) -> None:
    clock = FakeClock()
    docs = [("https://x.lt/a", 200, LISTINGS), ("https://x.lt/denied", 403, CHALLENGE)]
    page = FakePage(clock, docs, reads=["ok"], redirect_on_wait=(0,))
    with pytest.raises(SiteBlocked) as info:
        _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/a")
    assert info.value.reason.startswith("HTTP 403")
    assert info.value.url == "https://x.lt/denied"
    assert "snapshot debug/aruodas/" in info.value.reason
    assert len(_snapshots(tmp_path, ".html")) == 1


def test_goto_interrupted_by_the_sites_own_redirect_is_recovered(tmp_path) -> None:
    clock = FakeClock()
    docs = [("https://x.lt/a", 302, ""), ("https://x.lt/b", 200, LISTINGS)]
    interrupted = 'Page.goto: Navigation to "https://x.lt/a" is interrupted by another navigation'
    page = FakePage(clock, docs, reads=["ok"], goto_error=interrupted)
    got = _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/a")
    assert (got.status, got.html) == (200, LISTINGS)


def test_a_page_that_never_settles_fails_clearly_with_a_snapshot(tmp_path) -> None:
    from app.scraping.browser import SETTLE_MAX_ATTEMPTS, FetchError

    clock = FakeClock()
    docs = [("https://x.lt/a", 200, CHALLENGE), ("https://x.lt/b", 200, CHALLENGE)]
    page = FakePage(clock, docs, reads=[])  # every read hits a new navigation
    with pytest.raises(FetchError) as info:
        _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/a")
    message = str(info.value)
    assert message.startswith("page kept navigating for ")
    assert "navigations: " in message and "/b" in message
    assert "snapshot debug/aruodas/" in message and message.endswith("-navigating.html")
    assert "Unable to retrieve content" not in message  # not the raw Playwright text
    assert len(message) <= 300  # run_sources.error keeps 300 characters
    assert page.content_calls <= 10  # bounded attempts
    [sidecar] = _snapshots(tmp_path, ".json")
    import json

    meta = json.loads(sidecar.read_text())
    assert meta["requested_url"] == "https://x.lt/a"
    assert meta["outcome"] == "not_settled"
    assert meta["exception_type"] == "FakePlaywrightError"
    assert meta["user_agent"] == "FakeChrome/1" and meta["webdriver"] is False
    assert [e["event"] for e in meta["navigation_events"]][:3] == [
        "request",
        "response",
        "committed",
    ]
    assert all("t" in e for e in meta["navigation_events"])
    assert meta["navigations"] >= SETTLE_MAX_ATTEMPTS  # the count, not the event list
    assert meta["navigation_chain"].endswith("? /b")
    assert _snapshots(tmp_path, ".png")


def test_never_settling_on_a_403_is_a_block_so_a_human_can_solve_it(tmp_path) -> None:
    clock = FakeClock()
    docs = [("https://x.lt/a", 403, CHALLENGE)]  # the challenge page keeps reloading itself
    page = FakePage(clock, docs, reads=[])
    with pytest.raises(SiteBlocked) as info:
        _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/a")
    assert info.value.reason.startswith("HTTP 403, page kept navigating for ")
    assert info.value.url == "https://x.lt/a"


def test_other_page_errors_are_not_retried_and_keep_their_cause(tmp_path) -> None:
    from app.scraping.browser import FetchError

    clock = FakeClock()
    page = FakePage(clock, [("https://x.lt/a", 200, LISTINGS)], reads=["Target page closed\nlog"])
    with pytest.raises(FetchError) as info:
        _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/a")
    import json

    [sidecar] = _snapshots(tmp_path, ".json")
    events = [e["event"] for e in json.loads(sidecar.read_text())["navigation_events"]]
    assert "read_retry" not in events  # (the 2nd content() call is the snapshot's own read)
    assert str(info.value).startswith("FakePlaywrightError: Target page closed — snapshot debug/")
    assert isinstance(info.value.__cause__, FakePlaywrightError)


def test_a_failing_snapshot_never_masks_the_original_error(tmp_path) -> None:
    clock = FakeClock()
    (tmp_path / "debug").write_text("a file where the folder should be")  # mkdir will fail
    page = FakePage(clock, [("https://x.lt/a", 403, CHALLENGE)], reads=["ok"])
    with pytest.raises(SiteBlocked) as info:
        _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/a")
    assert info.value.reason == "HTTP 403"


def test_a_failing_screenshot_still_writes_html_and_sidecar(tmp_path) -> None:
    clock = FakeClock()
    page = FakePage(
        clock, [("https://x.lt/a", 403, CHALLENGE)], reads=["ok"], screenshot_fails=True
    )
    with pytest.raises(SiteBlocked):
        _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/a")
    [html] = _snapshots(tmp_path, ".html")
    assert html.read_text() == CHALLENGE
    assert _snapshots(tmp_path, ".json") and not _snapshots(tmp_path, ".png")


def test_snapshots_keep_only_the_newest_per_site(tmp_path) -> None:
    from app.scraping.browser import SNAPSHOT_KEEP, _prune_snapshots

    folder = tmp_path / "debug" / "aruodas"
    folder.mkdir(parents=True)
    stems = [f"20261204T1428{i:02d}000Z-http-403" for i in range(SNAPSHOT_KEEP + 5)]
    for stem in stems:
        for suffix in (".html", ".json", ".png"):
            (folder / f"{stem}{suffix}").write_text("x")
    _prune_snapshots(folder, SNAPSHOT_KEEP)
    left = sorted({p.name.split(".")[0] for p in folder.iterdir()})
    assert left == stems[-SNAPSHOT_KEEP:]
    assert len(list(folder.iterdir())) == SNAPSHOT_KEEP * 3


def test_fetch_logs_one_structured_line(tmp_path, caplog) -> None:
    clock = FakeClock()
    docs = [("https://x.lt/a", 403, CHALLENGE), ("https://x.lt/b", 200, LISTINGS)]
    page = FakePage(clock, docs, reads=["navigating", "ok"])
    with caplog.at_level("INFO", logger="app.scraping.browser"):
        _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/a")
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("event=fetch ")]
    for part in (
        "site=aruodas",
        "url=https://x.lt/a",
        "final_url=https://x.lt/b",
        "status_first=403",
        "status_final=200",
        "navigations=2",
        "settle_s=",
        f"html_len={len(LISTINGS)}",
        "title='Listings'",
        "block=None",
        "outcome=ok",
    ):
        assert part in line
    assert not _snapshots(tmp_path, ".html")  # a good page leaves no snapshot


def test_html_title_is_extracted_and_truncated() -> None:
    from app.scraping.browser import _html_title

    assert _html_title("<html><TITLE lang='lt'> Skelbimai \n</TITLE>") == "Skelbimai"
    assert _html_title("<p>no title</p>") == ""
    assert len(_html_title("<title>" + "x" * 500 + "</title>")) <= 80


def test_solve_check_survives_a_page_that_is_still_redirecting(tmp_path) -> None:
    clock = FakeClock()
    docs = [("https://x.lt/a", 403, CHALLENGE), ("https://x.lt/b", 200, LISTINGS)]
    page = FakePage(clock, docs, reads=["navigating", "ok"])
    page._navigate()  # the human solved on document a
    fetcher = _settle_fetcher(tmp_path, page, clock)
    assert fetcher.solve_check("aruodas") is None


def test_solve_check_judges_the_document_it_ended_on(tmp_path) -> None:
    clock = FakeClock()
    docs = [("https://x.lt/a", 200, LISTINGS), ("https://x.lt/denied", 403, CHALLENGE)]
    page = FakePage(clock, docs, reads=["ok"], redirect_on_wait=(0,))
    page._navigate()
    page.waits = 0
    reason = _settle_fetcher(tmp_path, page, clock).solve_check("aruodas")
    assert reason is not None and reason.startswith("HTTP 403")


def test_solve_check_reports_a_page_that_never_settles(tmp_path) -> None:
    clock = FakeClock()
    page = FakePage(clock, [("https://x.lt/a", 200, CHALLENGE)], reads=[])
    page._navigate()
    reason = _settle_fetcher(tmp_path, page, clock).solve_check("aruodas")
    assert reason is not None and reason.startswith("page kept navigating")


def test_navigation_chain_collapses_a_reload_loop() -> None:
    from app.scraping.browser import _NavLog

    clock = FakeClock()
    page = FakePage(clock, [("https://x.lt/a", 403, ""), ("https://x.lt/b", 200, "")], reads=[])
    with _NavLog(page, clock.clock) as nav:
        for _ in range(5):
            page._navigate()  # a, then b four times (b reloads itself)
        page._start_next()  # one more, still without a response
    assert nav.chain() == "403 /a -> 200 /b x4 -> ? /b"
    assert nav.requests == 6 and nav.in_flight
    assert page.listeners == {k: [] for k in page.listeners}  # listeners detached on exit


def test_http_error_message_keeps_the_snapshot_path_within_300_chars(tmp_path) -> None:
    from app.scraping.browser import FetchError

    clock = FakeClock()
    url = "https://x.lt/" + "very-long-path/" * 30 + "?q=" + "x" * 200
    page = FakePage(clock, [(url, 500, LISTINGS)], reads=["ok"])
    with pytest.raises(FetchError) as info:
        _settle_fetcher(tmp_path, page, clock).fetch("aruodas", url)
    stored = f"FetchError: {info.value}"[:300]  # what runner._short_error keeps
    assert stored.startswith("FetchError: HTTP 500 for /very-long-path/")
    assert stored.endswith("-http-500.html")
    [html] = _snapshots(tmp_path, ".html")
    assert html.name in stored


@pytest.mark.parametrize("status", [404, 410])
def test_a_delisted_page_is_logged_but_not_snapshotted(tmp_path, caplog, status) -> None:
    from app.scraping.browser import FetchError

    clock = FakeClock()
    page = FakePage(clock, [("https://x.lt/gone", status, LISTINGS)], reads=["ok"])
    with caplog.at_level("INFO", logger="app.scraping.browser"):
        with pytest.raises(FetchError, match=f"HTTP {status} for /gone$") as info:
            _settle_fetcher(tmp_path, page, clock).fetch("aruodas", "https://x.lt/gone")
    assert info.value.status == status  # the link check judges 404/410 from this
    assert f"status_final={status}" in caplog.text and "outcome=http_error" in caplog.text
    assert not (tmp_path / "debug").exists()


def test_first_page_wait_is_called_before_attaching_with_the_launch_mode(
    tmp_path, monkeypatch
) -> None:
    h = _CdpHarness(monkeypatch)
    _unauto(tmp_path, h)._context("aruodas")
    assert h.first_page_waits == [("aruodas", None)]
    _unauto(tmp_path, h).begin_solve("aruodas", "https://example.com/x", None)
    assert h.first_page_waits[1][1].startswith("data:text/html")


def test_a_failing_evidence_step_still_stops_the_process(tmp_path, monkeypatch) -> None:
    import app.scraping.browser as mod

    h = _CdpHarness(monkeypatch, connect_fails=2)

    def interrupted(port, path, timeout=2.0):
        raise KeyboardInterrupt

    monkeypatch.setattr(mod, "_devtools_get", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _unauto(tmp_path, h)._context("aruodas")
    assert h.proc.terminated
    assert len(h.popen_calls) == 1  # no retry after an interrupt


# ---- waiting for the first window to commit before attaching ----------------------------------


def _first_page_wait(monkeypatch, answers, *, app_url, proc=None, timeout=10.0):
    import app.scraping.browser as mod

    seq = iter(answers)
    calls = []

    def fake_get(port, path, timeout=2.0):
        calls.append(path)
        answer = next(seq)
        if isinstance(answer, Exception):
            raise answer
        return answer

    clock = {"t": 0.0}
    monkeypatch.setattr(mod, "_devtools_get", fake_get)
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(mod.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    ok = mod._wait_for_first_page(
        proc or _FakeProc([]), 9, site="aruodas", app_url=app_url, timeout=timeout
    )
    return ok, calls


def test_first_page_wait_for_the_solve_window_needs_the_placeholder_title(monkeypatch) -> None:
    import app.scraping.browser as mod

    uncommitted = [{"type": "page", "url": "", "title": ""}]
    committed = [{"type": "page", "url": "data:...", "title": mod.SOLVE_PLACEHOLDER_TITLE}]
    ok, calls = _first_page_wait(
        monkeypatch,
        [[], uncommitted, ConnectionResetError(), committed],
        app_url=mod.SOLVE_PLACEHOLDER_PAGE,
    )
    assert ok and len(calls) == 4 and set(calls) == {"/json/list"}


def test_first_page_wait_for_a_scrape_window_needs_about_blank(monkeypatch) -> None:
    other = [{"type": "service_worker", "url": "about:blank", "title": ""}]
    ready = [{"type": "page", "url": "about:blank", "title": ""}]
    ok, calls = _first_page_wait(monkeypatch, [other, ready], app_url=None)
    assert ok and len(calls) == 2


def test_first_page_wait_expiry_logs_targets_and_returns_false(monkeypatch, caplog) -> None:
    stuck = [{"type": "page", "url": "", "title": ""}]
    with caplog.at_level("WARNING", logger="app.scraping.browser"):
        ok, calls = _first_page_wait(monkeypatch, [stuck] * 1000, app_url=None, timeout=1.0)
    assert not ok and len(calls) > 2
    assert "event=first_page_wait_expired site=aruodas targets=page" in caplog.text


def test_first_page_wait_stops_when_chromium_exited(monkeypatch) -> None:
    proc = _FakeProc([])
    proc.exited = True
    ok, calls = _first_page_wait(monkeypatch, [], app_url=None, proc=proc)
    assert not ok and calls == []


def test_close_site_stops_only_that_sites_browser(tmp_path, monkeypatch) -> None:
    h = _CdpHarness(monkeypatch)
    fetcher = _unauto(tmp_path, h)
    fetcher._context("aruodas")
    fetcher.close_site("aruodas")
    assert h.proc.terminated and "aruodas" not in fetcher._contexts
    fetcher.close_site("never-opened")  # no error
    fetcher._context("aruodas")  # reopened on demand
    assert len(h.popen_calls) == 2


# ---- parse-failure snapshots -----------------------------------------------------------------


def test_save_parse_failure_writes_html_and_json_sidecar(tmp_path) -> None:
    import json

    fetcher = BrowserFetcher(tmp_path / "browser")
    rel = fetcher.save_parse_failure(
        "aruodas", "https://www.aruodas.lt/x", "<html><title>Hi</title></html>",
        "ValueError: no results list", "neringa", final_url="https://www.aruodas.lt/y",
    )  # fmt: skip
    assert rel.startswith("debug/aruodas/") and rel.endswith("-parse-error.html")
    html_file = tmp_path / rel
    assert html_file.read_text(encoding="utf-8") == "<html><title>Hi</title></html>"
    meta = json.loads(html_file.with_suffix(".json").read_text(encoding="utf-8"))
    assert meta["site"] == "aruodas" and meta["region"] == "neringa"
    assert meta["page_url"] == "https://www.aruodas.lt/x" and meta["final_url"].endswith("/y")
    assert meta["error"] == "ValueError: no results list" and meta["saved_at"]


def test_save_parse_failure_prunes_old_snapshots(tmp_path, monkeypatch) -> None:
    from app.scraping import browser

    monkeypatch.setattr(browser, "SNAPSHOT_KEEP", 2)
    stamps = iter(f"20261204T00000000{n}Z" for n in range(4))  # same-millisecond names collide
    monkeypatch.setattr(browser, "_utc_stamp", lambda: next(stamps))
    fetcher = BrowserFetcher(tmp_path / "browser")
    for _ in range(4):
        fetcher.save_parse_failure("rinka", "u", "<p>x</p>", "e")
    assert len(list((tmp_path / "debug" / "rinka").glob("*.html"))) == 2


def test_save_parse_failure_never_raises_on_an_unwritable_folder(tmp_path) -> None:
    fetcher = BrowserFetcher(tmp_path / "browser")
    (tmp_path / "debug").write_text("a file where the folder should be")
    assert fetcher.save_parse_failure("rinka", "u", "<p>x</p>", "e") == ""
