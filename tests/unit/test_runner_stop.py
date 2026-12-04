"""Stopping a run: the flag is cooperative, so a stopped job is incomplete and never judged."""

import dataclasses
import threading

import pytest

from app.db import repo
from app.scraping import runner
from app.scraping.browser import FetchedPage
from app.scraping.captcha import registry
from app.settings import Settings
from tests.unit.test_runner import FakeFetcher, FakeGeocoder, FakeSource, go, raw, row
from tests.unit.test_runner_solve import RecordingNotifier, SolveFetcher


@pytest.fixture(autouse=True)
def clean_flag():
    runner._stop.clear()
    yield
    runner._stop.clear()


class StoppingFetcher(FakeFetcher):
    """Asks for a stop right after the Nth page load, like a user clicking the button."""

    def __init__(self, stop_after: int) -> None:
        super().__init__()
        self.stop_after = stop_after

    def fetch(self, site: str, url: str) -> FetchedPage:
        page = super().fetch(site, url)
        if len(self.calls) == self.stop_after:
            runner.request_stop()
        return page


class StoppingGeocoder(FakeGeocoder):
    """Asks for a stop while the Nth listing is being stored (so that listing still completes)."""

    def __init__(self, stop_at: int) -> None:
        self.stop_at = stop_at
        self.seen = 0

    def resolve(self, listing):
        self.seen += 1
        if self.seen == self.stop_at:
            runner.request_stop()
        return super().resolve(listing)


def source(name: str, ids: list[str]) -> FakeSource:
    return FakeSource(name=name, pages={"https://fake.lt/search": ([raw(i) for i in ids], None)})


def test_stop_before_next_job_keeps_finished_job_and_marks_rest_stopped(settings, conn) -> None:
    first, second = source("one", ["a1"]), source("two", ["b1"])
    fetcher = FakeFetcher()
    result = go(settings, [first, second], fetcher, geocoder=StoppingGeocoder(stop_at=1))

    assert [c[0] for c in fetcher.calls] == ["one"]  # the second site was never loaded
    assert [(s.name, s.status) for s in result.sources] == [("one", "ok"), ("two", "stopped")]
    assert result.status == "stopped"
    assert row(conn, "a1", "one") is not None and row(conn, "b1", "two") is None
    latest = repo.list_runs(conn, 1)[0]
    assert latest["status"] == "stopped" and latest["finished_at"] is not None
    rows = {r["source"]: r for r in latest["sources"]}
    assert rows["one"]["status"] == "ok"
    assert rows["two"]["status"] == "stopped" and "Stopped by user" in rows["two"]["error"]


def test_stop_between_pages_is_incomplete_and_registers_no_misses(settings, conn) -> None:
    pages = {
        "https://fake.lt/search": ([raw("a1")], "https://fake.lt/p2"),
        "https://fake.lt/p2": ([raw("a2")], None),
    }
    fake = FakeSource(pages=pages)
    go(settings, [fake])  # a complete run stores both
    pages["https://fake.lt/search"] = ([raw("a1")], "https://fake.lt/p2")
    pages["https://fake.lt/p2"] = ([], None)  # a2 is gone from the site

    fetcher = FakeFetcher()
    result = go(settings, [fake], fetcher, geocoder=StoppingGeocoder(stop_at=1))
    assert len(fetcher.calls) == 1  # page 2 never loaded
    (res,) = result.sources
    assert res.status == "stopped" and res.complete is False and res.removed == 0
    assert res.found == 1
    assert row(conn, "a2")["missed_runs"] == 0
    # Even repeated stopped runs never accumulate misses.
    for _ in range(3):
        runner._stop.clear()
        go(settings, [fake], geocoder=StoppingGeocoder(stop_at=1))
    assert row(conn, "a2")["removed_at"] is None and row(conn, "a2")["missed_runs"] == 0


