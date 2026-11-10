"""All SQL lives here: plain parameterized queries, no ORM."""

import json
import sqlite3
import threading
from datetime import UTC, datetime
from typing import Any

_area_write_lock = threading.Lock()


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def now() -> str:
    """Current UTC time in the format stored in all timestamp columns."""
    return _now()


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
    " missed_runs, in_polygon, detail_fetched_at"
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
            " detail_fetched_at, first_seen, last_seen) VALUES (:source, :source_id, :url,"
            " :title, :type, :price, :area_m2, :plot_ares, :rooms, :address, :lat, :lon,"
            " :geo_precision, :thumbnail_path, :in_polygon, :detail_fetched_at, :now, :now)",
            {"detail_fetched_at": None, **values, "now": now},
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
            " thumbnail_path = :thumbnail_path, in_polygon = :in_polygon,"
            " detail_fetched_at = :detail_fetched_at, last_seen = :now,"
            " missed_runs = 0, removed_at = NULL WHERE id = :id",
            {"detail_fetched_at": None, **values, "now": now, "id": listing_id},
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


def recompute_groups(conn: sqlite3.Connection) -> int:
    """Cross-site dedupe (app.core.dedupe) over all active listings; writes group_id.
    Singletons and removed listings get NULL. One transaction, only changed rows are written.
    Returns how many rows changed. Meant for the runner's own connection."""
    from app.core.dedupe import group_listings

    rows = conn.execute(
        "SELECT id, source, type, price, area_m2, plot_ares, address, lat, lon, geo_precision,"
        " group_id FROM listings WHERE removed_at IS NULL"
    ).fetchall()
    groups = group_listings(rows)
    changed = 0
    with conn:
        for row in rows:
            wanted = groups.get(row["id"])
            if wanted != row["group_id"]:
                conn.execute("UPDATE listings SET group_id = ? WHERE id = ?", (wanted, row["id"]))
                changed += 1
        # Listings that went away since the last run leave their group too.
        cur = conn.execute(
            "UPDATE listings SET group_id = NULL"
            " WHERE removed_at IS NOT NULL AND group_id IS NOT NULL"
        )
        changed += cur.rowcount
    return changed


def group_members(conn: sqlite3.Connection, group_id: int) -> list[sqlite3.Row]:
    """The active members of one group, oldest first, with the columns link_strength reads."""
    return conn.execute(
        "SELECT id, source, type, price, area_m2, plot_ares, address, lat, lon, geo_precision"
        " FROM listings WHERE group_id = ? AND removed_at IS NULL ORDER BY id",
        (group_id,),
    ).fetchall()


def get_group_id(conn: sqlite3.Connection, listing_id: int) -> int | None:
    row = conn.execute("SELECT group_id FROM listings WHERE id = ?", (listing_id,)).fetchone()
    return row["group_id"] if row else None


def _group_sources(conn: sqlite3.Connection) -> dict[int, list[str]]:
    """{group_id: sources of its active members}, oldest member first. Caller holds the lock."""
    rows = conn.execute(
        "SELECT group_id, source FROM listings"
        " WHERE group_id IS NOT NULL AND removed_at IS NULL ORDER BY id"
    ).fetchall()
    result: dict[int, list[str]] = {}
    for row in rows:
        result.setdefault(row["group_id"], []).append(row["source"])
    return result


# ---- listings for the UI -----------------------------------------------------------------
# Read-only queries behind /api/listings. WHERE clauses are assembled from the fixed fragments
# below and every value is a bound parameter; user input never becomes SQL text.

# Effective "price alerts ignored": the listing itself, or any ACTIVE member of its group, has the
# flag. Group ids are recomputed after every run, so this rule (rather than copying the flag
# onto members) is what lets later members inherit it and survive id churn.
_IGNORED_SQL = (
    "(l.price_alerts_ignored_at IS NOT NULL OR (l.group_id IS NOT NULL AND EXISTS ("
    "SELECT 1 FROM listings g WHERE g.group_id = l.group_id AND g.removed_at IS NULL"
    " AND g.price_alerts_ignored_at IS NOT NULL)))"
)

# previous_price = the most recent history price that differs from the current one. Looking at
# "differs from now" (not "the row before the last") makes 100 -> 90 -> 100 a non-drop.
_UI_COLUMNS = (
    "l.id, l.source, l.url, l.title, l.type, l.price, l.area_m2, l.plot_ares, l.rooms,"  # noqa: S608 - constant fragments only
    " l.address, l.lat, l.lon, l.geo_precision, l.thumbnail_path, l.first_seen, l.last_seen,"
    " l.removed_at, l.group_id,"
    " " + _IGNORED_SQL + " AS price_alerts_ignored,"
    " (SELECT ph.price FROM price_history ph WHERE ph.listing_id = l.id AND ph.price != l.price"
    "  ORDER BY ph.id DESC LIMIT 1) AS previous_price"
)


# A listing is its group's representative when no other active member of the group INSIDE the
# area beats it: exact positions first, then geocoded, then the rest; ties go to the oldest
# (lowest id). Members outside the area never represent, so a group is visible when any active
# member is inside. Used together with `l.in_polygon = 1` on the listing itself.
_IS_REPRESENTATIVE = (
    "(l.group_id IS NULL OR NOT EXISTS (SELECT 1 FROM listings m WHERE m.group_id = l.group_id"
    " AND m.removed_at IS NULL AND m.in_polygon = 1 AND m.id != l.id AND"
    " (CASE m.geo_precision WHEN 'exact' THEN 0 WHEN 'geocoded' THEN 1 ELSE 2 END, m.id) <"
    " (CASE l.geo_precision WHEN 'exact' THEN 0 WHEN 'geocoded' THEN 1 ELSE 2 END, l.id)))"
)


