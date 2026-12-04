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
import socket
import subprocess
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

CDP_START_TIMEOUT_S = 15.0
CDP_STOP_TIMEOUT_S = 10.0
APP_PAGE_WAIT_S = 10.0
SOLVE_PLACEHOLDER_PAGE = "data:text/html,<title>Loading the challenge</title>"


def _free_port() -> int:
    """A currently unused TCP port on 127.0.0.1 (bind to port 0 and let the OS choose)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


_PROFILE_LOCK_FILES = ("SingletonLock", "SingletonSocket", "SingletonCookie")


def _pid_running(pid: int) -> bool:
    """Is `pid` a live process? POSIX only: on Windows os.kill would TERMINATE the process, and
    Chromium does not use SingletonLock there, so we never get here."""
    if os.name != "posix":
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    # A container restart keeps its hostname but reuses small pids (e.g. our own app), so a live
    # pid only holds the lock if it really is a Chromium process.
    try:
        name = Path(f"/proc/{pid}/comm").read_text().strip().lower()
    except OSError:
        return True  # no /proc to ask: assume the lock holder is real
    return "chrom" in name


def _clear_stale_profile_lock(profile: Path) -> None:
    """Remove Chromium's leftover profile lock before launching.

    Chromium locks a profile with a SingletonLock symlink whose target is "<hostname>-<pid>".
    A killed Chromium, or a previous container (new hostname on every rebuild), leaves it behind
    and the next Chromium then exits at once, believing the profile is in use. The lock is stale
    when it names another host, a dead pid, or cannot be parsed. A lock held by a live process
    on this host is left alone. Best effort: never raises."""
    lock = profile / "SingletonLock"
    try:
        try:
            holder = os.readlink(lock)
        except OSError:
            if not lock.is_file():  # no lock (or no profile yet)
                return
            holder = lock.read_text(errors="replace").strip()  # plain file: Windows / tests
        host, _, pid_text = holder.rpartition("-")
        if host == socket.gethostname() and pid_text.isdigit() and _pid_running(int(pid_text)):
            return
        for name in _PROFILE_LOCK_FILES:
            (profile / name).unlink(missing_ok=True)  # unlinks the symlink, not its target
        logger.info("event=stale_profile_lock_removed site=%s holder=%s", profile.name, holder)
    except OSError as exc:
        logger.warning("event=profile_lock_check_failed site=%s error=%s", profile.name, exc)


def _chromium_log_path(profile: Path) -> Path:
    """Where the unautomated Chromium's own stdout/stderr go: next to the profile (not inside,
    so it survives lock cleanup), overwritten at every launch. Read when Chromium dies early."""
    return profile.parent / f"{profile.name}.chromium.log"


def _log_tail(path: Path | None, max_chars: int = 400) -> str:
    """The last lines Chromium printed, on one line, or "" when there is no log."""
    if path is None:
        return ""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return ""
    return " | ".join(line.strip() for line in text.strip().splitlines()[-5:])[-max_chars:]


def _wait_for_debug_port(
    proc: Any, port: int, timeout: float, profile: Path | None = None, log: Path | None = None
) -> None:
    """Wait until Chromium accepts connections on 127.0.0.1:`port`. Fails fast if the process
    already exited (e.g. the profile is locked by another Chromium, which takes over the
    launch), and raises RuntimeError after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = _log_tail(log)
            raise RuntimeError(
                f"Chromium exited (code {proc.poll()}) before opening its debugging port "
                "(profile locked by another Chromium? if none is running, delete "
                f"{profile or '<profile>'}/Singleton*)"
                + (f". Chromium said: {tail}" if tail else "")
            )
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"browser did not open its debugging port within {timeout}s")


