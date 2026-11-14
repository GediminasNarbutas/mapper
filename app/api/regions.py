"""Regions: the list, the selected one (server-remembered), and the per-region daily-scrape switch.

Selecting a region for the first time activates it (it joins the daily scrape) and creates its
starting search area from the bundled draft polygon.
"""

import json
import logging
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, StrictBool

from app.core.regions import REGIONS, is_region
from app.db import repo

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/regions")


def _db(request: Request) -> sqlite3.Connection:
    return request.app.state.db


def check_region(key: str | None, conn: sqlite3.Connection) -> str:
    """The region key from a query parameter: unknown values are a 422, None means the
    server-side selected region."""
    if key is None:
        return repo.get_selected_region(conn)
    if not is_region(key):
        raise HTTPException(status_code=422, detail="Unknown region")
    return key


def ensure_area(conn: sqlite3.Connection, key: str) -> None:
    """Create the region's first area from its seed file if it has none yet. A broken seed is a
    server problem (500 with a clear message), and nothing is written."""
    try:
        repo.ensure_seed_area(conn, key)
    except (OSError, ValueError, KeyError) as exc:
        logger.error("event=seed_unusable region=%s error=%s", key, exc)
        raise HTTPException(
            status_code=500, detail=f"Seed polygon of region {key} is unusable"
        ) from exc


def _area_json(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    ensure_area(conn, key)
    row = repo.get_default_area(conn, key)
    if row is None:  # cannot happen right after ensure_area
        raise HTTPException(status_code=404, detail="No area defined")
    return {"id": row["id"], "created_at": row["created_at"], "geojson": json.loads(row["geojson"])}


def _describe(key: str, states: dict[str, dict[str, Any]], selected: str) -> dict[str, Any]:
    region = REGIONS[key]
    state = states.get(key, {})
    return {
        "key": key,
        "name": region.name,
        "lat": region.lat,
        "lon": region.lon,
        "zoom": region.zoom,
        "active": bool(state.get("active", False)),
        "has_area": bool(state.get("has_area", False)),
        "listing_count": state.get("listing_count", 0),
        "selected": key == selected,
    }


@router.get("")
def list_regions(request: Request) -> list[dict[str, Any]]:
    conn = _db(request)
    states = repo.region_states(conn)
    selected = repo.get_selected_region(conn)
    return [_describe(key, states, selected) for key in REGIONS]


class SelectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region: str


@router.get("/selected")
def get_selected(request: Request) -> dict[str, Any]:
    conn = _db(request)
    key = repo.get_selected_region(conn)
    return {"region": key, "area": _area_json(conn, key)}


@router.put("/selected")
def put_selected(request: Request, body: SelectBody) -> dict[str, Any]:
    conn = _db(request)
    if not is_region(body.region):
        raise HTTPException(status_code=422, detail="Unknown region")
    area = _area_json(conn, body.region)  # first: a broken seed must leave no trace
    newly_activated = repo.activate_if_new(conn, body.region)
    repo.set_selected_region(conn, body.region)
    states = repo.region_states(conn)
    return {
        "region": body.region,
        "newly_activated": newly_activated,
        "active": states[body.region]["active"],
        "area": area,
    }


class ActiveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: StrictBool


@router.put("/{key}/active")
def put_active(
    request: Request,
    key: Annotated[str, PathParam(max_length=30)],
    body: ActiveBody,
) -> dict[str, Any]:
    if not is_region(key):
        raise HTTPException(status_code=404, detail="Unknown region")
    if not repo.set_region_active(_db(request), key, body.active):
        raise HTTPException(status_code=409, detail="At least one region must stay active")
    return {"region": key, "active": body.active}
