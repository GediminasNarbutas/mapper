"""Listings for the map and list (read-only), plus the source list for the filter UI.

Scraped fields are untrusted. The two that become links or image paths (url, thumbnail_path)
are sanitized here, once, so the frontend can only ever receive a safe value or null.
"""

import sqlite3
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

from app.api.regions import check_region
from app.core.urls import is_https_on_domain
from app.db import repo
from app.scraping.sources import ALL_SOURCES, enabled_sources

# SQLite INTEGER is signed 64-bit; larger ids would raise OverflowError (a 500) in sqlite3.
MAX_DB_ID = 2**63 - 1
MAX_PRICE = 10**10  # EUR; far above any listing, far below sqlite's integer limit
MAX_AREA = 10**7  # m2 or ares

ListingType = Literal["apartment", "house", "land"]
Status = Literal["all", "new", "price_dropped", "removed", "not_ignored", "ignored"]
SourceName = Annotated[str, Query(max_length=50)]

router = APIRouter(prefix="/api")


def _db(request: Request) -> sqlite3.Connection:
    return request.app.state.db


def safe_url(source: str, url: str | None) -> str | None:
    """Only https links on the source's own domain (or a subdomain) are passed on.
    Blocks javascript:/data: URLs and links a hostile page could have injected."""
    registered = ALL_SOURCES.get(source)
    if registered is None or not url:
        return None
    return url if is_https_on_domain(url, registered.domain) else None


def thumbnail_url(path: str | None) -> str | None:
    """thumbnail_path is relative to data/thumbnails. /thumbs serves exactly that folder;
    an odd-looking path is dropped rather than trusted."""
    if not path or path.startswith(("/", "\\")) or "\\" in path:
        return None
    if any(part in ("", ".", "..") for part in path.split("/")):
        return None
    return "/thumbs/" + quote(path)


def _public(row: dict[str, Any]) -> dict[str, Any]:
    price, previous = row["price"], row["previous_price"]
    return {
        "id": row["id"],
        "source": row["source"],
        "title": row["title"],
        "type": row["type"],
        "price": price,
        "previous_price": previous,
        "price_dropped": price is not None and previous is not None and previous > price,
        "area_m2": row["area_m2"],
        "plot_ares": row["plot_ares"],
        "rooms": row["rooms"],
        "address": row["address"],
        "lat": row["lat"],
        "lon": row["lon"],
        # Hand-placed positions are stored as 'exact'; the UI is told they are manual.
        "geo_precision": "manual" if row["location_manual_at"] else row["geo_precision"],
        "location_manual": row["location_manual_at"] is not None,
        "manual_address": row["manual_address"],
        "thumbnail_url": thumbnail_url(row["thumbnail_path"]),
        "url": safe_url(row["source"], row["url"]),
        "first_seen": row["first_seen"],
        "last_seen": row["last_seen"],
        "removed_at": row["removed_at"],
        # Why the link check removed it ("HTTP 404", "marker: parduota", ...); None otherwise.
        "gone_reason": row["gone_reason"],
        "link_checked_at": row["link_checked_at"],
        "group_id": row["group_id"],
        "price_alerts_ignored": bool(row["price_alerts_ignored"]),
        "region": row["region"],
    }


