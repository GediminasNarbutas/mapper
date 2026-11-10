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
        conn.execute("UPDATE areas SET is_default = 0 WHERE is_default = 1")
        cur = conn.execute(
            "INSERT INTO areas (geojson, is_default, created_at) VALUES (?, 1, ?)",
            (geojson, _now()),
        )
    return int(cur.lastrowid)  # set after INSERT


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
