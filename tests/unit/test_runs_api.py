import threading

import pytest
from fastapi.testclient import TestClient

from app.db import repo
from app.scraping import runner
from app.scraping.runner import RunResult

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Replace the real scrape with a fake that blocks until the test releases it."""
    state = {"started": threading.Event(), "release": threading.Event(), "calls": 0}

    def fake_run_scrape(settings, sources, trigger, **kw):
        state["calls"] += 1
        state["trigger"] = trigger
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
    assert first.status_code == 202 and first.json() == {"status": "started"}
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
    assert {"found", "new_count", "updated", "price_changed", "removed"} <= source.keys()


def test_list_is_newest_first_and_respects_limit(client, auth) -> None:
    ids = [add_run(client) for _ in range(3)]
    listed = client.get("/api/runs?limit=2", auth=auth).json()
    assert [r["id"] for r in listed] == [ids[2], ids[1]]
    assert client.get("/api/runs?limit=0", auth=auth).status_code == 422
    assert client.get("/api/runs?limit=101", auth=auth).status_code == 422
