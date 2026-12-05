"""Runner + notifications + manual CAPTCHA solve, with fake fetcher/notifier (no browser)."""

import dataclasses
import threading

import httpx
import pytest

from app.core.notify import Notifier
from app.db import repo
from app.scraping import runner as runner_module
from app.scraping.browser import FetchedPage, SiteBlocked
from app.scraping.captcha import registry
from app.scraping.runner import RunResult
from app.settings import Settings
from tests.unit.test_runner import (  # noqa: F401
    FakeFetcher,
    FakeGeocoder,
    FakeSource,
    go,
    raw,
    row,
)


class RecordingNotifier:
    """Stands in for core.notify.Notifier; records what the runner asked it to send."""

    def __init__(self) -> None:
        self.captcha: list[tuple[str, str, bool]] = []
        self.finished: list[RunResult] = []
        self.failures: list[tuple[str, str]] = []
        self.pending_when_notified: list[list[str]] = []

    def captcha_needed(
        self, site: str, reason: str, solve_enabled: bool = True, link_token: str = ""
    ) -> None:
        self.captcha.append((site, reason, solve_enabled))
        # the token handed to the notifier is the one that is valid right now
        if solve_enabled:
            assert registry.link_token_valid(site, link_token)
        self.pending_when_notified.append([s.site for s in registry.pending()])

    def run_finished(self, result: RunResult, domains: dict) -> None:
        self.finished.append(result)

    def failure(self, what: str, error: str, region: str | None = None) -> None:
        self.failures.append((what, error))


class SolveFetcher(FakeFetcher):
    """Sites in `blocked` raise SiteBlocked until a (simulated) human solved them."""

    def __init__(self, blocked: set[str], action: str | None = "done") -> None:
        super().__init__()
        self.blocked = set(blocked)
        self.action = action  # what the "human" does: done / cancel / None (nothing)
        self.events: list[str] = []
        self.still_blocked = False

    def fetch(self, site: str, url: str) -> FetchedPage:
        if site in self.blocked:
            self.calls.append((site, url))
            raise SiteBlocked("test block", url=f"https://{site}.lt/challenge")
        return super().fetch(site, url)

    def begin_solve(self, site: str, url: str, display) -> None:
        self.events.append(f"begin:{site}:{url}")
        if self.action == "done":
            self.blocked.discard(site)
            threading.Timer(0.05, registry.done, args=(site,)).start()
        elif self.action == "cancel":
            threading.Timer(0.05, registry.cancel, args=(site,)).start()

    def solve_check(self, site: str) -> str | None:
        return "challenge marker" if self.still_blocked else None

    def end_solve(self, site: str) -> None:
        self.events.append(f"end:{site}")


@pytest.fixture
def solving(settings: Settings) -> Settings:
    registry.clear()
    return dataclasses.replace(settings, captcha_solve_enabled=True)


def two_sources() -> list[FakeSource]:
    blocked = FakeSource(name="blocked", pages={"https://fake.lt/search": ([raw("b1")], None)})
    healthy = FakeSource(name="healthy", pages={"https://fake.lt/search": ([raw("h1")], None)})
    return [blocked, healthy]


def test_blocked_site_is_deferred_and_resumed_after_done(solving, conn) -> None:
    fetcher = SolveFetcher({"blocked"})
    notifier = RecordingNotifier()
    result = go(solving, two_sources(), fetcher, notifier=notifier)

    # The healthy source ran BEFORE the blocked one was retried, and the solve notification went
    # out while the solve was already registered (so its link works).
    assert [c[0] for c in fetcher.calls] == ["blocked", "healthy", "blocked"]
    assert fetcher.events == ["begin:blocked:https://blocked.lt/challenge", "end:blocked"]
    assert notifier.captcha == [("blocked", "test block", True)]
    assert notifier.pending_when_notified == [["blocked"]]
    assert [(s.name, s.status, s.new) for s in result.sources] == [
        ("blocked", "ok", 1),
        ("healthy", "ok", 1),
    ]
    assert result.status == "ok"
    rows = {r["source"]: r for r in repo.list_runs(conn, 1)[0]["sources"]}
    assert rows["blocked"]["status"] == "ok" and rows["blocked"]["blocked"] == 0
    assert row(conn, "b1", "blocked") is not None
    assert notifier.finished == [result]


def test_cancelled_solve_leaves_the_site_blocked_but_others_ran(solving, conn) -> None:
    fetcher = SolveFetcher({"blocked"}, action="cancel")
    result = go(solving, two_sources(), fetcher, notifier=RecordingNotifier())
    statuses = [(s.name, s.status) for s in result.sources]
    assert statuses == [("blocked", "blocked"), ("healthy", "ok")]
    assert result.status == "partial"
    assert fetcher.events[-1] == "end:blocked"  # always back to headless
    assert repo.list_runs(conn, 1)[0]["sources"][0]["blocked"] == 1


