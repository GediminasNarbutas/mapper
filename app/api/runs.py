"""Scrape runs: start one now, read the latest / recent ones (the UI polls these)."""

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.db import repo
from app.scraping import runner

router = APIRouter(prefix="/api/runs")


def _db(request: Request) -> sqlite3.Connection:
    return request.app.state.db


@router.post("", status_code=202)
def start_run(request: Request) -> Any:
    """Scrape now. The run happens in a background thread; poll GET /api/runs/latest."""
    if not runner.start_background(request.app.state.settings, "manual"):
        return JSONResponse(status_code=409, content={"detail": "A run is already in progress"})
    return {"status": "started"}


@router.get("/latest")
def latest_run(request: Request) -> dict[str, Any]:
    runs = repo.list_runs(_db(request), 1)
    if not runs:
        raise HTTPException(status_code=404, detail="No runs yet")
    # `running` is the live single-flight state: right after POST the new run row may not
    # exist yet (the worker creates it), so clients should wait for running == false.
    return {**runs[0], "running": runner.is_running()}


@router.get("")
def list_runs(
    request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 10
) -> list[dict[str, Any]]:
    return repo.list_runs(_db(request), limit)
