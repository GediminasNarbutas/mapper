"""Page fetching with Playwright (sync API), rate limiting and block detection.

Threading: Playwright's sync API must be used from ONE plain thread that has no asyncio loop.
A scrape run therefore lives in its own worker thread (see runner.py / api/runs.py) and creates
its BrowserFetcher there. Never call this from a FastAPI `async def` route or the event loop.

One persistent Chromium context per site (`<browser_dir>/<site>/`) keeps cookies and anything
a human solved in a CAPTCHA between runs. Only one page per site is loaded at a time.
"""

import json
import logging
import os
import random
import re
import shutil
import socket
import subprocess
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

MIN_DELAY_S = 3.0
JITTER_S = 3.0
NAVIGATION_TIMEOUT_MS = 45_000

# Settling: after goto a page may still navigate by itself (PerimeterX reloads its challenge page
# once the sensor passed, sites do client-side redirects). Reading the DOM while that happens
# makes Playwright raise "page is navigating". We wait until the main frame stays put, within
# this many seconds and read attempts in total, measured after goto returned.
SETTLE_BUDGET_S = 15.0
SETTLE_MAX_ATTEMPTS = 8
# Quiet time after "load" before reading: client-side redirects usually start within it.
SETTLE_QUIET_MS = 1000
# A slow tracker can delay "load" for long; past this the DOM is read anyway (it is complete
# enough: domcontentloaded already fired).
SETTLE_LOAD_WAIT_MS = 10_000
NAV_POLL_MS = 250  # how often to look whether an in-flight navigation has committed
# Error texts of Playwright that mean "the document changed under us": retry, not a failure.
NAVIGATION_RACE_MARKERS = (
    "is navigating",
    "execution context was destroyed",
    "interrupted by another navigation",
    "cannot find context with specified id",
)

# Debug snapshots of blocked/failed pages: <data>/debug/<site>/, newest SNAPSHOT_KEEP per site.
SNAPSHOT_KEEP = 20
ROUTINE_HTTP_ERRORS = frozenset({404, 410})  # a delisted listing: no snapshot
SNAPSHOT_SCREENSHOT_TIMEOUT_MS = 5000
TITLE_MAX = 80
# What a snapshot records about the browser identity (navigator.webdriver must be false for the
# unautomated sources; true means the automation flags leaked in).
BROWSER_IDENTITY_JS = "({userAgent: navigator.userAgent, webdriver: navigator.webdriver})"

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


