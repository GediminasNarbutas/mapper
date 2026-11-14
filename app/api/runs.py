"""Scrape runs: start one now, read the latest / recent ones (the UI polls these)."""

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.api.regions import check_region
from app.db import repo
from app.scraping import runner
from app.scraping.sources import ALL_SOURCES

router = APIRouter(prefix="/api/runs")


def _db(request: Request) -> sqlite3.Connection:
    return request.app.state.db


@router.post("", status_code=202)
def start_run(request: Request, region: Annotated[str | None, Query(max_length=30)] = None) -> Any:
    """Scrape now (all active regions, or only `region`, which must be active). The run happens
    in a background thread; poll GET /api/runs/latest."""
    only: list[str] | None = None
    if region is not None:
        only = [check_region(region, _db(request))]
        if only[0] not in repo.active_regions(_db(request)):
            return JSONResponse(status_code=409, content={"detail": "Region is not active"})
    if not runner.start_background(request.app.state.settings, "manual", only):
        return JSONResponse(status_code=409, content={"detail": "A run is already in progress"})
    return {"status": "started"}


def _shown_in(row: dict[str, Any], region: str) -> bool:
    """A per-region row belongs to its region; a region-agnostic row (one national crawl) is
    shown for every region the source covers."""
    if row["region"] is not None:
        return bool(row["region"] == region)
    source = ALL_SOURCES.get(row["source"])
    return source is not None and region in source.regions


@router.get("/latest")
def latest_run(
    request: Request, region: Annotated[str | None, Query(max_length=30)] = None
) -> dict[str, Any]:
    """The newest run; with `region`, the newest run that scraped that region, showing only the
    rows relevant to it."""
    key = check_region(region, _db(request)) if region is not None else None
    runs = repo.list_runs(_db(request), 1, key)
    if not runs:
        raise HTTPException(status_code=404, detail="No runs yet")
    if key is not None:
        runs[0]["sources"] = [r for r in runs[0]["sources"] if _shown_in(r, key)]
    # `running` is the live single-flight state: right after POST the new run row may not
    # exist yet (the worker creates it), so clients should wait for running == false.
    return {**runs[0], "running": runner.is_running()}


@router.get("")
def list_runs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
    region: Annotated[str | None, Query(max_length=30)] = None,
) -> list[dict[str, Any]]:
    key = check_region(region, _db(request)) if region is not None else None
    return repo.list_runs(_db(request), limit, key)