def test_stop_between_listings_leaves_the_rest_of_the_page_unprocessed(settings, conn) -> None:
    fake = source("one", ["a1", "a2", "a3"])
    result = go(settings, [fake], geocoder=StoppingGeocoder(stop_at=1))
    assert result.sources[0].status == "stopped"
    assert row(conn, "a1", "one") is not None  # the listing in progress is finished and stored
    assert row(conn, "a2", "one") is None and row(conn, "a3", "one") is None


def test_stop_after_page_load_skips_its_listings(settings, conn) -> None:
    fetcher = StoppingFetcher(stop_after=1)
    result = go(settings, [source("one", ["a1"])], fetcher)
    assert result.sources[0].status == "stopped" and result.sources[0].found == 0
    assert row(conn, "a1", "one") is None


def test_stop_still_ends_the_run_through_the_notifier(settings) -> None:
    notifier = RecordingNotifier()
    result = go(settings, [source("one", ["a1"])], StoppingFetcher(stop_after=1), notifier=notifier)
    assert notifier.finished == [result]  # run_finished only reports "failed" sources as failures
    assert notifier.failures == []
    assert [s.status for s in result.sources] == ["stopped"]


def test_stop_during_captcha_wait_releases_it_and_closes_the_solve(
    settings: Settings, conn
) -> None:
    registry.clear()
    solving = dataclasses.replace(settings, captcha_solve_enabled=True)
    fetcher = SolveFetcher({"blocked"}, action=None)  # the "human" never acts
    blocked = source("blocked", ["b1"])
    healthy = source("healthy", ["h1"])
    # Stop only once the solve is really waiting (no fixed delay, so no timing flakiness).
    done = threading.Event()

    def stop_when_pending() -> None:
        while not done.is_set():
            if registry.pending():
                runner.request_stop()
                return
            done.wait(0.01)

    helper = threading.Thread(target=stop_when_pending, daemon=True)
    helper.start()
    try:
        result = go(solving, [blocked, healthy], fetcher, notifier=RecordingNotifier())
    finally:
        done.set()
        helper.join(timeout=5)

    assert fetcher.events[-1] == "end:blocked"  # the normal end_solve path ran
    assert registry.pending() == []
    statuses = {s.name: s.status for s in result.sources}
    assert statuses == {"blocked": "stopped", "healthy": "ok"}
    assert result.status == "stopped"
    rows = {r["source"]: r for r in repo.list_runs(conn, 1)[0]["sources"]}
    assert rows["blocked"]["status"] == "stopped" and rows["blocked"]["blocked"] == 0


def test_stop_after_block_skips_the_solve_window(settings: Settings) -> None:
    registry.clear()
    solving = dataclasses.replace(settings, captcha_solve_enabled=True)
    fetcher = SolveFetcher({"blocked"}, action=None)
    healthy = source("healthy", ["h1"])
    # healthy is stored second; stopping right then leaves only the solve phase.
    result = go(
        solving,
        [source("blocked", ["b1"]), healthy],
        fetcher,
        notifier=RecordingNotifier(),
        geocoder=StoppingGeocoder(stop_at=1),
    )
    assert fetcher.events == []  # begin_solve never called
    assert {s.name: s.status for s in result.sources} == {"blocked": "stopped", "healthy": "ok"}


def test_flag_is_cleared_when_the_next_run_starts(settings, monkeypatch) -> None:
    seen: list[bool] = []

    def fake_run_scrape(settings, sources, trigger, **kw):
        seen.append(runner.stop_requested())
        return None

    monkeypatch.setattr(runner, "run_scrape", fake_run_scrape)
    runner.request_stop()
    assert runner.stop_requested()
    assert runner.start_background(settings, "manual")
    for _ in range(200):
        if seen and not runner.is_running():
            break
        threading.Event().wait(0.02)
    assert seen == [False]


def test_run_without_stop_is_unchanged(settings) -> None:
    result = go(settings, [source("one", ["a1"])])
    assert result.status == "ok" and result.sources[0].status == "ok"