class FetchError(RuntimeError):
    """A page could not be read (HTTP error, never settled, browser error). The message is short
    (it lands in run_sources.error) and names the debug snapshot, which has the details.
    `status` is the HTTP status when the failure was one (the link check reads 404/410 from it)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class _NotSettled(Exception):
    """Internal: the page kept navigating past SETTLE_BUDGET_S / SETTLE_MAX_ATTEMPTS."""

    def __init__(self, elapsed: float, attempts: int, last_error: BaseException | None) -> None:
        super().__init__(f"not settled after {elapsed:.1f} s / {attempts} attempts")
        self.elapsed = elapsed
        self.attempts = attempts
        self.last_error = last_error


_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _html_title(html: str) -> str:
    """The page's <title>, whitespace collapsed, at most TITLE_MAX characters ("" if none).
    Read from the HTML we already have: page.title() would fail during a navigation too."""
    match = _TITLE_RE.search(html)
    return " ".join(match.group(1).split())[:TITLE_MAX] if match else ""


def _first_line(exc: BaseException, limit: int = 150) -> str:
    """Playwright errors carry a multi-line call log; the first line says what happened."""
    text = str(exc).strip()
    return (text.splitlines()[0] if text else "")[:limit]


def _is_navigation_race(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in NAVIGATION_RACE_MARKERS)


def _is_timeout(exc: BaseException) -> bool:
    # playwright.sync_api.TimeoutError is not a subclass of the builtin one; match the name so
    # this module needs no Playwright import (offline unit tests).
    return isinstance(exc, TimeoutError) or type(exc).__name__ == "TimeoutError"


def _short_url(url: str, limit: int = 50) -> str:
    """Host-less path for messages (all hops are usually on one site); full URLs are in the
    snapshot sidecar."""
    parts = urlsplit(url)
    return (parts.path or "/")[:limit] if parts.scheme in ("http", "https") else url[:limit]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "unknown"


def _utc_stamp() -> str:
    """Sortable, fixed-width UTC time with milliseconds, e.g. 20261204T142821123Z."""
    now = datetime.now(UTC)
    return now.strftime("%Y%m%dT%H%M%S") + f"{now.microsecond // 1000:03d}Z"


def _safe(read: Callable[[], Any]) -> Any:
    """`read()`, or None if it raises (page details for debugging, best effort)."""
    try:
        return read()
    except Exception:  # noqa: BLE001 - e.g. evaluate during a navigation
        return None


def _snap_note(snapshot: str) -> str:
    return f" — snapshot {snapshot}" if snapshot else ""


def _prune_snapshots(folder: Path, keep: int) -> None:
    """Keep the newest `keep` snapshots (a snapshot = files sharing a stem: .html/.json/.png).
    Stems start with a sortable timestamp, so name order is age order."""
    stems = sorted({p.name.split(".", 1)[0] for p in folder.iterdir() if p.is_file()})
    for stem in stems[:-keep] if keep > 0 else stems:
        for path in folder.glob(f"{stem}.*"):
            path.unlink(missing_ok=True)


class _NavLog:
    """Main-frame document navigations of one page, recorded from Playwright events while a
    fetch runs. (The sync API delivers events only inside its own calls such as goto, wait_*
    and content, which is exactly when we look.) Timestamps are seconds since the log started."""

    def __init__(self, page: Any, clock: Callable[[], float]) -> None:
        self._page = page
        self._clock = clock
        self._start = clock()
        self.events: list[dict[str, Any]] = []
        self.requests = 0  # navigation requests of the main frame, the goto's own included
        self._pending: list[Any] = []  # navigation requests still waiting for their response
        self._handlers = {
            "request": self._on_request,
            "response": self._on_response,
            "requestfailed": self._on_failed,
            "framenavigated": self._on_navigated,
        }

    def __enter__(self) -> "_NavLog":
        for event, handler in self._handlers.items():
            self._page.on(event, handler)
        return self

    def __exit__(self, *exc: object) -> None:
        for event, handler in self._handlers.items():
            try:
                self._page.remove_listener(event, handler)
            except Exception:  # noqa: BLE001 - the page may be gone; nothing to detach then
                logger.debug("removing %s listener failed", event, exc_info=True)

    @property
    def in_flight(self) -> bool:
        return bool(self._pending)

    def note(self, event: str, detail: str) -> None:
        self._add(event, detail=detail)

    def _add(self, event: str, url: str = "", **extra: Any) -> None:
        self.events.append({"t": round(self._clock() - self._start, 3), "event": event,
                            "url": url, **extra})  # fmt: skip

    def _main_document(self, request: Any) -> bool:
        try:  # request.frame raises for service-worker requests
            return bool(request.is_navigation_request()) and request.frame == self._page.main_frame
        except Exception:  # noqa: BLE001 - not a main-frame document then
            return False

    def _on_request(self, request: Any) -> None:
        if self._main_document(request):
            self.requests += 1
            self._pending.append(request)
            self._add("request", request.url)

    def _on_response(self, response: Any) -> None:
        request = response.request
        if self._main_document(request):
            self._drop(request)
            self._add("response", response.url, status=response.status)

    def _on_failed(self, request: Any) -> None:
        if self._main_document(request):
            self._drop(request)
            self._add("failed", request.url, error=str(getattr(request, "failure", "")))

    def _on_navigated(self, frame: Any) -> None:
        if frame == self._page.main_frame:
            self._add("committed", frame.url)

    def _drop(self, request: Any) -> None:
        self._pending = [r for r in self._pending if r is not request]

    def statuses(self) -> list[int]:
        return [e["status"] for e in self.events if e["event"] == "response"]

    def chain(self, max_chars: int = 120) -> str:
        """Document hops for an error message, newest last: "403 /a -> 200 /b x3 -> ? /c"
        ("? " = no response yet; "xN" = the same hop N times in a row, e.g. a reload loop)."""
        raw: list[str] = []
        for e in self.events:
            if e["event"] == "request":
                raw.append(f"? {_short_url(e['url'])}")
            elif e["event"] == "response" and raw:
                raw[-1] = f"{e['status']} {_short_url(e['url'])}"
        counted: list[list[Any]] = []  # [hop, times]
        for hop in raw:
            if counted and counted[-1][0] == hop:
                counted[-1][1] += 1
            else:
                counted.append([hop, 1])
        hops = [hop if times == 1 else f"{hop} x{times}" for hop, times in counted]
        text = " -> ".join(hops)
        while len(text) > max_chars and len(hops) > 1:
            hops.pop(0)
            text = "... -> " + " -> ".join(hops)
        return text[-max_chars:]


def _settle_and_read(page: Any, nav: _NavLog, clock: Callable[[], float]) -> str:
    """Wait until the main frame stops navigating, then return its HTML.

    Per attempt: wait for any in-flight navigation to get its response, wait for "load", give
    client-side redirects SETTLE_QUIET_MS to start, read. If a navigation started meanwhile, or
    Playwright says the page is navigating, try again. Raises _NotSettled when the budget or the
    attempts run out; any other error propagates unchanged."""
    start = clock()
    last_error: BaseException | None = None

    def remaining_ms() -> float:
        return (SETTLE_BUDGET_S - (clock() - start)) * 1000

    attempt = 0
    while attempt < SETTLE_MAX_ATTEMPTS and remaining_ms() > 0:
        attempt += 1
        try:
            while nav.in_flight and remaining_ms() > 0:
                page.wait_for_timeout(min(NAV_POLL_MS, remaining_ms()))
            seen = nav.requests
            try:
                # Never 0: Playwright reads timeout=0 as "wait forever".
                load_ms = max(1.0, min(SETTLE_LOAD_WAIT_MS, remaining_ms()))
                page.wait_for_load_state("load", timeout=load_ms)
            except Exception as exc:
                if not _is_timeout(exc):
                    raise
                nav.note("load_timeout", f"no load event within {load_ms:.0f} ms")
            page.wait_for_timeout(SETTLE_QUIET_MS)
            if nav.requests != seen or nav.in_flight:
                continue  # the site navigated again: wait for the new document
            html = page.content()
            if nav.requests != seen:
                continue  # navigated while we read: that HTML belongs to a dying document
            return html
        except Exception as exc:
            if not _is_navigation_race(exc):
                raise
            last_error = exc
            nav.note("read_retry", _first_line(exc))
    raise _NotSettled(clock() - start, attempt, last_error)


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
# Attaching normally takes well under a second; past this the attempt is abandoned and the
# whole launch retried (CDP_CONNECT_ATTEMPTS attempts in total).
CDP_CONNECT_TIMEOUT_S = 30.0
CDP_CONNECT_ATTEMPTS = 2
APP_PAGE_WAIT_S = 10.0
SOLVE_PLACEHOLDER_TITLE = "Loading the challenge"
SOLVE_PLACEHOLDER_PAGE = f"data:text/html,<title>{SOLVE_PLACEHOLDER_TITLE}</title>"
# How long to wait for the first window to commit its document before attaching (see
# _wait_for_first_page).
FIRST_PAGE_WAIT_S = 10.0
FIRST_PAGE_POLL_S = 0.05
CDP_DEBUG_SUBDIR = "cdp"  # debug/<site>/cdp/: kept apart so page snapshots never prune it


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


# Chromium's DevTools HTTP endpoint is plain loopback HTTP; an environment proxy must never see it.
_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
DEVTOOLS_REQUEST_TIMEOUT_S = 2.0
DEVTOOLS_POLL_S = 0.2


def _devtools_get(port: int, path: str, timeout: float = DEVTOOLS_REQUEST_TIMEOUT_S) -> Any:
    """GET http://127.0.0.1:<port><path> (a DevTools HTTP endpoint) and parse the JSON answer.
    Plain HTTP on purpose: it works without CDP, so it also tells us what a wedged browser has."""
    with _LOOPBACK_OPENER.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
        return json.loads(response.read())


def _wait_for_devtools(
    proc: Any, port: int, timeout: float, profile: Path | None = None, log: Path | None = None
) -> dict[str, Any]:
    """Wait until Chromium answers GET /json/version on 127.0.0.1:`port` and return the parsed
    answer (`webSocketDebuggerUrl`, `Browser`, ...). Fails fast if the process already exited
    (e.g. the profile is locked by another Chromium, which takes over the launch), and raises
    RuntimeError after `timeout` seconds.

    An HTTP answer, not a bare TCP connect: connecting to a free ephemeral port can succeed by
    TCP self-connect on Linux without any server there."""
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
            version = _devtools_get(port, "/json/version")
            if isinstance(version, dict) and version.get("webSocketDebuggerUrl"):
                return version
        except Exception as exc:  # noqa: BLE001 - not listening yet / half-started: keep polling
            logger.debug("devtools not ready on port %d: %s", port, exc)
        time.sleep(DEVTOOLS_POLL_S)
    raise RuntimeError(f"browser did not open its debugging port within {timeout}s")


def _wait_for_first_page(
    proc: Any, port: int, *, site: str, app_url: str | None, timeout: float = FIRST_PAGE_WAIT_S
) -> bool:
    """Wait until Chromium's first window has COMMITTED its start document, before Playwright
    attaches. Returns False (after logging `event=first_page_wait_expired`) on expiry; the caller
    attaches anyway and the connect timeout + retry stay the safety net.

    Why: if Playwright attaches while the --app window is still committing its first navigation,
    Page.getFrameTree reports the main frame with url "" and the Page.frameNavigated of that
    commit is never delivered, so Playwright's page initialisation waits forever (seen in 3 of
    80 container launches with connect_over_cdp hanging; none of the successful attachments
    had an empty url). Committed = the solve window shows the placeholder's title, a normal
    scrape window is a page at about:blank. Plain HTTP (/json/list), so no CDP is involved."""
    deadline = time.monotonic() + timeout
    targets: Any = None
    while True:
        if proc.poll() is not None:
            return False  # the exit is reported by the connect step with the log tail
        try:
            targets = _devtools_get(port, "/json/list")
        except Exception as exc:  # noqa: BLE001 - keep polling until the deadline
            logger.debug("devtools target list failed: %s", exc)
        else:
            for target in targets if isinstance(targets, list) else []:
                if not isinstance(target, dict) or target.get("type") != "page":
                    continue
                if app_url:
                    committed = target.get("title") == SOLVE_PLACEHOLDER_TITLE
                else:
                    committed = target.get("url") == "about:blank"
                if committed:
                    return True
        if time.monotonic() >= deadline:
            break
        time.sleep(FIRST_PAGE_POLL_S)
    logger.warning(
        "event=first_page_wait_expired site=%s targets=%s", site, _summarise_targets(targets)
    )
    return False


def _one_line(text: str, max_chars: int) -> str:
    """All non-empty lines of `text` joined with " | ", capped (for log lines and UI errors)."""
    return " | ".join(line.strip() for line in text.splitlines() if line.strip())[:max_chars]


def _summarise_targets(targets: Any) -> str:
    """`type url title` per open target of /json/list, shortened; "none" when empty."""
    if not isinstance(targets, list):
        return "unavailable"
    entries = [
        f"{t.get('type', '?')} {str(t.get('url', ''))[:60]} {str(t.get('title', ''))[:40]}".strip()
        for t in targets
        if isinstance(t, dict)
    ]
    return "; ".join(entries) or "none"


def _record_cdp_failure(
    *,
    site: str,
    attempt: int,
    port: int,
    proc: Any,
    version: dict[str, Any],
    args: list[str],
    log: Path,
    debug_dir: Path | None,
    error: BaseException,
) -> tuple[str, str]:
    """Gather evidence about a failed CDP attach WITHOUT using CDP (the attach is what hung):
    the open targets over plain HTTP, whether Chromium is alive, its log. Writes one
    `event=cdp_connect_failed` log line and, if `debug_dir` is set, <debug_dir>/<site>/cdp/
    <UTC stamp>-cdp-connect-<attempt>.json + .log. Best effort, never raises.
    Returns (targets summary, artifact path relative to the data dir or "")."""
    try:
        targets_raw: Any = _devtools_get(port, "/json/list")
    except Exception as exc:  # noqa: BLE001 - a wedged browser may not answer either
        targets_raw = None
        logger.debug("devtools target list failed: %s", exc)
    targets = _summarise_targets(targets_raw)
    exit_code = proc.poll()
    alive = exit_code is None
    message = _one_line(str(error) or type(error).__name__, 2000)
    logger.warning(
        "event=cdp_connect_failed site=%s attempt=%d alive=%s targets=%s error=%s",
        site,
        attempt,
        alive,
        targets,
        message,
    )
    artifact = ""
    if debug_dir is not None:
        try:
            folder = debug_dir / site / CDP_DEBUG_SUBDIR
            folder.mkdir(parents=True, exist_ok=True)
            # The attempt number keeps the two attempts of one launch apart even when they fall
            # into the same millisecond.
            stem = f"{_utc_stamp()}-cdp-connect-{attempt}"
            report = {
                "port": port,
                "attempt": attempt,
                "browser": version.get("Browser"),
                "targets": targets_raw if isinstance(targets_raw, list) else None,
                "alive": alive,
                "exit_code": exit_code,
                "error": message,
                "error_type": type(error).__name__,
                "chromium_args": args,
            }
            (folder / f"{stem}.json").write_text(
                json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            try:
                shutil.copyfile(log, folder / f"{stem}.log")
            except OSError:
                logger.debug("no chromium log to copy", exc_info=True)
            _prune_snapshots(folder, SNAPSHOT_KEEP)
            artifact = f"{debug_dir.name}/{site}/{CDP_DEBUG_SUBDIR}/{stem}.json"
        except Exception:  # noqa: BLE001 - evidence must never mask the real error
            logger.warning("event=cdp_debug_artifact_failed site=%s", site, exc_info=True)
    return targets, artifact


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
    playwright: Any,
    profile: Path,
    *,
    display: str | None,
    app_url: str | None,
    debug_dir: Path | None = None,
) -> tuple[Any, Any, Any]:
    """Start the Playwright Chromium as a PLAIN process (no --enable-automation & co, so
    navigator.webdriver is false) and attach over CDP. Returns (process, browser, context).
    The debugging port listens on 127.0.0.1 only. No process is left behind on any error.

    If the attach fails (observed in production: connect_over_cdp hanging until Playwright's
    180 s default although /json/version answered) the evidence is recorded (see
    _record_cdp_failure), the process is stopped and the whole launch is retried once."""
    last_error: BaseException | None = None
    last_targets = ""
    last_artifact = ""
    last_log = ""
    for attempt in range(1, CDP_CONNECT_ATTEMPTS + 1):
        # We pick the port ourselves. NOT --remote-debugging-port=0: that makes Chromium set
        # navigator.webdriver = true (verified 2026-12-04 on Chromium 156), an explicit number
        # does not. (Chromium writes no DevToolsActivePort file for an explicit port.)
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
        version: dict[str, Any] = {}
        try:
            version = _wait_for_devtools(proc, port, CDP_START_TIMEOUT_S, profile, log)
            _wait_for_first_page(proc, port, site=profile.name, app_url=app_url)
            # The websocket URL from /json/version, and an explicit timeout instead of
            # Playwright's 180 s default.
            browser = playwright.chromium.connect_over_cdp(
                version["webSocketDebuggerUrl"], timeout=CDP_CONNECT_TIMEOUT_S * 1000
            )
            ctx = browser.contexts[0]
            if app_url and not ctx.pages:
                # The app window may attach a moment after connecting. Wait for Playwright's
                # "page" event: a plain sleep would never see it (the sync API only processes
                # events inside its own calls).
                try:
                    ctx.wait_for_event("page", timeout=APP_PAGE_WAIT_S * 1000)
                except Exception:  # noqa: BLE001 - begin_solve falls back to new_page
                    logger.debug("no app page event", exc_info=True)
                if not ctx.pages:
                    logger.warning("event=solve_app_page_missing site=%s", profile.name)
            ctx.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
            return proc, browser, ctx
        except Exception as exc:
            if not version:  # Chromium never came up: retrying would not tell us more
                _stop_unautomated(proc, browser)
                raise
            try:
                last_targets, last_artifact = _record_cdp_failure(
                    site=profile.name,
                    attempt=attempt,
                    port=port,
                    proc=proc,
                    version=version,
                    args=args,
                    log=log,
                    debug_dir=debug_dir,
                    error=exc,
                )
                last_error = exc
                last_log = _log_tail(log)
            finally:
                _stop_unautomated(proc, browser)  # even if collecting evidence is interrupted
        except BaseException:
            _stop_unautomated(proc, browser)
            raise
    details = f" — details {last_artifact}" if last_artifact else ""
    # Key facts first: the runner cuts this text for the UI.
    raise RuntimeError(
        f"could not attach to Chromium ({CDP_CONNECT_ATTEMPTS} attempts, "
        f"{CDP_CONNECT_TIMEOUT_S:g} s limit each){details}; open targets: {last_targets[:200]}; "
        f"Chromium log: {last_log or 'empty'}; last error: {_one_line(str(last_error), 300)}"
    ) from last_error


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
        self._clock: Callable[[], float] = time.monotonic  # injectable for tests
        # Snapshots of blocked/failed pages, next to the profiles: <data>/debug/<site>/.
        self.debug_dir = browser_dir.parent / "debug"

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
                debug_dir=self.debug_dir,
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
        """Load one page (one goto; redirects the site does by itself are followed) and read it
        once it stopped navigating. The status that counts is the FINAL document's.

        Raises SiteBlocked on a block, FetchError when the page cannot be read; both save a
        debug snapshot under debug_dir first. Every fetch writes one `event=fetch` log line."""
        self.limiter.wait(site)
        ctx = self._context(site)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        logger.debug("fetch start site=%s url=%s", site, url)
        started = self._clock()
        html: str | None = None
        with _NavLog(page, self._clock) as nav:
            try:
                try:
                    response = page.goto(url, wait_until="domcontentloaded")
                    goto_status = response.status if response is not None else 0
                except Exception as exc:
                    # The site's own redirect replaced our navigation: settle on the new one.
                    # (Chromium reports that either as "interrupted by another navigation" or
                    # as a bare ERR_ABORTED; the latter only counts if a new request was seen.)
                    aborted_by_site = "net::ERR_ABORTED" in str(exc) and nav.requests > 1
                    if not (_is_navigation_race(exc) or aborted_by_site):
                        raise
                    nav.note("goto_interrupted", _first_line(exc))
                    goto_status = 0
                settle_start = self._clock()
                html = _settle_and_read(page, nav, self._clock)
            except _NotSettled as exc:
                statuses = nav.statuses()
                last = statuses[-1] if statuses else 0
                message = (
                    f"page kept navigating for {exc.elapsed:.0f} s "
                    f"({nav.requests} navigations: {nav.chain()})"
                )
                snap = self._fail_snapshot(site, url, page, nav, started, "navigating", exc, last)
                if last in BLOCK_STATUSES:  # e.g. a challenge page that keeps reloading itself
                    raise SiteBlocked(f"HTTP {last}, {message}{snap}", url=page.url) from None
                raise FetchError(message + snap) from exc.last_error
            except Exception as exc:
                snap = self._fail_snapshot(site, url, page, nav, started, "error", exc, 0)
                raise FetchError(f"{type(exc).__name__}: {_first_line(exc)}{snap}") from exc
            statuses = nav.statuses()
            first_status = goto_status or (statuses[0] if statuses else 0)
            status = statuses[-1] if statuses else goto_status
            reason = detect_block(status, html)
            outcome = "blocked" if reason else "http_error" if status >= 400 else "ok"
            info = {
                "site": site,
                "url": url,
                "final_url": page.url,
                "status_first": first_status,
                "status_final": status,
                "navigations": nav.requests,
                "settle_s": round(self._clock() - settle_start, 2),
                "html_len": len(html),
                "title": _html_title(html),
                "block": reason,
                "outcome": outcome,
            }
            snap = ""
            # Delisted pages (404/410) are routine: logged, but no snapshot, so they never push
            # the blocked / not-settled snapshots that matter out of the per-site cap.
            if outcome != "ok" and (reason or status not in ROUTINE_HTTP_ERRORS):
                snap = self._snapshot(site, page, nav, html, reason or f"http-{status}", info)
            self._log_fetch(info, snap)
            if reason:
                raise SiteBlocked(reason + _snap_note(snap), url=page.url)
            if status >= 400:
                # Short URL: the snapshot path must survive run_sources.error's 300 characters.
                raise FetchError(
                    f"HTTP {status} for {_short_url(url)}{_snap_note(snap)}", status=status
                )
            return FetchedPage(url=page.url, status=status, html=html)

    # ---- debugging aids --------------------------------------------------------------------

    def _log_fetch(self, info: dict[str, Any], snapshot: str) -> None:
        """The one structured line per fetch. No headers or cookies, ever."""
        logger.info(
            "event=fetch site=%s url=%s final_url=%s status_first=%s status_final=%s "
            "navigations=%s settle_s=%s html_len=%s title=%r block=%s outcome=%s snapshot=%s",
            info["site"], info["url"], info["final_url"], info["status_first"],
            info["status_final"], info["navigations"], info["settle_s"], info["html_len"],
            info["title"], info["block"], info["outcome"], snapshot or "-",
        )  # fmt: skip

    def _fail_snapshot(
        self,
        site: str,
        url: str,
        page: Any,
        nav: _NavLog,
        started: float,
        outcome_slug: str,
        exc: BaseException,
        status_final: int,
    ) -> str:
        """Snapshot + log line for a fetch that raised. Returns the " — snapshot …" suffix for the
        error message ("" if no snapshot could be written)."""
        cause = exc.last_error if isinstance(exc, _NotSettled) and exc.last_error else exc
        statuses = nav.statuses()
        info = {
            "site": site,
            "url": url,
            "final_url": _safe(lambda: page.url),
            "status_first": statuses[0] if statuses else 0,
            "status_final": status_final or (statuses[-1] if statuses else 0),
            "navigations": nav.requests,
            # Settle time for a page that never settled, else the time the fetch took.
            "settle_s": round(
                exc.elapsed if isinstance(exc, _NotSettled) else self._clock() - started, 2
            ),
            "html_len": 0,
            "title": "",
            "block": None,
            "outcome": "not_settled" if outcome_slug == "navigating" else "error",
            "exception_type": type(cause).__name__,
            "exception": str(cause)[:2000],
        }
        slug = outcome_slug if outcome_slug == "navigating" else f"error-{type(cause).__name__}"
        snap = self._snapshot(site, page, nav, None, slug, info)
        self._log_fetch(info, snap)
        return _snap_note(snap)

    def _snapshot(
        self,
        site: str,
        page: Any,
        nav: _NavLog,
        html: str | None,
        reason: str,
        info: dict[str, Any],
    ) -> str:
        """Save <debug_dir>/<site>/<UTC time>-<reason>.html/.json/.png for later debugging and
        return its path relative to the data folder (e.g. "debug/aruodas/…html"), or "" if
        anything went wrong. Never raises: it must not mask the error being reported."""
        try:
            folder = self.debug_dir / site
            folder.mkdir(parents=True, exist_ok=True)
            stem = f"{_utc_stamp()}-{_slug(reason)}"
            meta: dict[str, Any] = {
                "saved_at": datetime.now(UTC).isoformat(),
                "requested_url": info.get("url"),
                **info,
                "user_agent": None,
                "webdriver": None,
                "navigation_chain": nav.chain(max_chars=2000),
                "navigation_events": nav.events,  # every request/response/commit with its time
            }
            # One round trip, so both values come from the same document (or neither).
            # An evaluate started while a navigation is in flight dies when it commits, so wait
            # for the commit first (bounded) and try a few times on a page that keeps reloading.
            identity = None
            for _ in range(3):
                for _poll in range(8):
                    if not nav.in_flight:
                        break
                    _safe(lambda: page.wait_for_timeout(NAV_POLL_MS))
                identity = _safe(lambda: page.evaluate(BROWSER_IDENTITY_JS))
                if identity is not None:
                    break
            if isinstance(identity, dict):
                meta["user_agent"] = identity.get("userAgent")
                meta["webdriver"] = identity.get("webdriver")
            if html is None:  # the fetch failed before reading: try once more, best effort
                try:
                    html = page.content()
                except Exception as exc:  # noqa: BLE001 - the page may still be navigating
                    meta["html_error"] = _first_line(exc)
                    html = f"<!-- page content unavailable: {_first_line(exc)} -->"
                meta["html_len"], meta["title"] = len(html), _html_title(html)
            (folder / f"{stem}.html").write_text(html, encoding="utf-8")
            try:
                page.screenshot(
                    path=str(folder / f"{stem}.png"), timeout=SNAPSHOT_SCREENSHOT_TIMEOUT_MS
                )
            except Exception as exc:  # noqa: BLE001 - a screenshot is a bonus
                meta["screenshot_error"] = _first_line(exc)
            (folder / f"{stem}.json").write_text(
                json.dumps(meta, indent=2, default=str), encoding="utf-8"
            )
            _prune_snapshots(folder, SNAPSHOT_KEEP)
            return f"{self.debug_dir.name}/{site}/{stem}.html"
        except Exception:  # noqa: BLE001 - debugging aid only, never mask the real error
            logger.warning("event=debug_snapshot_failed site=%s", site, exc_info=True)
            return ""

    def save_parse_failure(
        self,
        site: str,
        url: str,
        html: str,
        error: str,
        region: str | None = None,
        final_url: str | None = None,
    ) -> str:
        """Save the page a parser could not read as <debug_dir>/<site>/<UTC time>-parse-error.html
        with a .json sidecar (site, urls, error, region, time), so a "markup changed" failure can
        be diagnosed afterwards. Needs no live page. Returns the path relative to the data folder,
        or "" on any problem: never raises, it must not mask the parse error being reported."""
        try:
            folder = self.debug_dir / site
            folder.mkdir(parents=True, exist_ok=True)
            stem = f"{_utc_stamp()}-parse-error"
            meta = {
                "saved_at": datetime.now(UTC).isoformat(),
                "site": site,
                "page_url": url,
                "final_url": final_url,
                "region": region,
                "error": error[:2000],
                "html_len": len(html),
                "title": _html_title(html),
            }
            (folder / f"{stem}.html").write_text(html, encoding="utf-8")
            (folder / f"{stem}.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
            _prune_snapshots(folder, SNAPSHOT_KEEP)
            return f"{self.debug_dir.name}/{site}/{stem}.html"
        except Exception:  # noqa: BLE001 - debugging aid only
            logger.warning(
                "event=debug_snapshot_failed site=%s kind=parse-error", site, exc_info=True
            )
            return ""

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
        # A just-solved challenge typically reloads or redirects: settle like fetch does.
        with _NavLog(page, self._clock) as nav:
            try:
                html = _settle_and_read(page, nav, self._clock)
            except _NotSettled as exc:
                reason = f"page kept navigating for {exc.elapsed:.0f} s ({nav.chain()})"
                info = {"site": site, "url": _safe(lambda: page.url), "outcome": "not_settled"}
                self._snapshot(site, page, nav, None, "solve-navigating", info)
                return reason
            statuses = nav.statuses()
            # No navigation during the check: the document the human sees is judged by content.
            reason = detect_block(statuses[-1] if statuses else 200, html)
            if reason:
                info = {"site": site, "url": _safe(lambda: page.url), "block": reason,
                        "status_final": statuses[-1] if statuses else None,
                        "outcome": "solve_still_blocked"}  # fmt: skip
                snap = self._snapshot(site, page, nav, html, "solve-" + reason, info)
                logger.info("event=solve_check site=%s block=%s snapshot=%s", site, reason, snap)
            return reason

    def end_solve(self, site: str) -> None:
        """Close the solve window. The next fetch reopens the profile the normal way: headed for
        `headed_sites` (same identity as the solve), headless for every other site."""
        self._close_context(site)
        self._headed.discard(site)
        self._display = None
        self._solve_url = None

    def close_site(self, site: str) -> None:
        """Close one site's browser (context or Chromium process) once its jobs are done, so a
        run never holds more than one Chromium at a time. Reopened on demand by the next fetch.
        The private scrape Xvfb stays up until close()."""
        self._close_context(site)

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
