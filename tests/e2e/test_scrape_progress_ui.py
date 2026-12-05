"""The scrape progress bar in a real browser (run with `pytest -m e2e`).

GET /api/runs/latest is answered by the test, so the numbers are exact and no scraper runs.
"""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from app.db import repo
from app.db.connection import connect, migrate
from tests.e2e.conftest import run_server
from tests.seed_data import seed_listings

pytestmark = pytest.mark.e2e
SOURCES = ["domoplius", "skelbiu", "kampas"]


def prepare(data_dir: Path) -> None:
    conn = connect(data_dir / "mapper.db")
    try:
        migrate(conn)
        seed_listings(conn)
        run_id = repo.create_run(conn, "manual")
        repo.create_run_source(conn, run_id, "domoplius", "palanga", status="pending")
        repo.finish_run(conn, run_id, "ok")
    finally:
        conn.close()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    with run_server(tmp_path, prepare) as base:
        yield base


def source_row(source: str, status: str, **extra) -> dict:
    return {
        "source": source, "region": "palanga", "status": status, "found": 12, "new_count": 3,
        "updated": 0, "price_changed": 0, "removed": 0, "blocked": 0, "error": None,
        "started_at": None, "finished_at": None, **extra,
    }  # fmt: skip


def payload(running: bool, progress: dict | None) -> dict:
    statuses = ["ok", "running", "pending"] if running else ["ok", "ok", "ok"]
    rows = [source_row(name, st) for name, st in zip(SOURCES, statuses, strict=True)]
    return {
        "id": 1, "started_at": "2026-12-04T04:00:00Z", "finished_at": None if running else "x",
        "status": "running" if running else "ok", "trigger": "manual", "sources": rows,
        "running": running, "progress": progress,
    }  # fmt: skip


def test_progress_bar_and_rows_while_running_then_hidden(page: Page, server: str) -> None:
    state = {"running": True}
    running_progress = {
        "run_id": 1, "total": 3, "done": 1,
        "current": {"source": "skelbiu", "region": "palanga", "page": 4, "max_pages": 20,
                    "listings": 96},
        "waiting_captcha": [], "stopping": False, "finishing": False,
    }  # fmt: skip

    def answer(route) -> None:  # noqa: ANN001 - playwright Route
        body = payload(True, running_progress) if state["running"] else payload(False, None)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page.route("**/api/runs/latest*", answer)
    page.goto(server + "/")

    box = page.locator("#run-progress")
    expect(box).to_be_visible()
    expect(page.locator("#run-progress-bar")).to_have_attribute("max", "3")
    expect(page.locator("#run-progress-text")).to_have_text(
        "1 of 3 sources · now: skelbiu (Palanga) page 4/20 · 96 listings"
    )
    expect(page.locator("#run-sources .badge.st-pending")).to_have_text("waiting")
    expect(page.locator("#run-sources .badge.st-running")).to_have_text("scraping…")
    expect(page.locator("#run-sources .badge.st-ok")).to_have_count(1)
    expect(page.locator("#btn-scrape")).to_be_disabled()

    state["running"] = False  # the next poll (every 2 s) sees the finished run
    expect(box).to_be_hidden(timeout=10_000)
    expect(page.locator("#run-sources .badge.st-ok")).to_have_count(3)
    expect(page.locator("#run-sources .badge.st-pending")).to_have_count(0)
    expect(page.locator("#btn-scrape")).to_be_enabled()
    assert page.problems == []


def test_stopping_and_captcha_wording(page: Page, server: str) -> None:
    progress = {
        "run_id": 1, "total": 2, "done": 1, "current": None,
        "waiting_captcha": ["aruodas"], "stopping": False,
    }  # fmt: skip
    page.route(
        "**/api/runs/latest*",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(payload(True, progress))
        ),
    )
    page.goto(server + "/")
    text = page.locator("#run-progress-text")
    expect(text).to_have_text("1 of 2 sources · waiting for CAPTCHA: aruodas")

    progress["stopping"] = True
    expect(text).to_have_text("1 of 2 sources · stopping…", timeout=10_000)


