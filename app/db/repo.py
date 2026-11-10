"""All SQL lives here: plain parameterized queries, no ORM."""

import json
import sqlite3
import threading
from datetime import UTC, datetime
from typing import Any

_area_write_lock = threading.Lock()


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- areas -------------------------------------------------------------------------------
# Every save inserts a NEW row and makes it the only default, so old rows are the history.
# Reverting copies an old row into a new row (instead of flipping the flag on the old one),
# which keeps the history append-only: "latest saved = default" always holds.


def get_default_area(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, geojson, created_at FROM areas WHERE is_default = 1 ORDER BY id DESC LIMIT 1"
    ).fetchone()


def get_area(conn: sqlite3.Connection, area_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, geojson, created_at FROM areas WHERE id = ?", (area_id,)
    ).fetchone()


def count_areas(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM areas").fetchone()[0]


def insert_default_area(conn: sqlite3.Connection, geojson: str) -> int:
    """Insert a new version and make it the only default, in one transaction."""
    # The app shares one connection across threadpool workers; `with conn` is per-connection,
    # so two concurrent saves could interleave and both end up default. Serialize them.
    with _area_write_lock, conn:  # commits on success, rolls back on error
        return _insert_default_area(conn, geojson)


def _insert_default_area(conn: sqlite3.Connection, geojson: str) -> int:
    conn.execute("UPDATE areas SET is_default = 0 WHERE is_default = 1")
    cur = conn.execute(
        "INSERT INTO areas (geojson, is_default, created_at) VALUES (?, 1, ?)",
        (geojson, _now()),
    )
    return int(cur.lastrowid)  # set after INSERT


def save_default_area(
    conn: sqlite3.Connection, geojson: str, ring: list[tuple[float, float]]
) -> sqlite3.Row:
    """Insert a new default area, refresh listings.in_polygon for it, and return the new row.
    All of it under one lock: the shared connection must not be used by two threads in the
    middle of this sequence (concurrent saves otherwise lost the row they had just inserted)."""
    with _area_write_lock, conn:
        area_id = _insert_default_area(conn, geojson)
        _recompute_in_polygon(conn, ring)
        row = conn.execute(
            "SELECT id, geojson, created_at FROM areas WHERE id = ?", (area_id,)
        ).fetchone()
    if row is None:  # cannot happen right after an INSERT in the same transaction
        raise RuntimeError("saved area not found")
    return row


def list_area_history(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Newest first. vertex_count excludes the closing point."""
    history = []
    for row in conn.execute(
        "SELECT id, geojson, is_default, created_at FROM areas ORDER BY id DESC"
    ):
        ring = json.loads(row["geojson"])["coordinates"][0]
        history.append(
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "vertex_count": len(ring) - 1,
                "is_default": bool(row["is_default"]),
            }
        )
    return history


# ---- scraping runs -----------------------------------------------------------------------
# The runner uses its OWN connection in its worker thread; every function here takes the
# connection it should use and commits its own work, so a crash never leaves a half-written row.


def create_run(conn: sqlite3.Connection, trigger: str) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO runs (started_at, status, trigger) VALUES (?, 'running', ?)",
            (_now(), trigger),
        )
    return int(cur.lastrowid)


def finish_run(conn: sqlite3.Connection, run_id: int, status: str) -> None:
    with conn:
        conn.execute(
            "UPDATE runs SET status = ?, finished_at = ? WHERE id = ?", (status, _now(), run_id)
        )


def fail_stale_runs(conn: sqlite3.Connection) -> int:
    """At startup no run can be alive, so rows still 'running' belong to a killed process."""
    with conn:
        cur = conn.execute(
            "UPDATE runs SET status = 'failed', finished_at = ? WHERE status = 'running'",
            (_now(),),
        )
        conn.execute(
            "UPDATE run_sources SET status = 'failed', finished_at = ?,"
            " error = 'interrupted (process stopped)' WHERE status IN ('pending', 'running')",
            (_now(),),
        )
    return cur.rowcount


def create_run_source(conn: sqlite3.Connection, run_id: int, source: str) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO run_sources (run_id, source, status, started_at)"
            " VALUES (?, ?, 'running', ?)",
            (run_id, source, _now()),
        )
    return int(cur.lastrowid)


def finish_run_source(
    conn: sqlite3.Connection,
    run_source_id: int,
    *,
    status: str,
    found: int,
    new_count: int,
    updated: int,
    price_changed: int,
    removed: int,
    error: str | None,
) -> None:
    with conn:
        conn.execute(
            "UPDATE run_sources SET status = ?, found = ?, new_count = ?, updated = ?,"
            " price_changed = ?, removed = ?, blocked = ?, error = ?, finished_at = ?"
            " WHERE id = ?",
            (
                status,
                found,
                new_count,
                updated,
                price_changed,
                removed,
                1 if status == "blocked" else 0,
                error,
                _now(),
                run_source_id,
            ),
        )


def list_runs(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    """Newest first, each with its per-source rows."""
    runs = conn.execute(
        "SELECT id, started_at, finished_at, status, trigger FROM runs ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    result = []
    for run in runs:
        sources = conn.execute(
            "SELECT source, status, found, new_count, updated, price_changed, removed, blocked,"
            " error, started_at, finished_at FROM run_sources WHERE run_id = ? ORDER BY id",
            (run["id"],),
        ).fetchall()
        result.append({**dict(run), "sources": [dict(s) for s in sources]})
    return result


# ---- listings ----------------------------------------------------------------------------

LISTING_COLUMNS = (
    "id, source, source_id, url, title, type, price, area_m2, plot_ares, rooms, address,"
    " lat, lon, geo_precision, thumbnail_path, first_seen, last_seen, removed_at,"
    " missed_runs, in_polygon"
)


def get_listing(conn: sqlite3.Connection, source: str, source_id: str) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT {LISTING_COLUMNS} FROM listings WHERE source = ? AND source_id = ?",  # noqa: S608
        (source, source_id),
    ).fetchone()


def insert_listing(conn: sqlite3.Connection, values: dict[str, Any]) -> int:
    """Insert a new listing plus its first price_history row, in one transaction."""
    now = _now()
    with conn:
        cur = conn.execute(
            "INSERT INTO listings (source, source_id, url, title, type, price, area_m2,"
            " plot_ares, rooms, address, lat, lon, geo_precision, thumbnail_path, in_polygon,"
            " first_seen, last_seen) VALUES (:source, :source_id, :url, :title, :type, :price,"
            " :area_m2, :plot_ares, :rooms, :address, :lat, :lon, :geo_precision,"
            " :thumbnail_path, :in_polygon, :now, :now)",
            {**values, "now": now},
        )
        listing_id = int(cur.lastrowid)
        if values["price"] is not None:
            conn.execute(
                "INSERT INTO price_history (listing_id, price, seen_at) VALUES (?, ?, ?)",
                (listing_id, values["price"], now),
            )
    return listing_id


def update_listing(
    conn: sqlite3.Connection, listing_id: int, values: dict[str, Any], new_price: int | None
) -> None:
    """Refresh a seen listing: new field values, last_seen, miss counter reset, removal cleared.
    A price_history row is added only when `new_price` is given (the caller saw a change)."""
    now = _now()
    with conn:
        conn.execute(
            "UPDATE listings SET url = :url, title = :title, type = :type, price = :price,"
            " area_m2 = :area_m2, plot_ares = :plot_ares, rooms = :rooms, address = :address,"
            " lat = :lat, lon = :lon, geo_precision = :geo_precision,"
            " thumbnail_path = :thumbnail_path, in_polygon = :in_polygon, last_seen = :now,"
            " missed_runs = 0, removed_at = NULL WHERE id = :id",
            {**values, "now": now, "id": listing_id},
        )
        if new_price is not None:
            conn.execute(
                "INSERT INTO price_history (listing_id, price, seen_at) VALUES (?, ?, ?)",
                (listing_id, new_price, now),
            )


def register_misses(conn: sqlite3.Connection, source: str, seen_ids: set[str], limit: int) -> int:
    """After a SUCCESSFUL, complete run of `source`: bump the miss counter of every listing
    not seen; at `limit` consecutive misses set removed_at. Returns how many were newly removed."""
    removed = 0
    with conn:
        rows = conn.execute(
            "SELECT id, source_id, missed_runs, removed_at FROM listings WHERE source = ?",
            (source,),
        ).fetchall()
        for row in rows:
            if row["source_id"] in seen_ids:
                continue
            missed = row["missed_runs"] + 1
            if missed >= limit and row["removed_at"] is None:
                conn.execute(
                    "UPDATE listings SET missed_runs = ?, removed_at = ? WHERE id = ?",
                    (missed, _now(), row["id"]),
                )
                removed += 1
            else:
                conn.execute(
                    "UPDATE listings SET missed_runs = ? WHERE id = ?", (missed, row["id"])
                )
    return removed


def recompute_in_polygon(conn: sqlite3.Connection, ring: list[tuple[float, float]]) -> int:
    """Rebuild listings.in_polygon for all rows against `ring`. Call after the area changes."""
    with _area_write_lock, conn:
        return _recompute_in_polygon(conn, ring)


def _recompute_in_polygon(conn: sqlite3.Connection, ring: list[tuple[float, float]]) -> int:
    from app.core.geo import point_in_polygon  # local import keeps repo importable standalone

    changed = 0
    for row in conn.execute("SELECT id, lat, lon, in_polygon FROM listings").fetchall():
        if row["lat"] is None or row["lon"] is None:
            continue
        inside = int(point_in_polygon(row["lon"], row["lat"], ring))
        if inside != row["in_polygon"]:
            conn.execute("UPDATE listings SET in_polygon = ? WHERE id = ?", (inside, row["id"]))
            changed += 1
    return changed
