"""Search-area polygon: current version, save a new version, history, revert."""

import json
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi import Path as PathParam

from app.core.geo import InvalidPolygon, ring_to_geojson, validate_polygon
from app.db import repo

# SQLite INTEGER is signed 64-bit; larger ids would raise OverflowError (a 500) in sqlite3.
MAX_DB_ID = 2**63 - 1

router = APIRouter(prefix="/api/area")


def _db(request: Request) -> sqlite3.Connection:
    return request.app.state.db


def _as_response(row: sqlite3.Row) -> dict[str, Any]:
    return {"id": row["id"], "created_at": row["created_at"], "geojson": json.loads(row["geojson"])}


def _save(conn: sqlite3.Connection, geojson: Any) -> dict[str, Any]:
    try:
        ring = validate_polygon(geojson)
    except InvalidPolygon as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Store our own normalized geometry (closed ring, floats only), never the raw client JSON.
    area_id = repo.insert_default_area(conn, json.dumps(ring_to_geojson(ring)))
    row = repo.get_area(conn, area_id)
    if row is None:  # cannot happen right after an INSERT
        raise RuntimeError("saved area not found")
    return _as_response(row)


@router.get("")
def get_area(request: Request) -> dict[str, Any]:
    row = repo.get_default_area(_db(request))
    if row is None:
        raise HTTPException(status_code=404, detail="No area defined")
    return _as_response(row)


@router.put("")
def put_area(request: Request, geometry: Annotated[Any, Body()]) -> dict[str, Any]:
    # Body is typed Any so malformed shapes reach validate_polygon and get one clear message.
    return _save(_db(request), geometry)


@router.get("/history")
def area_history(request: Request) -> list[dict[str, Any]]:
    return repo.list_area_history(_db(request))


@router.post("/revert/{area_id}")
def revert_area(
    request: Request, area_id: Annotated[int, PathParam(ge=1, le=MAX_DB_ID)]
) -> dict[str, Any]:
    conn = _db(request)
    old = repo.get_area(conn, area_id)
    if old is None:
        raise HTTPException(status_code=404, detail="Unknown area version")
    return _save(conn, json.loads(old["geojson"]))