def test_starting_before_the_worker_has_a_plan(page: Page, server: str) -> None:
    page.route(
        "**/api/runs/latest*",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(payload(True, None))
        ),
    )
    page.goto(server + "/")
    expect(page.locator("#run-progress-text")).to_have_text("starting…")
    # No value attribute = indeterminate (animated) bar.
    assert page.eval_on_selector("#run-progress-bar", "b => b.hasAttribute('value')") is False
    expect(page.locator("#run-sources li")).to_have_count(0)  # the old run's rows are not shown


def serve_progress(page: Page, progress: dict, run_id: int = 1) -> None:
    body = {**payload(True, progress), "id": run_id}
    page.route(
        "**/api/runs/latest*",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(body)
        ),
    )


def test_finishing_phase_shows_a_full_bar(page: Page, server: str) -> None:
    progress = {
        "run_id": 1, "total": 3, "done": 3, "current": None, "waiting_captcha": [],
        "stopping": False, "finishing": True,
    }  # fmt: skip
    serve_progress(page, progress)
    page.goto(server + "/")
    expect(page.locator("#run-progress-text")).to_have_text("finishing…")
    assert page.eval_on_selector("#run-progress-bar", "b => b.value === b.max") is True


def bar_state(page: Page) -> tuple[float, float]:
    return page.eval_on_selector("#run-progress-bar", "b => [b.value, b.max]")


def test_rescrape_after_captcha_drops_the_n_of_m_framing(page: Page, server: str) -> None:
    # The re-scrape is an extra planned step: all 3 jobs are done, the extra one is running.
    progress = {
        "run_id": 1, "total": 3, "done": 3, "extra_total": 1, "extra_done": 0,
        "current": {"source": "aruodas", "region": "palanga", "phase": "rescrape", "page": 3,
                    "max_pages": 20, "listings": 40},
        "waiting_captcha": [], "stopping": False, "finishing": False,
    }  # fmt: skip
    serve_progress(page, progress)
    page.goto(server + "/")
    expect(page.locator("#run-progress-text")).to_have_text(
        "re-scraping aruodas (Palanga) after CAPTCHA · page 3/20 · 40 listings"
    )
    value, maximum = bar_state(page)
    assert maximum == 4 and 3 < value < 4  # never full while the re-scrape runs


def test_waiting_for_captcha_after_all_jobs_is_not_a_full_bar(page: Page, server: str) -> None:
    progress = {
        "run_id": 1, "total": 1, "done": 1, "extra_total": 1, "extra_done": 0, "current": None,
        "waiting_captcha": ["aruodas"], "stopping": False, "finishing": False,
    }  # fmt: skip
    serve_progress(page, progress)
    page.goto(server + "/")
    expect(page.locator("#run-progress-text")).to_contain_text("waiting for CAPTCHA: aruodas")
    value, maximum = bar_state(page)
    assert value < maximum


def test_bar_never_goes_backwards_within_a_run(page: Page, server: str) -> None:
    progress = {
        "run_id": 1, "total": 1, "done": 0, "extra_total": 0, "extra_done": 0,
        "current": {"source": "skelbiu", "region": "palanga", "phase": "scraping", "page": 10,
                    "max_pages": 20, "listings": 50},
        "waiting_captcha": [], "stopping": False, "finishing": False,
    }  # fmt: skip
    serve_progress(page, progress)
    page.goto(server + "/")
    expect(page.locator("#run-progress-text")).to_contain_text("page 10/20")
    first, _ = bar_state(page)
    assert 0.4 < first < 0.6  # half of one job's pages
    progress["current"]["page"] = 2  # e.g. the next phase restarts its own counter
    expect(page.locator("#run-progress-text")).to_contain_text("page 2/20", timeout=10_000)
    assert bar_state(page)[0] == first


