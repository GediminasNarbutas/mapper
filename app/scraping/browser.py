"""Page fetching with Playwright (sync API), rate limiting and block detection.

Threading: Playwright's sync API must be used from ONE plain thread that has no asyncio loop.
A scrape run therefore lives in its own worker thread (see runner.py / api/runs.py) and creates
its BrowserFetcher there. Never call this from a FastAPI `async def` route or the event loop.

One persistent Chromium context per site (`<browser_dir>/<site>/`) keeps cookies and anything
a human solved in a CAPTCHA between runs. Only one page per site is loaded at a time.
"""

import logging
import os
import random
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MIN_DELAY_S = 3.0
JITTER_S = 3.0
NAVIGATION_TIMEOUT_MS = 45_000

BLOCK_STATUSES = {403, 429, 503}
# Markers of an interactive challenge page. The bare string "challenge-platform" is NOT here:
# Cloudflare's passive beacon script (/cdn-cgi/challenge-platform/scripts/jsd/main.js) is on
# every normal page of a Cloudflare-fronted site. "orchestrate/chl_page" is the challenge app.
BLOCK_MARKERS = (
    "cf-challenge",
    "cf-chl-",
    "orchestrate/chl_page",
    "challenges.cloudflare.com",
    "cf-turnstile",
    "just a moment...",
    "attention required! | cloudflare",
    # PerimeterX "press and hold" (aruodas.lt): the denied page's title and its challenge wrapper.
    "access to this page has been denied",
    "px-captcha-wrapper",
)
# Form widgets that ALSO sit on normal full pages (aruodas.lt detail pages embed a reCAPTCHA
# contact form). They only mean "challenge" on a small interstitial page, never on a big one.
WEAK_BLOCK_MARKERS = ("g-recaptcha", "h-captcha")
WEAK_MARKER_MAX_HTML = 100_000


# Environment variables Chromium may inherit. Everything else is dropped: Chromium loads hostile
# pages, and a compromised renderer or a hijacked headed window (file:///proc/self/environ) must
# never find APP_PASSWORD or DISCORD_WEBHOOK_URL there. Upper-case; matched case-insensitively.
BROWSER_ENV_ALLOWED = frozenset(
    {
        "PATH", "HOME", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR",
        "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS",
        "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
        "XDG_DATA_HOME", "PLAYWRIGHT_BROWSERS_PATH",
        # Windows (local dev)
        "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA",
        "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMSPEC",
        "PATHEXT", "ALLUSERSPROFILE", "HOMEDRIVE", "HOMEPATH", "USERNAME", "COMPUTERNAME",
        "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
    }
)  # fmt: skip


