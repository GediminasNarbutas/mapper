"""Search-area polygon per region: current version, save a new version, history, revert, reset
to the region's bundled default polygon.

Every endpoint takes an optional `region` query parameter (default: the selected region).
"""

import json
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi import Path as PathParam

from app.api.regions import check_region, ensure_area
from app.core.geo import InvalidPolygon, ring_to_geojson, validate_polygon
from app.core.regions import default_polygon
from app.db import repo

# SQLite INTEGER is signed 64-bit; larger ids would raise OverflowError (a 500) in sqlite3.
MAX_DB_ID = 2**63 - 1

router = APIRouter(prefix="/api/area")
RegionParam = Annotated[str | None, Query(max_length=30)]


def _db(request: Request) -> sqlite3.Connection:
    return request.app.state.db


def _as_response(row: sqlite3.Row) -> dict[str, Any]:
    return {"id": row["id"], "created_at": row["created_at"], "geojson": json.loads(row["geojson"])}


def _save(conn: sqlite3.Connection, geojson: Any, region: str) -> dict[str, Any]:
    try:
        ring = validate_polygon(geojson)
    except InvalidPolygon as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    ensure_area(conn, region)  # the seed becomes version 1, so history keeps it
    # Store our own normalized geometry (closed ring, floats only), never the raw client JSON.
    # Also refreshes that region's listings.in_polygon (a cache of "inside the default area").
    row = repo.save_default_area(conn, json.dumps(ring_to_geojson(ring)), ring, region)
    return _as_response(row)


@router.get("")
def get_area(request: Request, region: RegionParam = None) -> dict[str, Any]:
    conn = _db(request)
    key = check_region(region, conn)
    ensure_area(conn, key)
    row = repo.get_default_area(conn, key)
    if row is None:
        raise HTTPException(status_code=404, detail="No area defined")
    return _as_response(row)


@router.put("")
def put_area(
    request: Request, geometry: Annotated[Any, Body()], region: RegionParam = None
) -> dict[str, Any]:
    # Body is typed Any so malformed shapes reach validate_polygon and get one clear message.
    conn = _db(request)
    return _save(conn, geometry, check_region(region, conn))


@router.post("/reset")
def reset_area(request: Request, region: RegionParam = None) -> dict[str, Any]:
    """Save the region's bundled polygon as a new version. Existing installs keep the polygon
    they saved when a seed grows (e.g. Kaunas + Kauno r.); this is how they pick up the new
    one. Earlier versions stay in the history."""
    conn = _db(request)
    key = check_region(region, conn)
    try:
        seed = default_polygon(key)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"Seed polygon of region {key} is unusable"
        ) from exc
    return _save(conn, seed, key)


@router.get("/history")
def area_history(request: Request, region: RegionParam = None) -> list[dict[str, Any]]:
    conn = _db(request)
    key = check_region(region, conn)
    ensure_area(conn, key)
    return repo.list_area_history(conn, key)


@router.post("/revert/{area_id}")
def revert_area(
    request: Request,
    area_id: Annotated[int, PathParam(ge=1, le=MAX_DB_ID)],
    region: RegionParam = None,
) -> dict[str, Any]:
    conn = _db(request)
    key = check_region(region, conn)
    old = repo.get_area(conn, area_id, key)  # a version of ANOTHER region is simply unknown here
    if old is None:
        raise HTTPException(status_code=404, detail="Unknown area version")
    return _save(conn, json.loads(old["geojson"]), key)
