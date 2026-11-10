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