def browser_env(display: str | None, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The explicit environment for Chromium: an allow-listed copy of `environ` (default
    os.environ), with DISPLAY forced to `display` when a virtual display is in use."""
    source = os.environ if environ is None else environ
    env = {k: v for k, v in source.items() if k.upper() in BROWSER_ENV_ALLOWED}
    if display:
        env["DISPLAY"] = display
    return env


class SiteBlocked(Exception):
    """The site refused us or asked for a human (challenge/CAPTCHA). Not a code bug."""

    def __init__(self, reason: str, url: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.url = url  # the page that blocked us; the CAPTCHA flow reopens it for a human


@dataclass
class FetchedPage:
    url: str  # final URL after redirects
    status: int
    html: str


def detect_block(status: int, html: str) -> str | None:
    """Reason string if the response looks like a block, else None. Pure, so it is easy to test."""
    if status in BLOCK_STATUSES:
        return f"HTTP {status}"
    lowered = html.lower()
    for marker in BLOCK_MARKERS:
        if marker in lowered:
            return f"challenge marker {marker!r}"
    if len(html) < WEAK_MARKER_MAX_HTML:
        for marker in WEAK_BLOCK_MARKERS:
            if marker in lowered:
                return f"challenge marker {marker!r}"
    return None


class RateLimiter:
    """Blocks until at least MIN_DELAY_S + random jitter passed since the site's last page load.

    Clock, sleep and jitter source are injectable so tests run instantly and deterministically.
    """

    def __init__(
        self,
        min_delay: float = MIN_DELAY_S,
        jitter: float = JITTER_S,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        uniform: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self.min_delay = min_delay
        self.jitter = jitter
        self._clock = clock
        self._sleep = sleep
        self._uniform = uniform
        self._last: dict[str, float] = {}

    def wait(self, site: str) -> float:
        """Sleep as needed before loading a page of `site`. Returns the seconds slept."""
        slept = 0.0
        last = self._last.get(site)
        if last is not None:
            wanted = self.min_delay + self._uniform(0.0, self.jitter)
            slept = max(0.0, wanted - (self._clock() - last))
            if slept > 0:
                self._sleep(slept)
        self._last[site] = self._clock()
        return slept


# Window options shared by the CAPTCHA solve window and headed scrapes. Keep them in ONE place:
# a clearance cookie is tied to the browser identity, so the two must never drift apart.
# The window must be wider than 1280 CSS px INSIDE: skelbiu.lt serves its mobile site when
# window.innerWidth < 1280, and borders/scrollbar eat ~14 px of the window width.
# (Must fit in display.SCREEN.)
WINDOW_ARGS = ("--window-position=0,0", "--window-size=1440,960")

_SITE_NAME = re.compile(r"^[a-z0-9_-]+$")


class BrowserFetcher:
    """Loads pages in a per-site persistent Chromium context."""

    def __init__(
        self,
        browser_dir: Path,
        *,
        headless: bool = True,
        limiter: RateLimiter | None = None,
        headed_sites: frozenset[str] = frozenset(),
        in_container: bool = False,
    ) -> None:
        self.browser_dir = browser_dir
        self.headless = headless
        # Sites that are ALWAYS scraped headed (bot-protected ones), so the browser identity
        # (user agent, GPU) matches the solve window. In the container that needs an X display.
        self.headed_sites = headed_sites
        self.in_container = in_container
        self._scrape_xvfb: Any = None
        self.limiter = limiter or RateLimiter()
        self._playwright: Any = None
        self._contexts: dict[str, Any] = {}
        # Sites currently reopened headed for a manual CAPTCHA solve, and the X display they use
        # (None = the desktop, i.e. local dev).
        self._headed: set[str] = set()
        self._display: str | None = None
        self._solve_url: str | None = None  # the page the headed window is opened on

    def _context(self, site: str) -> Any:
        if site in self._contexts:
            return self._contexts[site]
        if not _SITE_NAME.match(site):  # the name becomes a directory name
            raise ValueError(f"invalid site name {site!r}")
        # Imported lazily so offline unit tests never need a browser installed.
        from playwright.sync_api import sync_playwright

        if self._playwright is None:
            self._playwright = sync_playwright().start()
        profile = self.browser_dir / site
        profile.mkdir(parents=True, exist_ok=True)
        # Chromium's own sandbox needs user namespaces, which the hardened container
        # (cap_drop ALL, non-root uid) does not have. The container itself is the sandbox
        # there (Dockerfile sets IN_CONTAINER=1); on a dev machine keep Chromium's sandbox on.
        solving = site in self._headed
        headed = solving or site in self.headed_sites
        options: dict[str, Any] = {}
        display: str | None = None
        if headed:
            # A human works in the solve window: natural size, not Playwright's fixed viewport.
            # The scrape window uses the very same options so the identity does not change.
            options["no_viewport"] = True
            args = list(WINDOW_ARGS)
            # App mode (solve only): no address bar or tabs, so the human cannot be steered (or
            # tempted) into typing or opening other URLs; they only solve the challenge.
            if (
                solving
                and self._solve_url
                and self._solve_url.split(":", 1)[0] in ("http", "https", "data")
            ):
                args.append(f"--app={self._solve_url}")
            options["args"] = args
            display = self._display if solving else self._scrape_display()
        logger.info(
            "event=browser_launch site=%s mode=%s display=%s",
            site,
            "headed" if headed else "headless",
            display,
        )
        ctx = self._playwright.chromium.launch_persistent_context(
            str(profile),
            headless=self.headless and not headed,
            chromium_sandbox=os.environ.get("IN_CONTAINER") != "1",
            locale="lt-LT",
            env=browser_env(display),
            **options,
        )
        ctx.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
        self._contexts[site] = ctx
        return ctx

    def _scrape_display(self) -> str | None:
        """X display for a headed scrape: a private Xvfb in the container (started once, stopped
        in close()), the desktop (None) in dev. A failed start raises, never goes headless."""
        if not self.in_container:
            return None
        from app.scraping import display

        if self._scrape_xvfb is None:
            self._scrape_xvfb = display.start_scrape_display()
        return display.SCRAPE_DISPLAY_NAME

    def fetch(self, site: str, url: str) -> FetchedPage:
        """Load one page. Raises SiteBlocked on a block; other errors propagate."""
        self.limiter.wait(site)
        ctx = self._context(site)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        logger.info("fetch site=%r url=%s", site, url)
        response = page.goto(url, wait_until="domcontentloaded")
        # Give client-side redirects / challenge scripts a moment before reading the DOM.
        page.wait_for_timeout(1000)
        status = response.status if response is not None else 0
        html = page.content()
        reason = detect_block(status, html)
        if reason:
            raise SiteBlocked(reason, url=page.url)
        if status >= 400:
            raise RuntimeError(f"HTTP {status} for {url}")
        return FetchedPage(url=page.url, status=status, html=html)

    # ---- manual CAPTCHA solve (M5) ---------------------------------------------------------

    def begin_solve(self, site: str, url: str, display: str | None) -> None:
        """Reopen `site` headed on the SAME profile directory (so whatever the human solves lands
        in the cookies later headless runs use) and show them the blocked page."""
        self._close_context(site)
        self._headed.add(site)
        self._display = display
        self._solve_url = url
        ctx = self._context(site)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded")
        except Exception as exc:  # noqa: BLE001 - the window is still useful (user can navigate)
            logger.warning("event=solve_goto_failed site=%r error=%s", site, type(exc).__name__)

    def solve_check(self, site: str) -> str | None:
        """Block reason if the headed page still shows a challenge, else None."""
        ctx = self._contexts.get(site)
        if ctx is None or not ctx.pages:
            return "browser window is gone"
        page = ctx.pages[0]
        page.wait_for_timeout(1000)  # let a just-solved challenge finish redirecting
        return detect_block(200, page.content())

    def end_solve(self, site: str) -> None:
        """Close the solve window. The next fetch reopens the profile the normal way: headed for
        `headed_sites` (same identity as the solve), headless for every other site."""
        self._close_context(site)
        self._headed.discard(site)
        self._display = None
        self._solve_url = None

    def _close_context(self, site: str) -> None:
        ctx = self._contexts.pop(site, None)
        if ctx is not None:
            try:
                ctx.close()
            except Exception:  # noqa: BLE001 - closing is best effort, nothing to recover
                logger.warning("closing browser context failed", exc_info=True)

    def close(self) -> None:
        for ctx in self._contexts.values():
            try:
                ctx.close()
            except Exception:  # noqa: BLE001 - closing is best effort, nothing to recover
                logger.warning("closing browser context failed", exc_info=True)
        self._contexts.clear()
        if self._scrape_xvfb is not None:
            from app.scraping import display

            try:
                display.stop_scrape_display(self._scrape_xvfb)
            except Exception:  # noqa: BLE001 - cleanup is best effort
                logger.warning("event=scrape_display_stop_failed", exc_info=True)
            self._scrape_xvfb = None
        if self._playwright is not None:
            self._playwright.stop()
            self._playwright = None
