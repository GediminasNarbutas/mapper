"""Scrape runs: start one now, read the latest / recent ones (the UI polls these)."""

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.api.regions import check_region
from app.db import repo
from app.scraping import runner
from app.scraping.sources import ALL_SOURCES, enabled_sources

router = APIRouter(prefix="/api/runs")


def _db(request: Request) -> sqlite3.Connection:
    return request.app.state.db


def _split_choice(text: str, what: str) -> list[str]:
    """ "a,b,a" -> ["a", "b"]: trimmed and de-duplicated, order kept. Nothing chosen is a 422,
    so an empty box never silently means "everything"."""
    items = list(dict.fromkeys(part.strip() for part in text.split(",") if part.strip()))
    if not items:
        raise HTTPException(status_code=422, detail=f"No {what} chosen")
    return items


@router.post("", status_code=202)
def start_run(
    request: Request,
    regions: Annotated[str | None, Query(max_length=200)] = None,
    sources: Annotated[str | None, Query(max_length=300)] = None,
    region: Annotated[str | None, Query(max_length=30)] = None,  # legacy spelling of `regions`
) -> Any:
    """Scrape now: the chosen regions (default: every active one; an inactive region may be
    scraped one-off, "Scrape daily" only drives the schedule) and the chosen sources (default:
    all enabled). The run happens in a background thread; poll GET /api/runs/latest."""
    if region is not None and regions is not None:
        raise HTTPException(status_code=422, detail="Use either region or regions, not both")
    conn = _db(request)
    asked_regions = regions if regions is not None else region
    chosen_regions = (
        [check_region(key, conn) for key in _split_choice(asked_regions, "region")]
        if asked_regions is not None
        else None
    )

    enabled = enabled_sources(request.app.state.settings)
    chosen_sources = enabled
    if sources is not None:
        names = _split_choice(sources, "source")
        known = {s.name for s in enabled}
        unknown = [n for n in names if n not in known]
        if unknown:
            raise HTTPException(status_code=422, detail="Unknown source: " + ", ".join(unknown[:3]))
        chosen_sources = [s for s in enabled if s.name in names]

    # Same defaulting as the runner: no regions asked for means every active one.
    plan_regions = chosen_regions if chosen_regions is not None else repo.active_regions(conn)
    if not runner.plan_jobs(chosen_sources, plan_regions):
        raise HTTPException(status_code=422, detail="No chosen source covers the chosen regions")

    source_names = [s.name for s in chosen_sources]
    if not runner.start_background(
        request.app.state.settings,
        "manual",
        chosen_regions,
        source_names if sources is not None else None,
    ):
        return JSONResponse(status_code=409, content={"detail": "A run is already in progress"})
    return {"status": "started", "regions": plan_regions, "sources": source_names}


@router.post("/stop", status_code=202)
def stop_run(request: Request) -> Any:
    """Ask the running scrape to stop. It finishes the page it is loading, closes its browsers
    normally and the run is recorded as stopped. 409 if nothing is running. Asking again while it
    is stopping is harmless."""
    if not runner.is_running():
        return JSONResponse(status_code=409, content={"detail": "No run is in progress"})
    runner.request_stop()
    return {"status": "stopping"}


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
    # `progress` is None when idle, and right after a start until the worker has planned its jobs.
    running = runner.is_running()
    live = runner.progress.snapshot() if running else None
    if live is not None:
        live["stopping"] = runner.stop_requested()
    return {**runs[0], "running": running, "progress": live}


@router.get("")
def list_runs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
    region: Annotated[str | None, Query(max_length=30)] = None,
) -> list[dict[str, Any]]:
    key = check_region(region, _db(request)) if region is not None else None
    return repo.list_runs(_db(request), limit, key)