def test_solve_timeout_leaves_the_site_blocked(solving, monkeypatch) -> None:
    ticks = iter(range(0, 10**6, 10_000))
    monkeypatch.setattr(registry, "_clock", lambda: next(ticks))  # each look at the clock: +10000 s
    fetcher = SolveFetcher({"blocked"}, action=None)
    result = go(solving, two_sources(), fetcher, notifier=RecordingNotifier())
    assert result.sources[0].status == "blocked"
    assert registry.pending() == []


def test_done_but_challenge_still_showing_stays_blocked(solving) -> None:
    fetcher = SolveFetcher({"blocked"})
    fetcher.still_blocked = True
    result = go(solving, two_sources(), fetcher, notifier=RecordingNotifier())
    assert result.sources[0].status == "blocked"
    assert [c[0] for c in fetcher.calls] == ["blocked", "healthy"]  # no re-scrape


def test_solve_disabled_only_notifies(settings) -> None:
    fetcher = SolveFetcher({"blocked"})
    notifier = RecordingNotifier()
    result = go(settings, two_sources(), fetcher, notifier=notifier)  # fixture: solve disabled
    assert fetcher.events == []
    assert notifier.captcha == [("blocked", "test block", False)]
    assert result.sources[0].status == "blocked"


def test_display_failure_does_not_crash_the_run(solving, monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise RuntimeError("Xvfb did not start")

    fetcher = SolveFetcher({"blocked"})
    monkeypatch.setattr(fetcher, "begin_solve", broken)
    result = go(solving, two_sources(), fetcher, notifier=RecordingNotifier())
    statuses = [(s.name, s.status) for s in result.sources]
    assert statuses == [("blocked", "blocked"), ("healthy", "ok")]
    # begin_solve died halfway: the headed window / display state must still be torn down
    assert fetcher.events == ["end:blocked"]
    assert registry.pending() == []


def _blocked_row(conn) -> dict:
    return {r["source"]: r for r in repo.list_runs(conn, 1)[0]["sources"]}["blocked"]


def test_cancelled_solve_is_explained_in_the_row_error(solving, conn) -> None:
    go(
        solving,
        two_sources(),
        SolveFetcher({"blocked"}, action="cancel"),
        notifier=RecordingNotifier(),
    )
    row_ = _blocked_row(conn)
    assert row_["status"] == "blocked" and row_["blocked"] == 1
    assert row_["error"] == "test block (CAPTCHA not solved: cancelled)"


def test_solve_timeout_is_explained_in_the_row_error(solving, conn, monkeypatch) -> None:
    ticks = iter(range(0, 10**6, 10_000))
    monkeypatch.setattr(registry, "_clock", lambda: next(ticks))
    go(solving, two_sources(), SolveFetcher({"blocked"}, action=None), notifier=RecordingNotifier())
    assert _blocked_row(conn)["error"] == "test block (CAPTCHA not solved: timed out)"


def test_solve_failure_is_recorded_and_sent_to_discord(solving, conn, monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise RuntimeError("Xvfb did not start " + "x" * 1000)

    fetcher = SolveFetcher({"blocked"})
    monkeypatch.setattr(fetcher, "begin_solve", broken)
    notifier = RecordingNotifier()
    go(solving, two_sources(), fetcher, notifier=notifier)
    row_ = _blocked_row(conn)
    assert row_["status"] == "blocked"
    assert row_["error"].startswith(
        "test block — the CAPTCHA window could not open (RuntimeError: Xvfb did not start"
    )
    assert len(row_["error"]) <= runner_module.ERROR_MAX_CHARS
    assert [f[0] for f in notifier.failures] == ["blocked CAPTCHA window"]
    assert notifier.failures[0][1] == row_["error"]


def test_run_end_notification_gets_events_and_failures(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1", price=100_000)], None)})
    go(settings, [src], notifier=RecordingNotifier())
    src.pages["https://fake.lt/search"] = ([raw("1", price=90_000), raw("2")], None)
    broken = FakeSource(name="broken")  # no pages configured -> KeyError inside the source
    notifier = RecordingNotifier()
    result = go(settings, [src, broken], notifier=notifier)
    (seen,) = notifier.finished
    assert seen is result
    assert [e.source_id for e in seen.new_in_polygon] == ["2"]
    drops = [(e.source_id, e.old_price, e.price) for e in seen.price_drops]
    assert drops == [("1", 100_000, 90_000)]
    assert [s.status for s in seen.sources] == ["ok", "failed"]


def test_whole_run_failure_is_notified_and_still_raised(settings, monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("db gone")

    monkeypatch.setattr(runner_module.repo, "active_regions", boom)
    notifier = RecordingNotifier()
    with pytest.raises(RuntimeError):
        go(settings, [FakeSource()], notifier=notifier, geocoder=FakeGeocoder())
    assert notifier.failures and "db gone" in notifier.failures[0][1]


def test_notification_failure_never_fails_the_run(settings, conn) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    notifier = Notifier(
        "https://discord.example/h", "http://x", transport=httpx.MockTransport(down)
    )
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1")], None)})
    result = go(settings, [src], notifier=notifier)
    assert result.status == "ok" and row(conn, "1") is not None