def _normalize_since(value: str) -> str:
    """Accept any ISO-8601 timestamp (JS toISOString has milliseconds) and convert it to the
    DB's own text format so the string comparison in SQL is correct."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="since must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@router.get("/listings")
def list_listings(
    request: Request,
    price_min: Annotated[int | None, Query(ge=0, le=MAX_PRICE)] = None,
    price_max: Annotated[int | None, Query(ge=0, le=MAX_PRICE)] = None,
    type: Annotated[list[ListingType] | None, Query(max_length=3)] = None,  # noqa: A002
    # area_* filter living area in m2 (apartments/houses); plot_* filter plot size in ares
    # (land and houses). They are separate because the two units are not comparable.
    area_min: Annotated[float | None, Query(ge=0, le=MAX_AREA)] = None,
    area_max: Annotated[float | None, Query(ge=0, le=MAX_AREA)] = None,
    plot_min: Annotated[float | None, Query(ge=0, le=MAX_AREA)] = None,
    plot_max: Annotated[float | None, Query(ge=0, le=MAX_AREA)] = None,
    source: Annotated[list[SourceName] | None, Query(max_length=50)] = None,
    status: Status = "all",
    include_removed: bool = False,
    # Needed for status=new: only listings first seen after this instant. The browser sends its
    # own "last visit" timestamp. Also usable on its own as a plain filter.
    since: Annotated[str | None, Query(max_length=40)] = None,
    # One row per duplicate group (same property on several sites) instead of one per ad.
    group_by: bool = True,
    limit: Annotated[int, Query(ge=1, le=10000)] = 5000,
    # Which region's listings (default: the selected region). Only that region's own area applies.
    region: Annotated[str | None, Query(max_length=30)] = None,
) -> list[dict[str, Any]]:
    """Listings of one region inside its current search area. Removed ones are hidden unless
    status=removed or include_removed=true.

    status=ignored / not_ignored filter on the effective "price alerts ignored" flag (the listing
    or any active member of its group has it); they keep the default removed-exclusion.

    With group_by (default) a group of duplicates is one item: its representative (among the
    members inside the area: best position precision, then oldest), plus group_size and
    group_sources. Filters are evaluated on the representative, so e.g. a price filter looks at
    the representative's price. With group_by=false every ad is returned;
    group_size/group_sources still describe its group."""
    for low, high, name in (
        (price_min, price_max, "price"),
        (area_min, area_max, "area"),
        (plot_min, plot_max, "plot"),
    ):
        if low is not None and high is not None and low > high:
            raise HTTPException(status_code=422, detail=f"{name}_min is greater than {name}_max")
    if status == "new" and since is None:
        raise HTTPException(status_code=422, detail="status=new requires since")
    region_key = check_region(region, _db(request))
    rows = repo.list_listings(
        _db(request),
        region=region_key,
        price_min=price_min,
        price_max=price_max,
        types=tuple(dict.fromkeys(type or ())),
        area_min=area_min,
        area_max=area_max,
        plot_min=plot_min,
        plot_max=plot_max,
        sources=tuple(dict.fromkeys(source or ())),
        status=status,
        include_removed=include_removed,
        since=_normalize_since(since) if since is not None else None,
        group_by=group_by,
        limit=limit,
    )
    return [
        {**_public(row), "group_size": row["group_size"], "group_sources": row["group_sources"]}
        for row in rows
    ]


@router.get("/listings/{listing_id}")
def get_listing(
    request: Request, listing_id: Annotated[int, PathParam(ge=1, le=MAX_DB_ID)]
) -> dict[str, Any]:
    detail = repo.get_listing_detail(_db(request), listing_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Unknown listing")
    return {
        **_public(detail),
        "price_history": detail["price_history"],
        # Same listing from other sites (set by the dedupe pass after each run); includes itself.
        "group": [_public(g) for g in detail["group"]],
    }


class PriceAlertsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ignored: StrictBool  # a real JSON true/false, not "yes" or 1


class BulkPriceAlertsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # 2000 ids is about 20 KB of JSON, well under the request size limit (security.py).
    ids: Annotated[
        list[Annotated[StrictInt, Field(ge=1, le=MAX_DB_ID)]], Field(min_length=1, max_length=2000)
    ]
    ignored: StrictBool


@router.put("/listings/price-alerts")
def set_price_alerts_many(request: Request, body: BulkPriceAlertsBody) -> dict[str, Any]:
    """Mute/unmute price-drop alerts for many listings at once (each applies to its whole
    duplicate group, like the single toggle). All or nothing; unknown ids are skipped."""
    updated = repo.set_price_alerts_ignored_many(_db(request), body.ids, body.ignored)
    return {"updated": updated, "price_alerts_ignored": body.ignored}


@router.put("/listings/{listing_id}/price-alerts")
def set_price_alerts(
    request: Request,
    listing_id: Annotated[int, PathParam(ge=1, le=MAX_DB_ID)],
    body: PriceAlertsBody,
) -> dict[str, Any]:
    """Mute/unmute price-drop Discord alerts for the listing's whole duplicate group."""
    if not repo.set_price_alerts_ignored(_db(request), listing_id, body.ignored):
        raise HTTPException(status_code=404, detail="Unknown listing")
    return {"id": listing_id, "price_alerts_ignored": body.ignored}


class DuplicatesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: Annotated[
        list[Annotated[StrictInt, Field(ge=1, le=MAX_DB_ID)]], Field(min_length=2, max_length=50)
    ]

    @field_validator("ids")
    @classmethod
    def _unique(cls, ids: list[int]) -> list[int]:
        if len(set(ids)) != len(ids):
            raise ValueError("ids must be unique")
        return ids


_MANUAL_ERROR_STATUS = {"unknown": 404, "invalid": 422, "not_grouped": 409}


@router.post("/listings/duplicates")
def mark_duplicates(request: Request, body: DuplicatesBody) -> dict[str, Any]:
    """Merge listings (and their current groups) into one group by hand. Same region only; two
    ads of the same site may be merged. The decision survives later scrape runs."""
    try:
        return repo.mark_duplicates(_db(request), body.ids)
    except repo.ManualDedupeError as exc:
        raise HTTPException(status_code=_MANUAL_ERROR_STATUS[exc.kind], detail=str(exc)) from exc


@router.post("/listings/{listing_id}/split")
def split_listing(
    request: Request, listing_id: Annotated[int, PathParam(ge=1, le=MAX_DB_ID)]
) -> dict[str, Any]:
    """ "Not the same property": take the listing out of its group for good."""
    try:
        repo.split_listing(_db(request), listing_id)
    except repo.ManualDedupeError as exc:
        raise HTTPException(status_code=_MANUAL_ERROR_STATUS[exc.kind], detail=str(exc)) from exc
    return {"id": listing_id, "group_id": None}


@router.get("/sources")
def list_sources(request: Request) -> list[dict[str, Any]]:
    enabled_list = enabled_sources(request.app.state.settings)
    enabled = {s.name for s in enabled_list}
    # Enabled sources outside the registry (only the e2e fake-block hook) must be listed too:
    # the scrape menu offers exactly this list.
    known = {**ALL_SOURCES, **{s.name: s for s in enabled_list}}
    return [
        {
            "name": s.name,
            "domain": s.domain,
            "enabled": s.name in enabled,
            "regions": sorted(s.regions),
            "region_agnostic": bool(getattr(s, "region_agnostic", False)),
        }
        for s in known.values()
    ]
