import threading

import pytest
from fastapi.testclient import TestClient

from app.db import repo
from app.scraping import runner
from app.scraping.runner import RunResult

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture(autouse=True)
def clean_stop_flag():
    """A stop requested in one test must never leak into the next one."""
    runner._stop.clear()
    yield
    runner._stop.clear()


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Replace the real scrape with a fake that blocks until the test releases it."""
    state = {"started": threading.Event(), "release": threading.Event(), "calls": 0}

    def fake_run_scrape(settings, sources, trigger, **kw):
        state["calls"] += 1
        state["trigger"] = trigger
        state["sources"] = [src.name for src in sources]
        state["regions"] = kw.get("regions")
        state["started"].set()
        state["release"].wait(timeout=5)
        return RunResult(run_id=0, status="ok")

    monkeypatch.setattr(runner, "run_scrape", fake_run_scrape)
    yield state
    state["release"].set()  # never leave the worker (and the lock) hanging
    for _ in range(100):
        if not runner.is_running():
            break
        threading.Event().wait(0.02)


def test_post_starts_run_with_202_then_409_while_running(client, auth, gate) -> None:
    first = client.post("/api/runs", auth=auth, headers=ORIGIN)
    assert first.status_code == 202
    body = first.json()
    assert body["status"] == "started" and body["regions"] == ["palanga"]  # the active ones
    assert "domoplius" in body["sources"]
    assert gate["started"].wait(timeout=5)
    assert gate["trigger"] == "manual"

    second = client.post("/api/runs", auth=auth, headers=ORIGIN)
    assert second.status_code == 409
    assert gate["calls"] == 1

    gate["release"].set()
    for _ in range(100):
        if not runner.is_running():
            break
        threading.Event().wait(0.02)
    third = client.post("/api/runs", auth=auth, headers=ORIGIN)  # lock released: allowed again
    assert third.status_code == 202


def test_post_requires_auth_and_same_origin(client, auth, gate) -> None:
    assert client.post("/api/runs", headers=ORIGIN).status_code == 401
    assert client.post("/api/runs", auth=auth).status_code == 403
    assert gate["calls"] == 0


def test_latest_is_404_without_runs(client, auth) -> None:
    assert client.get("/api/runs/latest", auth=auth).status_code == 404
    assert client.get("/api/runs", auth=auth).json() == []


def add_run(client: TestClient, source_status: str = "ok") -> int:
    conn = client.app.state.db
    run_id = repo.create_run(conn, "scheduled")
    rs = repo.create_run_source(conn, run_id, "domoplius")
    repo.finish_run_source(
        conn,
        rs,
        status=source_status,
        found=5,
        new_count=2,
        updated=1,
        price_changed=1,
        removed=0,
        error=None if source_status == "ok" else "HTTP 403",
    )
    repo.finish_run(conn, run_id, "ok" if source_status == "ok" else "failed")
    return run_id


def test_latest_returns_run_with_per_source_rows(client, auth) -> None:
    add_run(client)
    newest = add_run(client, "blocked")
    body = client.get("/api/runs/latest", auth=auth).json()
    assert body["id"] == newest and body["running"] is False
    (source,) = body["sources"]
    assert source["source"] == "domoplius" and source["status"] == "blocked"
    assert source["blocked"] == 1 and source["error"] == "HTTP 403"
    assert {
        "found",
        "new_count",
        "updated",
        "price_changed",
        "removed",
        "links_gone",
    } <= source.keys()
    assert source["links_gone"] == 0


def test_list_is_newest_first_and_respects_limit(client, auth) -> None:
    ids = [add_run(client) for _ in range(3)]
    listed = client.get("/api/runs?limit=2", auth=auth).json()
    assert [r["id"] for r in listed] == [ids[2], ids[1]]
    assert client.get("/api/runs?limit=0", auth=auth).status_code == 422
    assert client.get("/api/runs?limit=101", auth=auth).status_code == 422


# ---- choosing regions and sources (A1) -------------------------------------------------------


def post(client: TestClient, auth, query: str = ""):
    return client.post("/api/runs" + query, auth=auth, headers=ORIGIN)


def wait_idle() -> None:
    for _ in range(100):
        if not runner.is_running():
            return
        threading.Event().wait(0.02)


def test_regions_and_sources_are_passed_to_the_run(client, auth, gate) -> None:
    response = post(client, auth, "?regions=kaunas,palanga,kaunas&sources=kampas,domoplius")
    assert response.status_code == 202
    assert response.json() == {
        "status": "started",
        "regions": ["kaunas", "palanga"],  # de-duplicated, in the order given
        "sources": ["domoplius", "kampas"],  # in the enabled-sources order
    }
    assert gate["started"].wait(timeout=5)
    assert gate["regions"] == ["kaunas", "palanga"]
    assert gate["sources"] == ["domoplius", "kampas"]


def test_inactive_region_may_be_scraped_one_off(client, auth, gate) -> None:
    assert "kaunas" not in repo.active_regions(client.app.state.db)
    assert post(client, auth, "?regions=kaunas&sources=domoplius").status_code == 202
    assert gate["started"].wait(timeout=5)
    assert gate["regions"] == ["kaunas"]
    # It did not become active by being scraped once.
    assert "kaunas" not in repo.active_regions(client.app.state.db)


def test_legacy_region_parameter_means_regions(client, auth, gate) -> None:
    response = post(client, auth, "?region=palanga")
    assert response.status_code == 202 and response.json()["regions"] == ["palanga"]
    assert gate["started"].wait(timeout=5)
    assert gate["regions"] == ["palanga"]


def test_region_and_regions_together_is_422(client, auth, gate) -> None:
    assert post(client, auth, "?region=palanga&regions=kaunas").status_code == 422
    assert gate["calls"] == 0


@pytest.mark.parametrize(
    "query",
    [
        "?regions=mars",
        "?region=mars",
        "?regions=palanga,mars",
        "?regions=",  # asked for nothing
        "?sources=nosuchsite",
        "?sources=",
        "?regions=palanga&sources=domoplius,nosuchsite",
        "?regions=" + "palanga," * 40,  # over the length cap
    ],
)
def test_bad_choices_are_422_and_start_nothing(client, auth, gate, query) -> None:
    assert post(client, auth, query).status_code == 422
    assert gate["calls"] == 0 and not runner.is_running()


def test_empty_job_plan_is_422(client, auth, gate, monkeypatch) -> None:
    class Nowhere:
        name, domain, regions = "nowhere", "nowhere.lt", frozenset({"vilnius"})

    monkeypatch.setattr("app.api.runs.enabled_sources", lambda settings: [Nowhere()])
    response = post(client, auth, "?regions=palanga")
    assert response.status_code == 422
    assert "covers" in response.json()["detail"]
    assert gate["calls"] == 0 and not runner.is_running()


def test_choices_are_checked_before_the_single_flight_lock(client, auth, gate) -> None:
    assert post(client, auth).status_code == 202
    assert gate["started"].wait(timeout=5)
    assert post(client, auth, "?regions=mars").status_code == 422  # not 409
    assert post(client, auth, "?regions=kaunas").status_code == 409


def test_choosing_still_needs_same_origin(client, auth, gate) -> None:
    response = client.post("/api/runs?regions=kaunas", auth=auth)
    assert response.status_code == 403 and gate["calls"] == 0


def test_start_background_filters_sources_by_name(settings, monkeypatch) -> None:
    seen: dict = {}
    done = threading.Event()

    def fake_run_scrape(settings, sources, trigger, **kw):
        seen["names"] = [s.name for s in sources]
        seen["regions"] = kw.get("regions")
        done.set()

    monkeypatch.setattr(runner, "run_scrape", fake_run_scrape)
    assert runner.start_background(settings, "manual", ["kaunas"], ["domoplius"])
    assert done.wait(timeout=5)
    wait_idle()
    assert seen == {"names": ["domoplius"], "regions": ["kaunas"]}


# ---- stopping a run ---------------------------------------------------------------------------


def test_stop_without_a_run_is_409(client, auth) -> None:
    runner._stop.clear()
    response = client.post("/api/runs/stop", auth=auth, headers=ORIGIN)
    assert response.status_code == 409
    assert not runner.stop_requested()  # nothing is left behind to stop the NEXT run


def test_stop_while_running_is_202_and_idempotent(client, auth, gate) -> None:
    assert post(client, auth).status_code == 202
    assert gate["started"].wait(timeout=5)
    assert not runner.stop_requested()
    first = client.post("/api/runs/stop", auth=auth, headers=ORIGIN)
    second = client.post("/api/runs/stop", auth=auth, headers=ORIGIN)
    assert first.status_code == 202 and second.status_code == 202
    assert runner.stop_requested()
    assert client.get("/api/runs/latest", auth=auth).status_code in (200, 404)  # still serves


def test_stop_requires_auth_and_same_origin(client, auth, gate) -> None:
    assert post(client, auth).status_code == 202
    assert gate["started"].wait(timeout=5)
    assert client.post("/api/runs/stop", headers=ORIGIN).status_code == 401
    assert client.post("/api/runs/stop", auth=auth).status_code == 403
    assert not runner.stop_requested()


# ---- progress ---------------------------------------------------------------------------------


def test_latest_has_no_progress_when_idle(client, auth) -> None:
    add_run(client)
    body = client.get("/api/runs/latest", auth=auth).json()
    assert body["running"] is False and body["progress"] is None


def test_latest_reports_progress_while_running(client, auth, gate) -> None:
    run_id = repo.create_run(client.app.state.db, "manual")
    repo.create_run_source(client.app.state.db, run_id, "domoplius", "palanga", status="pending")
    assert post(client, auth).status_code == 202
    assert gate["started"].wait(timeout=5)

    # Before the worker has begun a run: running, but nothing to report yet ("starting").
    early = client.get("/api/runs/latest", auth=auth).json()
    assert early["running"] is True and early["progress"] is None

    runner.progress.begin(run_id=run_id, total=4)
    runner.progress.job_started("domoplius", "palanga")
    runner.progress.page(2, 20)
    runner.progress.listings(37)
    try:
        body = client.get("/api/runs/latest", auth=auth).json()
        assert body["sources"][0]["status"] == "pending"
        assert body["progress"] == {
            "run_id": run_id,
            "total": 4,
            "done": 0,
            "extra_total": 0,
            "extra_done": 0,
            "current": {
                "source": "domoplius",
                "region": "palanga",
                "phase": "scraping",
                "page": 2,
                "max_pages": 20,
                "listings": 37,
            },
            "waiting_captcha": [],
            "finishing": False,
            "stopping": False,
        }
        runner.request_stop()
        assert client.get("/api/runs/latest", auth=auth).json()["progress"]["stopping"] is True
    finally:
        runner.progress.end()
        gate["release"].set()
        wait_idle()


def test_links_gone_count_is_in_the_run_summary(client, auth) -> None:
    run_id = add_run(client)
    conn = client.app.state.db
    repo.set_links_gone(conn, conn.execute("SELECT MAX(id) FROM run_sources").fetchone()[0], 4)
    body = client.get("/api/runs/latest", auth=auth).json()
    assert body["id"] == run_id and body["sources"][0]["links_gone"] == 4
    assert client.get("/api/runs", auth=auth).json()[0]["sources"][0]["links_gone"] == 4


def test_progress_exposes_the_checking_links_phase(client, auth) -> None:
    run_id = add_run(client)
    runner._run_lock.acquire()
    runner.progress.begin(run_id, 1)
    runner.progress.link_check_started("domoplius", 7)
    runner.progress.link_checked(3)
    try:
        current = client.get("/api/runs/latest", auth=auth).json()["progress"]["current"]
        assert current == {
            "source": "domoplius",
            "region": None,
            "phase": "checking_links",
            "links_checked": 3,
            "links_total": 7,
        }
    finally:
        runner.progress.end()
        runner._run_lock.release()
