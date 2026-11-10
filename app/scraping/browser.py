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
from collections.abc import Callable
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
    "g-recaptcha",
    "h-captcha",
    "just a moment...",
    "attention required! | cloudflare",
)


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


_SITE_NAME = re.compile(r"^[a-z0-9_-]+$")


class BrowserFetcher:
    """Loads pages in a per-site persistent Chromium context."""

    def __init__(
        self,
        browser_dir: Path,
        *,
        headless: bool = True,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.browser_dir = browser_dir
        self.headless = headless
        self.limiter = limiter or RateLimiter()
        self._playwright: Any = None
        self._contexts: dict[str, Any] = {}
        # Sites currently reopened headed for a manual CAPTCHA solve, and the X display they use
        # (None = the desktop, i.e. local dev).
        self._headed: set[str] = set()
        self._display: str | None = None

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
        headed = site in self._headed
        options: dict[str, Any] = {}
        if headed:
            # A human works in this window: natural size, not Playwright's fixed viewport.
            options["no_viewport"] = True
            options["args"] = ["--window-position=0,0", "--window-size=1280,900"]
            if self._display:
                options["env"] = {**os.environ, "DISPLAY": self._display}
        ctx = self._playwright.chromium.launch_persistent_context(
            str(profile),
            headless=self.headless and not headed,
            chromium_sandbox=os.environ.get("IN_CONTAINER") != "1",
            locale="lt-LT",
            **options,
        )
        ctx.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
        self._contexts[site] = ctx
        return ctx

    def fetch(self, site: str, url: str) -> FetchedPage:
        """Load one page. Raises SiteBlocked on a block; other errors propagate."""
        self.limiter.wait(site)
        ctx = self._context(site)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        logger.info("fetch site=%s url=%s", site, url)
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
        ctx = self._context(site)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded")
        except Exception as exc:  # noqa: BLE001 - the window is still useful (user can navigate)
            logger.warning("event=solve_goto_failed site=%s error=%s", site, type(exc).__name__)

    def solve_check(self, site: str) -> str | None:
        """Block reason if the headed page still shows a challenge, else None."""
        ctx = self._contexts.get(site)
        if ctx is None or not ctx.pages:
            return "browser window is gone"
        page = ctx.pages[0]
        page.wait_for_timeout(1000)  # let a just-solved challenge finish redirecting
        return detect_block(200, page.content())

    def end_solve(self, site: str) -> None:
        """Close the headed window; the next fetch opens a headless context again."""
        self._close_context(site)
        self._headed.discard(site)
        self._display = None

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
        if self._playwright is not None:
            self._playwright.stop()
            self._playwright = None
