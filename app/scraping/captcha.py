"""Pending manual CAPTCHA solves, shared between the scrape thread and the web app.

The scrape thread registers a solve and blocks in `wait()`; the web app (event loop thread) lists
pending solves and resolves them with `done()` / `cancel()`. All state sits behind one lock.
Both sides live in the same process, hence one module-level registry (tests call `clear()`).
"""

import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

# How often wait() re-checks the deadline. Event.wait() returns immediately when the user acts,
# so this only bounds how late a timeout (or a test clock jump) is noticed.
_POLL_S = 0.5


@dataclass
class PendingSolve:
    site: str
    url: str
    started_at: float
    deadline: float
    outcome: str = "pending"  # pending / done / cancelled / timeout
    # This solve's VNC password (see display.py). Secret: handed out only by the authenticated
    # token endpoint; repr=False keeps it out of logs and tracebacks.
    vnc_password: str = field(default="", repr=False)
    # Secret one-time link token (the `#t=` part of the solve link). It lets the solve page work
    # without the Basic-auth password (phones) and exists only while this solve is pending.
    link_token: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    _event: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def host(self) -> str:
        """Host only: the full URL may carry query strings the UI has no need to show."""
        return urlsplit(self.url).hostname or ""


class SolveRegistry:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._solves: dict[str, PendingSolve] = {}

    def begin(self, site: str, url: str, timeout_s: float, vnc_password: str = "") -> PendingSolve:
        now = self._clock()
        solve = PendingSolve(
            site=site,
            url=url,
            started_at=now,
            deadline=now + timeout_s,
            vnc_password=vnc_password,
        )
        with self._lock:
            self._solves[site] = solve
        return solve

    def pending(self) -> list[PendingSolve]:
        with self._lock:
            return [s for s in self._solves.values() if s.outcome == "pending"]

    def get_pending(self, site: str) -> PendingSolve | None:
        with self._lock:
            solve = self._solves.get(site)
            return solve if solve is not None and solve.outcome == "pending" else None

    def link_token_valid(self, site: str, token: str) -> bool:
        """True if `token` is the link token of the solve that is pending for `site` right now.
        Constant-time comparison; a finished, cancelled or timed-out solve accepts nothing."""
        solve = self.get_pending(site)
        if solve is None or not token:
            return False
        return secrets.compare_digest(solve.link_token.encode(), token.encode())

    def seconds_left(self, solve: PendingSolve) -> float:
        return max(0.0, solve.deadline - self._clock())

    def _resolve(self, site: str, outcome: str) -> bool:
        with self._lock:
            solve = self._solves.get(site)
            if solve is None or solve.outcome != "pending":
                return False
            solve.outcome = outcome
        solve._event.set()
        return True

    def done(self, site: str) -> bool:
        """The user says the challenge is solved. False if nothing is pending for the site."""
        return self._resolve(site, "done")

    def cancel(self, site: str) -> bool:
        return self._resolve(site, "cancelled")

    def wait(self, solve: PendingSolve, should_stop: Callable[[], bool] | None = None) -> str:
        """Block until done / cancelled / the deadline passes. Returns the final outcome.
        `should_stop` (the run's "Stop scrape" flag) is polled like the deadline: when it turns
        true the solve is cancelled, so a waiting run ends within ~_POLL_S."""
        while not solve._event.is_set():
            if should_stop is not None and should_stop():
                self._resolve(solve.site, "cancelled")
                break
            remaining = solve.deadline - self._clock()
            if remaining <= 0:
                self._resolve(solve.site, "timeout")
                break
            solve._event.wait(min(remaining, _POLL_S))
        return solve.outcome

    def finish(self, solve: PendingSolve) -> None:
        """Drop the solve (the scrape thread is done with it) and make sure it is resolved, so
        a viewer connected to it is told to go away."""
        self._resolve(solve.site, "cancelled")
        with self._lock:
            if self._solves.get(solve.site) is solve:
                del self._solves[solve.site]

    def clear(self) -> None:
        with self._lock:
            self._solves.clear()


registry = SolveRegistry()
