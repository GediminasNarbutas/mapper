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


class _CdpHarness:
    """Fake playwright (+ Popen and port wait) that records the plain-process launch."""

    def __init__(
        self,
        monkeypatch,
        *,
        port_ready: bool = True,
        connect_fails: bool = False,
        empty_pages: bool = False,
        cdp_close: str = "ignored",  # "ignored" | "exits" | "fails"
    ):
        import app.scraping.browser as mod

        self.popen_calls: list[tuple[list, dict]] = []
        self.events: list[str] = []
        self.waited_events: list[tuple[str, float]] = []
        self.proc = _FakeProc(self.events)
        self.connected: list[str] = []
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

            def connect_over_cdp(self, url):
                h.connected.append(url)
                if connect_fails:
                    raise RuntimeError("cdp refused")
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

        monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)
        monkeypatch.setattr(mod, "_free_port", lambda: 9333)
        monkeypatch.setattr(mod, "_wait_for_debug_port", fake_wait)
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
    assert h.connected == ["http://127.0.0.1:9333"]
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
    assert not any("example.com" in a for a in args)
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
    h = _CdpHarness(monkeypatch, connect_fails=True)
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


def test_wait_for_debug_port_returns_once_the_port_accepts_connections() -> None:
    import socket

    from app.scraping.browser import _wait_for_debug_port

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        _wait_for_debug_port(_FakeProc([]), server.getsockname()[1], 5.0)  # no exception


def test_wait_for_debug_port_fails_fast_when_chromium_exited() -> None:
    from app.scraping.browser import _wait_for_debug_port

    proc = _FakeProc([])
    proc.exited = True
    with pytest.raises(RuntimeError, match=r"exited \(code \d+\) before opening its debugging"):
        _wait_for_debug_port(proc, 1, 60.0)


def test_wait_for_debug_port_times_out_when_nothing_listens(monkeypatch) -> None:
    import app.scraping.browser as mod

    def refuse(*args, **kwargs):
        raise ConnectionRefusedError

    monkeypatch.setattr(mod.socket, "create_connection", refuse)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    ticks = iter(range(0, 1000))
    monkeypatch.setattr(mod.time, "monotonic", lambda: next(ticks) * 1.0)
    with pytest.raises(RuntimeError, match="within"):
        mod._wait_for_debug_port(_FakeProc([]), 41234, 5.0)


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
    from app.scraping.browser import _wait_for_debug_port

    class Dead:
        def poll(self):
            return 1

    with pytest.raises(RuntimeError, match=r"profile locked by another Chromium.*Singleton\*"):
        _wait_for_debug_port(Dead(), 9, 1.0, profile=Path("/p/aruodas"))


def test_early_exit_error_quotes_what_chromium_printed(tmp_path) -> None:
    from app.scraping.browser import _wait_for_debug_port

    log = tmp_path / "aruodas.chromium.log"
    log.write_text("line one\nERROR: Missing X server or $DISPLAY\n")
    proc = _FakeProc([])
    proc.exited = True
    with pytest.raises(RuntimeError, match=r"Chromium said: .*Missing X server"):
        _wait_for_debug_port(proc, 1, 60.0, tmp_path / "aruodas", log)
