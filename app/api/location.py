"""Manual listing location: look an address up (preview), save a hand-placed position for a
listing and its duplicates, or reset it to what the scraper found.

The preview never changes a listing: the map shows the found point, the owner may drag it
further, and only Save (PUT) stores it.
"""

import json
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.api.regions import check_region, ensure_area
from app.core.geo import LAT_MAX, LAT_MIN, LON_MAX, LON_MIN, point_in_polygon, validate_polygon
from app.core.regions import REGIONS, is_region, region_of_text
from app.db import repo
from app.db.connection import connect
from app.scraping import geocode

# SQLite INTEGER is signed 64-bit; larger ids would raise OverflowError (a 500) in sqlite3.
MAX_DB_ID = 2**63 - 1
MAX_ADDRESS = 200

router = APIRouter(prefix="/api")

_ERROR_STATUS = {"unknown": 404, "no_region": 409, "removed": 409, "not_manual": 409}


def _db(request: Request) -> sqlite3.Connection:
    return request.app.state.db


def _check_printable(text: str) -> str:
    if not text.isprintable():
        raise ValueError("must not contain control characters")
    return text


class GeocodeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=MAX_ADDRESS)
    ]
    region: Annotated[str | None, Field(max_length=30)] = None

    _printable = field_validator("address")(_check_printable)


class LocationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Strict: a JSON number (55 or 55.9), not the text "55.9". NaN/Infinity are refused too.
    lat: Annotated[float, Field(strict=True, ge=LAT_MIN, le=LAT_MAX, allow_inf_nan=False)]
    lon: Annotated[float, Field(strict=True, ge=LON_MIN, le=LON_MAX, allow_inf_nan=False)]
    address: Annotated[
        str | None, StringConstraints(strip_whitespace=True, max_length=MAX_ADDRESS)
    ] = None

    _printable = field_validator("address")(
        lambda text: text if text is None else _check_printable(text)
    )


@router.post("/geocode")
def geocode_preview(request: Request, body: GeocodeBody) -> dict[str, Any]:
    """Find an address with Nominatim (cached, 1 request/s shared with scrape runs). The region's
    town is appended when the text names none, as the scrapers do for street-only addresses.
    `in_area` says whether the point lies inside that region's current search area."""
    settings = request.app.state.settings
    # The lookup may wait for the rate limit and talk to the network; it gets its own short-lived
    # connection so the app's shared one is never held up (or shared between threads) meanwhile.
    conn = connect(settings.db_path)
    try:
        if body.region is not None and not is_region(body.region):
            raise HTTPException(status_code=422, detail="Unknown region")
        region = check_region(body.region, conn)
        query = body.address
        if region_of_text(query) is None:
            query = f"{query}, {REGIONS[region].town}"
        point = geocode.lookup(conn, query, region)
        district = REGIONS[region].district_town
        if point is None and district and query != body.address:
            # The city query missed and the text named no place: the street may be in the
            # district (Kauno r.). One more lookup, through the same 1 req/s throttle.
            point = geocode.lookup(conn, f"{body.address}, {district}", region)
        if point is None:
            raise HTTPException(status_code=404, detail="Address not found")
        ensure_area(conn, region)
        area = repo.get_default_area(conn, region)
        ring = validate_polygon(json.loads(area["geojson"]))
        return {
            "lat": point[0],
            "lon": point[1],
            "in_area": point_in_polygon(point[1], point[0], ring),
        }
    finally:
        conn.close()


@router.put("/listings/{listing_id}/location")
def set_location(
    request: Request,
    listing_id: Annotated[int, PathParam(ge=1, le=MAX_DB_ID)],
    body: LocationBody,
) -> dict[str, Any]:
    """Place the listing (and every duplicate of it) at a hand-chosen point. Scrapes keep it."""
    try:
        result = repo.set_manual_location(
            _db(request), listing_id, body.lat, body.lon, body.address or None
        )
    except repo.ManualLocationError as exc:
        raise HTTPException(status_code=_ERROR_STATUS[exc.kind], detail=str(exc)) from exc
    return {
        "id": listing_id,
        "lat": body.lat,
        "lon": body.lon,
        "manual_address": body.address or None,
        "ids": result["ids"],
        "in_area": result["in_area"],
    }


@router.delete("/listings/{listing_id}/location")
def reset_location(
    request: Request, listing_id: Annotated[int, PathParam(ge=1, le=MAX_DB_ID)]
) -> dict[str, Any]:
    """Back to the scraped position, for the listing and its duplicates."""
    try:
        result = repo.clear_manual_location(_db(request), listing_id)
    except repo.ManualLocationError as exc:
        raise HTTPException(status_code=_ERROR_STATUS[exc.kind], detail=str(exc)) from exc
    return {"id": listing_id, "ids": result["ids"]}
