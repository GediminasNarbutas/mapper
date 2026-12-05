"""Scrape progress: run_sources rows exist up front as 'pending', and the in-memory progress
object tells how far the run is (jobs done, current job, page, listings)."""

import copy
import dataclasses
import threading

import pytest

from app.db import repo
from app.scraping import runner
from app.scraping.browser import FetchedPage, SiteBlocked
from tests.unit.test_runner import FakeFetcher, FakeSource, go, raw
from tests.unit.test_runner_solve import RecordingNotifier


@pytest.fixture(autouse=True)
def clean_state():
    runner._stop.clear()
    yield
    runner._stop.clear()


class SpyFetcher(FakeFetcher):
    """Records what the progress object and the run_sources rows look like at every page load."""

    def __init__(self, conn, on_fetch=None) -> None:
        super().__init__()
        self.conn = conn
        self.on_fetch = on_fetch
        self.snapshots: list[dict] = []
        self.row_statuses: list[list[str]] = []

    def fetch(self, site: str, url: str) -> FetchedPage:
        self.snapshots.append(copy.deepcopy(runner.progress.snapshot()))
        rows = repo.list_runs(self.conn, 1)[0]["sources"]
        self.row_statuses.append([r["status"] for r in rows])
        if self.on_fetch:
            self.on_fetch(len(self.calls) + 1)
        return super().fetch(site, url)


def source(name: str, ids: list[str], next_url: str | None = None) -> FakeSource:
    pages = {"https://fake.lt/search": ([raw(i) for i in ids], next_url)}
    if next_url:
        pages[next_url] = ([raw(i + "x") for i in ids], None)
    return FakeSource(name=name, pages=pages)


def test_idle_progress_is_none() -> None:
    assert runner.progress.snapshot() is None


def test_rows_are_created_pending_and_flip_to_running_then_final(settings, conn) -> None:
    fetcher = SpyFetcher(conn)
    go(settings, [source("one", ["a1"]), source("two", ["b1"])], fetcher)

    # While "one" loads its page, "two" is still waiting; while "two" loads, "one" is done.
    assert fetcher.row_statuses == [["running", "pending"], ["ok", "running"]]
    rows = repo.list_runs(conn, 1)[0]["sources"]
    assert [(r["source"], r["status"]) for r in rows] == [("one", "ok"), ("two", "ok")]
    assert all(r["started_at"] and r["finished_at"] for r in rows)


def test_progress_reports_total_done_current_page_and_listings(settings, conn) -> None:
    fetcher = SpyFetcher(conn)
    go(
        settings,
        [source("one", ["a1", "a2"], "https://fake.lt/p2"), source("two", ["b1"])],
        fetcher,
    )

    first, second, third = fetcher.snapshots
    assert first["total"] == 2 and first["done"] == 0  # two jobs, none finished
    assert first["current"] == {
        "source": "one",
        "region": "palanga",
        "phase": "scraping",
        "page": 0,  # about to load page 1
        "max_pages": settings.max_pages_for("palanga"),
        "listings": 0,
    }
    assert second["done"] == 0 and second["current"]["page"] == 1
    assert second["current"]["listings"] == 2  # page 1 was processed
    assert third["done"] == 1 and third["current"]["source"] == "two"
    assert third["current"]["page"] == 0 and third["current"]["listings"] == 0
    assert runner.progress.snapshot() is None  # cleared when the run ends


def test_region_agnostic_job_has_no_region(settings, conn) -> None:
    src = source("one", ["a1"])
    src.region_agnostic = True
    fetcher = SpyFetcher(conn)
    go(settings, [src], fetcher)
    assert fetcher.snapshots[0]["total"] == 1
    assert fetcher.snapshots[0]["current"]["region"] is None


def test_blocked_job_counts_as_finished_and_nothing_stays_pending(settings, conn) -> None:
    blocked = source("one", ["a1"])
    other = source("two", ["b1"])
    other.start_urls = ["https://fake.lt/other"]
    other.pages = {"https://fake.lt/other": ([raw("b1")], None)}
    fetcher = SpyFetcher(conn)
    fetcher.errors["https://fake.lt/search"] = SiteBlocked("HTTP 403")
    go(settings, [blocked, other], fetcher, notifier=RecordingNotifier())

    # "two" starts after "one" was blocked: that is one finished job.
    assert fetcher.snapshots[-1]["done"] == 1
    statuses = [r["status"] for r in repo.list_runs(conn, 1)[0]["sources"]]
    assert statuses == ["blocked", "ok"]