def test_bar_fraction_does_not_drop_when_max_grows(page: Page, server: str) -> None:
    progress = {
        "run_id": 1, "total": 1, "done": 1, "extra_total": 1, "extra_done": 0,
        "current": {"source": "skelbiu", "region": None, "phase": "checking_links",
                    "links_checked": 9, "links_total": 10},
        "waiting_captcha": [], "stopping": False, "finishing": False,
    }  # fmt: skip
    serve_progress(page, progress)
    page.goto(server + "/")
    expect(page.locator("#run-progress-text")).to_contain_text("checking links 9/10")
    value, maximum = bar_state(page)
    before = value / maximum
    progress["extra_total"] = 3  # a CAPTCHA re-scrape was planned meanwhile
    progress["current"]["links_checked"] = 1
    expect(page.locator("#run-progress-text")).to_contain_text(
        "checking links 1/10", timeout=10_000
    )
    value, maximum = bar_state(page)
    assert maximum == 4 and value / maximum >= before - 1e-9


def test_link_check_uses_links_checked_as_partial(page: Page, server: str) -> None:
    progress = {
        "run_id": 1, "total": 1, "done": 1, "extra_total": 1, "extra_done": 0,
        "current": {"source": "skelbiu", "region": None, "phase": "checking_links",
                    "links_checked": 5, "links_total": 10},
        "waiting_captcha": [], "stopping": False, "finishing": False,
    }  # fmt: skip
    serve_progress(page, progress)
    page.goto(server + "/")
    expect(page.locator("#run-progress-text")).to_contain_text("checking links 5/10")
    value, maximum = bar_state(page)
    assert maximum == 2 and abs(value - 1.5) < 0.01


def test_progress_bar_is_ios_green(page: Page, server: str) -> None:
    serve_progress(
        page,
        {"run_id": 1, "total": 2, "done": 1, "current": None, "waiting_captcha": [],
         "stopping": False, "finishing": False},
    )  # fmt: skip
    page.goto(server + "/")
    expect(page.locator("#run-progress-text")).to_have_text("1 of 2 sources")
    # Chrome does not report the colour of its internal fill element, so the computed
    # accent-color (which the fill, ::-webkit-progress-value and ::-moz-progress-bar share) is
    # checked.
    green = page.eval_on_selector("#run-progress-bar", "b => getComputedStyle(b).accentColor")
    assert green == "rgb(48, 209, 88)"  # #30D158


def test_run_of_another_region_keeps_the_bar_and_labels_the_rows(page: Page, server: str) -> None:
    progress = {
        "run_id": 99, "total": 2, "done": 0,
        "current": {"source": "skelbiu", "region": "kaunas", "page": 1, "max_pages": 20,
                    "listings": 5},
        "waiting_captcha": [], "stopping": False, "finishing": False,
    }  # fmt: skip
    serve_progress(page, progress, run_id=1)  # shown run (id 1) is not the running one (99)
    page.goto(server + "/")
    expect(page.locator("#run-progress-text")).to_contain_text("now: skelbiu (Kaunas)")
    expect(page.locator("#run-summary")).to_contain_text("Last run")
    expect(page.locator("#run-summary")).to_contain_text("scraping another region")


def test_link_check_phase_and_links_gone_count(page: Page, server: str) -> None:
    progress = {
        "run_id": 1, "total": 3, "done": 1,
        "current": {"source": "skelbiu", "region": None, "phase": "checking_links",
                    "links_checked": 3, "links_total": 20},
        "waiting_captcha": [], "stopping": False, "finishing": False,
    }  # fmt: skip
    body = payload(True, progress)
    body["sources"][0]["links_gone"] = 4
    page.route(
        "**/api/runs/latest*",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(body)
        ),
    )
    page.goto(server + "/")
    expect(page.locator("#run-progress-text")).to_have_text(
        "1 of 3 sources · skelbiu: checking links 3/20"
    )
    expect(page.locator("#run-sources .run-counts").first).to_contain_text("· links gone 4")
    assert page.problems == []