def list_listings(
    conn: sqlite3.Connection,
    *,
    price_min: int | None = None,
    price_max: int | None = None,
    types: tuple[str, ...] = (),
    area_min: float | None = None,
    area_max: float | None = None,
    plot_min: float | None = None,
    plot_max: float | None = None,
    sources: tuple[str, ...] = (),
    status: str = "all",
    include_removed: bool = False,
    since: str | None = None,
    group_by: bool = False,
    limit: int = 5000,
) -> list[dict[str, Any]]:
    """Listings inside the default area (in_polygon = 1), filtered. `since` is an ISO timestamp
    in the DB's own format; only listings first seen after it are returned.

    group_by: show one row per duplicate group, its representative: among the active members
    inside the area, the best position precision, then the oldest. A group is visible when any
    active member is inside. Filters apply to that representative row only: a group matches
    when its representative does.

    Every row carries group_size and group_sources (the sources of ALL active members of its
    group, outside the area too), read under the same lock as the rows themselves."""
    where = ["l.in_polygon = 1"]
    if group_by:
        where.append(_IS_REPRESENTATIVE)
    params: list[Any] = []
    ranges = (
        ("l.price", price_min, price_max),
        ("l.area_m2", area_min, area_max),
        ("l.plot_ares", plot_min, plot_max),
    )
    for column, low, high in ranges:
        if low is not None:
            where.append(f"{column} >= ?")
            params.append(low)
        if high is not None:
            where.append(f"{column} <= ?")
            params.append(high)
    if types:
        where.append("l.type IN (" + ",".join("?" * len(types)) + ")")
        params.extend(types)
    if sources:
        where.append("l.source IN (" + ",".join("?" * len(sources)) + ")")
        params.extend(sources)
    if since is not None:
        where.append("l.first_seen > ?")
        params.append(since)
    if status == "removed":
        where.append("l.removed_at IS NOT NULL")
    elif not include_removed:
        where.append("l.removed_at IS NULL")
    # previous_price / price_alerts_ignored are computed columns, so those tests sit one level out.
    # ignored / not_ignored keep the default removed-exclusion above (include_removed adds them).
    outer = {
        "price_dropped": " WHERE previous_price > price",
        "ignored": " WHERE price_alerts_ignored = 1",
        "not_ignored": " WHERE price_alerts_ignored = 0",
    }.get(status, "")
    sql = (
        f"SELECT * FROM (SELECT {_UI_COLUMNS} FROM listings l WHERE "  # noqa: S608
        + " AND ".join(where)
        + f"){outer} ORDER BY id LIMIT ?"
    )
    params.append(limit)
    with _area_write_lock:  # see get_listing_detail
        rows = [dict(r) for r in conn.execute(sql, params)]
        sources_by_group = _group_sources(conn)
    for row in rows:
        group = sources_by_group.get(row["group_id"]) or [row["source"]]
        row["group_size"] = len(group)
        row["group_sources"] = group
    return rows


def get_listing_detail(conn: sqlite3.Connection, listing_id: int) -> dict[str, Any] | None:
    """One listing with its full price history and the listings sharing its group_id (itself
    included; just itself while ungrouped). Several statements on the shared connection, so
    they run under the same lock that serializes area saves: no half-written state is read."""
    with _area_write_lock:
        row = conn.execute(
            f"SELECT {_UI_COLUMNS} FROM listings l WHERE l.id = ?",  # noqa: S608
            (listing_id,),
        ).fetchone()
        if row is None:
            return None
        history = conn.execute(
            "SELECT price, seen_at FROM price_history WHERE listing_id = ? ORDER BY id",
            (listing_id,),
        ).fetchall()
        if row["group_id"] is None:
            group = [row]
        else:
            group = conn.execute(
                f"SELECT {_UI_COLUMNS} FROM listings l WHERE l.group_id = ? ORDER BY l.id",  # noqa: S608
                (row["group_id"],),
            ).fetchall()
    return {
        **dict(row),
        "price_history": [dict(h) for h in history],
        "group": [dict(g) for g in group],
    }


def set_price_alerts_ignored(conn: sqlite3.Connection, listing_id: int, ignored: bool) -> bool:
    """Mute (or unmute) price-drop alerts for the listing's whole group, in one transaction.
    Muting stamps the listing and every current group member (keeping older stamps); unmuting
    clears all of them, so the effective flag really turns off. Returns False for an unknown id."""
    with _area_write_lock, conn:
        row = conn.execute("SELECT group_id FROM listings WHERE id = ?", (listing_id,)).fetchone()
        if row is None:
            return False
        group_id = row["group_id"]
        if ignored:
            conn.execute(
                "UPDATE listings SET price_alerts_ignored_at = COALESCE(price_alerts_ignored_at, ?)"
                " WHERE id = ? OR (? IS NOT NULL AND group_id = ? AND removed_at IS NULL)",
                (_now(), listing_id, group_id, group_id),
            )
        else:
            conn.execute(
                "UPDATE listings SET price_alerts_ignored_at = NULL"
                " WHERE id = ? OR (? IS NOT NULL AND group_id = ?)",
                (listing_id, group_id, group_id),
            )
    return True


def is_price_alerts_ignored(conn: sqlite3.Connection, listing_id: int) -> bool:
    """Effective flag (own or any active group member's) for one listing."""
    with _area_write_lock:
        row = conn.execute(
            f"SELECT {_IGNORED_SQL} AS ignored FROM listings l WHERE l.id = ?",  # noqa: S608
            (listing_id,),
        ).fetchone()
    return bool(row["ignored"]) if row else False