def test_stop_marks_unstarted_jobs_stopped_and_counts_them_done(settings, conn) -> None:
    def stop_on_first_page(call_no: int) -> None:
        runner.request_stop()

    fetcher = SpyFetcher(conn, on_fetch=stop_on_first_page)
    go(settings, [source("one", ["a1"]), source("two", ["b1"])], fetcher)

    statuses = [r["status"] for r in repo.list_runs(conn, 1)[0]["sources"]]
    assert statuses == ["stopped", "stopped"]
    assert "pending" not in statuses and "running" not in statuses
    assert len(fetcher.calls) == 1


def test_crash_leaves_no_pending_or_running_rows(settings, conn, monkeypatch) -> None:
    def explode(*args, **kwargs):
        raise RuntimeError("db went away")

    monkeypatch.setattr(runner, "_record_source", explode)
    with pytest.raises(RuntimeError):
        go(settings, [source("one", ["a1"]), source("two", ["b1"])], notifier=RecordingNotifier())

    run = repo.list_runs(conn, 1)[0]
    assert run["status"] == "failed"
    assert [r["status"] for r in run["sources"]] == ["failed", "failed"]
    assert all(r["error"] for r in run["sources"])
    assert runner.progress.snapshot() is None


def test_progress_object_is_thread_safe_and_consistent() -> None:
    progress = runner.Progress()
    progress.begin(run_id=7, total=50)

    def work() -> None:
        for _ in range(10):
            progress.job_started("s", None)
            progress.page(1, 5)
            progress.listings(3)
            progress.job_done()

    threads = [threading.Thread(target=work) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    snap = progress.snapshot()
    assert snap["run_id"] == 7 and snap["total"] == 50 and snap["done"] == 50
    assert snap["current"] is None
    progress.end()
    assert progress.snapshot() is None


def test_snapshot_is_a_copy_and_tracks_captcha_waits() -> None:
    progress = runner.Progress()
    progress.begin(run_id=1, total=2)
    progress.captcha_waiting("aruodas", True)
    snap = progress.snapshot()
    snap["waiting_captcha"].append("tampered")
    assert progress.snapshot()["waiting_captcha"] == ["aruodas"]
    progress.captcha_waiting("aruodas", False)
    assert progress.snapshot()["waiting_captcha"] == []
    # Calls outside a run are ignored rather than raising.
    progress.end()
    progress.page(1, 2)
    progress.job_done()
    assert progress.snapshot() is None


def test_finishing_phase_covers_the_final_notification(settings, conn) -> None:
    """Between the last job and the end of run_scrape the lock is still held: progress must not
    vanish (the UI would show "starting…") until the summary has been sent."""
    seen: list = []

    class SpyNotifier(RecordingNotifier):
        def run_finished(self, result, domains) -> None:
            seen.append(runner.progress.snapshot())

    go(settings, [source("one", ["a1"]), source("two", ["b1"])], notifier=SpyNotifier())
    assert len(seen) == 1 and seen[0] is not None
    assert seen[0]["finishing"] is True and seen[0]["current"] is None
    assert seen[0]["done"] == seen[0]["total"] == 2
    assert runner.progress.snapshot() is None  # cleared once run_scrape returned


def test_progress_cleared_when_the_run_crashes(settings, conn, monkeypatch) -> None:
    monkeypatch.setattr(runner, "_record_source", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        go(settings, [source("one", ["a1"])], notifier=RecordingNotifier())
    assert runner.progress.snapshot() is None


def test_resolve_rescrape_shows_the_row_running(settings, conn) -> None:
    import dataclasses

    from app.scraping.captcha import registry
    from tests.unit.test_runner_solve import SolveFetcher, two_sources

    registry.clear()
    solving = dataclasses.replace(settings, captcha_solve_enabled=True)
    states: list[tuple[str, dict]] = []

    class WatchingFetcher(SolveFetcher):
        def fetch(self, site, url):
            if site == "blocked" and "begin" in " ".join(self.events):  # the retry
                rows = repo.list_runs(conn, 1)[0]["sources"]
                states.append((rows[0]["status"], runner.progress.snapshot()))
            return super().fetch(site, url)

    go(solving, two_sources(), WatchingFetcher({"blocked"}), notifier=RecordingNotifier())
    assert states and states[0][0] == "running"
    assert states[0][1]["current"]["source"] == "blocked"
    snap = states[0][1]
    assert snap["current"]["phase"] == "rescrape"
    # The re-scrape is an extra planned step still ahead, so the bar cannot be full.
    assert snap["done"] == snap["total"]
    assert snap["extra_done"] < snap["extra_total"] == 1


@pytest.fixture
def before_finish(monkeypatch) -> list:
    """Progress snapshots taken after the last job and CAPTCHA handling but BEFORE finishing()
    forces every counter full, so a missed settle shows up (the final notifier call is too late)."""
    seen: list = []
    original = runner._group_and_filter_events

    def spy(conn, result):
        seen.append(runner.progress.snapshot())
        return original(conn, result)

    monkeypatch.setattr(runner, "_group_and_filter_events", spy)
    return seen


@pytest.mark.parametrize(
    ("solve_enabled", "action", "link_checks"),
    [
        (True, "done", 0),  # solved: re-scraped
        (True, "cancel", 0),  # solve cancelled
        (False, "done", 0),  # solving switched off: only an alert
        (True, "done", 5),  # with link checks too
        (False, "done", 5),
    ],
)
def test_every_planned_step_is_settled_before_finishing(
    settings, conn, before_finish, solve_enabled, action, link_checks
) -> None:
    from app.scraping.captcha import registry
    from tests.unit.test_runner_solve import SolveFetcher, two_sources

    registry.clear()
    cfg = dataclasses.replace(
        settings, captcha_solve_enabled=solve_enabled, scrape_link_checks=link_checks
    )
    go(cfg, two_sources(), SolveFetcher({"blocked"}, action=action), notifier=RecordingNotifier())
    snap = before_finish[0]
    assert snap["finishing"] is False
    assert snap["done"] == snap["total"]
    assert snap["extra_done"] == snap["extra_total"] >= 1  # at least the parked source's step


def test_link_check_is_planned_up_front_and_settles(
    settings, conn, monkeypatch, before_finish
) -> None:
    """One source with a link check is two steps from the very first snapshot, so the bar's max
    never grows mid-run (that made it jump backwards)."""
    check_url = "https://fake.lt/listing/1"
    monkeypatch.setattr(
        runner,
        "_link_targets",
        lambda ctx, src: [{"id": 1, "url": check_url, "source_id": "a1", "removed_at": None}],
    )
    fetcher = SpyFetcher(conn)
    on = dataclasses.replace(settings, scrape_link_checks=5)
    go(on, [source("one", ["a1"])], fetcher)
    first, *_ = fetcher.snapshots
    assert first["total"] == 1 and first["extra_total"] == 1  # planned before any page loads
    check = fetcher.snapshots[-1]  # the listing page opened by the link check
    assert fetcher.calls[-1][1] == check_url
    assert check["current"]["phase"] == "checking_links"
    assert check["total"] == check["done"]
    assert check["extra_total"] == 1 and check["extra_done"] == 0
    assert before_finish[0]["extra_total"] == before_finish[0]["extra_done"] == 1


def test_link_check_step_settles_without_targets_and_is_off_when_disabled(
    settings, conn, before_finish
) -> None:
    on = dataclasses.replace(settings, scrape_link_checks=5)
    go(on, [source("one", ["a1"])])  # no targets in an empty db
    assert before_finish[0]["finishing"] is False
    assert before_finish[0]["extra_total"] == before_finish[0]["extra_done"] == 1
    go(settings, [source("one", ["a1"])])  # both limits 0 in test settings
    assert before_finish[1]["extra_total"] == before_finish[1]["extra_done"] == 0