def _stop_unautomated(proc: Any, browser: Any) -> None:
    """End the Chromium process: ask it to exit cleanly first (so a just-solved clearance cookie
    is flushed to the profile), then disconnect, then terminate/kill if it lingers.
    Best effort, never raises."""
    if browser is not None:
        try:
            browser.new_browser_cdp_session().send("Browser.close")
        except Exception:  # noqa: BLE001 - Chromium may drop the connection before replying
            logger.debug("Browser.close over CDP raised", exc_info=True)
        try:
            proc.wait(timeout=CDP_STOP_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - fall through to terminate
            logger.warning("event=browser_clean_exit_timeout")
    try:
        if browser is not None:
            browser.close()
    except Exception:  # noqa: BLE001 - closing is best effort, nothing to recover
        logger.warning("disconnecting from browser failed", exc_info=True)
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=CDP_STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=CDP_STOP_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - nothing more we can do about a stuck process
        logger.warning("stopping browser process failed", exc_info=True)


def _launch_unautomated(
    playwright: Any, profile: Path, *, display: str | None, app_url: str | None
) -> tuple[Any, Any, Any]:
    """Start the Playwright Chromium as a PLAIN process (no --enable-automation & co, so
    navigator.webdriver is false) and attach over CDP. Returns (process, browser, context).
    The debugging port listens on 127.0.0.1 only. No process is left behind on any error."""
    # We pick the port ourselves. NOT --remote-debugging-port=0: that makes Chromium set
    # navigator.webdriver = true (verified 2026-12-04 on Chromium 156), an explicit number does not.
    # (Chromium writes no DevToolsActivePort file for an explicit port, so we probe the socket.)
    port = _free_port()
    args = [
        playwright.chromium.executable_path,
        f"--user-data-dir={profile}",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--no-first-run",
        "--no-default-browser-check",
        "--lang=lt-LT",
        *WINDOW_ARGS,
    ]
    if os.environ.get("IN_CONTAINER") == "1":  # same reasoning as chromium_sandbox below
        args.append("--no-sandbox")
    if app_url:
        args.append(f"--app={app_url}")
    else:
        # A real start URL would leave contexts[0].pages empty right after connecting.
        args.append("about:blank")
    _clear_stale_profile_lock(profile)
    log = _chromium_log_path(profile)
    with log.open("wb") as log_file:  # the child keeps its own copy of the file handle
        proc = subprocess.Popen(  # noqa: S603 - fixed argv from our own Chromium binary
            args,
            env=browser_env(display),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
    browser = None
    try:
        _wait_for_debug_port(proc, port, CDP_START_TIMEOUT_S, profile, log)
        browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        ctx = browser.contexts[0]
        if app_url and not ctx.pages:
            # The app window may attach a moment after connecting. Wait for Playwright's "page"
            # event: a plain sleep would never see it (the sync API only processes events
            # inside its own calls).
            try:
                ctx.wait_for_event("page", timeout=APP_PAGE_WAIT_S * 1000)
            except Exception:  # noqa: BLE001 - begin_solve falls back to new_page
                logger.debug("no app page event", exc_info=True)
            if not ctx.pages:
                logger.warning("event=solve_app_page_missing site=%s", profile.name)
        ctx.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
    except BaseException:
        _stop_unautomated(proc, browser)
        raise
    return proc, browser, ctx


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
        unautomated_sites: frozenset[str] = frozenset(),
    ) -> None:
        self.browser_dir = browser_dir
        self.headless = headless
        # Sites that are ALWAYS scraped headed (bot-protected ones), so the browser identity
        # (user agent, GPU) matches the solve window. In the container that needs an X display.
        self.headed_sites = headed_sites
        self.in_container = in_container
        # Sites started as a plain Chromium process and attached to over CDP (no automation
        # flags). They are always headed. site -> (process, Browser) while open.
        self.unautomated_sites = unautomated_sites
        self._unautomated: dict[str, tuple[Any, Any]] = {}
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
        unautomated = site in self.unautomated_sites
        headed = solving or unautomated or site in self.headed_sites
        options: dict[str, Any] = {}
        display: str | None = None
        app_url: str | None = None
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
                app_url = self._solve_url
                args.append(f"--app={app_url}")
            options["args"] = args
            display = self._display if solving else self._scrape_display()
        mode = "unautomated" if unautomated else "headed" if headed else "headless"
        logger.info("event=browser_launch site=%s mode=%s display=%s", site, mode, display)
        if unautomated:
            # The attached Playwright never sees an app window that starts on a real web page
            # (verified 2026-12-04), so the solve window opens on a local placeholder page and
            # begin_solve then navigates it to the blocked page.
            proc, browser, ctx = _launch_unautomated(
                self._playwright,
                profile,
                display=display,
                app_url=SOLVE_PLACEHOLDER_PAGE if app_url else None,
            )
            self._unautomated[site] = (proc, browser)
            self._contexts[site] = ctx
            return ctx
        _clear_stale_profile_lock(profile)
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
        external = self._unautomated.pop(site, None)
        if external is not None:
            _stop_unautomated(*external)
        elif ctx is not None:
            try:
                ctx.close()
            except Exception:  # noqa: BLE001 - closing is best effort, nothing to recover
                logger.warning("closing browser context failed", exc_info=True)

    def close(self) -> None:
        for site, ctx in self._contexts.items():
            if site in self._unautomated:
                continue  # stopped below: disconnect + end the process
            try:
                ctx.close()
            except Exception:  # noqa: BLE001 - closing is best effort, nothing to recover
                logger.warning("closing browser context failed", exc_info=True)
        self._contexts.clear()
        for external in self._unautomated.values():
            _stop_unautomated(*external)
        self._unautomated.clear()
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
