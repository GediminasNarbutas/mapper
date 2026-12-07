"""All SQL lives here: plain parameterized queries, no ORM."""

import json
import sqlite3
import threading
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.regions import DEFAULT_REGION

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


def get_default_area(conn: sqlite3.Connection, region: str = "palanga") -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, geojson, created_at FROM areas WHERE is_default = 1 AND region = ?"
        " ORDER BY id DESC LIMIT 1",
        (region,),
    ).fetchone()


def get_area(
    conn: sqlite3.Connection, area_id: int, region: str | None = None
) -> sqlite3.Row | None:
    """One area version; with `region` only if it belongs to that region."""
    if region is None:
        return conn.execute(
            "SELECT id, geojson, created_at FROM areas WHERE id = ?", (area_id,)
        ).fetchone()
    return conn.execute(
        "SELECT id, geojson, created_at FROM areas WHERE id = ? AND region = ?",
        (area_id, region),
    ).fetchone()


def count_areas(conn: sqlite3.Connection, region: str | None = None) -> int:
    if region is None:
        return conn.execute("SELECT COUNT(*) FROM areas").fetchone()[0]
    return conn.execute("SELECT COUNT(*) FROM areas WHERE region = ?", (region,)).fetchone()[0]


def insert_default_area(conn: sqlite3.Connection, geojson: str, region: str = "palanga") -> int:
    """Insert a new version and make it the region's only default, in one transaction."""
    # The app shares one connection across threadpool workers; `with conn` is per-connection,
    # so two concurrent saves could interleave and both end up default. Serialize them.
    with _area_write_lock, conn:  # commits on success, rolls back on error
        return _insert_default_area(conn, geojson, region)


def _insert_default_area(conn: sqlite3.Connection, geojson: str, region: str) -> int:
    conn.execute("UPDATE areas SET is_default = 0 WHERE is_default = 1 AND region = ?", (region,))
    cur = conn.execute(
        "INSERT INTO areas (geojson, is_default, created_at, region) VALUES (?, 1, ?, ?)",
        (geojson, _now(), region),
    )
    return int(cur.lastrowid)  # set after INSERT


def ensure_region_area(conn: sqlite3.Connection, region: str, seed_geojson: str) -> None:
    """Create the region's first area from its seed file on first access (no-op afterwards)."""
    with _area_write_lock, conn:
        if conn.execute("SELECT 1 FROM areas WHERE region = ? LIMIT 1", (region,)).fetchone():
            return
        _insert_default_area(conn, seed_geojson, region)


def ensure_seed_area(conn: sqlite3.Connection, region: str) -> None:
    """ensure_region_area with the region's bundled draft polygon as the seed."""
    from app.core.geo import ring_to_geojson, validate_polygon
    from app.core.regions import default_polygon

    seed = json.dumps(ring_to_geojson(validate_polygon(default_polygon(region))))
    ensure_region_area(conn, region, seed)


def save_default_area(
    conn: sqlite3.Connection,
    geojson: str,
    ring: list[tuple[float, float]],
    region: str = "palanga",
) -> sqlite3.Row:
    """Insert a new default area for `region`, refresh that region's listings.in_polygon, and
    return the new row. All of it under one lock: the shared connection must not be used by two
    threads in the middle of this sequence (concurrent saves otherwise lost the row they had just
    inserted)."""
    with _area_write_lock, conn:
        area_id = _insert_default_area(conn, geojson, region)
        _recompute_in_polygon(conn, ring, region)
        row = conn.execute(
            "SELECT id, geojson, created_at FROM areas WHERE id = ?", (area_id,)
        ).fetchone()
    if row is None:  # cannot happen right after an INSERT in the same transaction
        raise RuntimeError("saved area not found")
    return row


def list_area_history(conn: sqlite3.Connection, region: str = "palanga") -> list[dict[str, Any]]:
    """Newest first. vertex_count excludes the closing point."""
    history = []
    for row in conn.execute(
        "SELECT id, geojson, is_default, created_at FROM areas WHERE region = ? ORDER BY id DESC",
        (region,),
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


# ---- regions -----------------------------------------------------------------------------
# `regions` holds only the activation state; names, centres and seeds live in app.core.regions.


def active_regions(conn: sqlite3.Connection) -> list[str]:
    """Active region keys in registry order (the scrape order)."""
    from app.core.regions import REGION_KEYS

    with _area_write_lock:
        rows = conn.execute("SELECT key FROM regions WHERE active = 1").fetchall()
    active = {r["key"] for r in rows}
    return [k for k in REGION_KEYS if k in active]


def region_states(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """{key: {active, activated_at, has_area, listing_count}} for every region with any state."""
    with _area_write_lock:
        states: dict[str, dict[str, Any]] = {}
        for row in conn.execute("SELECT key, active, activated_at FROM regions"):
            states[row["key"]] = {
                "active": bool(row["active"]),
                "activated_at": row["activated_at"],
            }
        has_area = {r["region"] for r in conn.execute("SELECT DISTINCT region FROM areas")}
        counts = {
            r["region"]: r["n"]
            for r in conn.execute(
                "SELECT region, COUNT(*) AS n FROM listings"
                " WHERE in_polygon = 1 AND removed_at IS NULL AND region IS NOT NULL"
                " GROUP BY region"
            )
        }
    for key in set(states) | has_area | set(counts):
        state = states.setdefault(key, {"active": False, "activated_at": None})
        state["has_area"] = key in has_area
        state["listing_count"] = counts.get(key, 0)
    return states


def set_region_active(conn: sqlite3.Connection, region: str, active: bool) -> bool:
    """Switch a region on/off. Returns False (and changes nothing) when it would leave no active
    region. Activating stamps activated_at once."""
    with _area_write_lock, conn:
        if not active:
            others = conn.execute(
                "SELECT COUNT(*) FROM regions WHERE active = 1 AND key != ?", (region,)
            ).fetchone()[0]
            if others == 0:
                return False
        conn.execute("INSERT OR IGNORE INTO regions (key, active) VALUES (?, 0)", (region,))
        conn.execute(
            "UPDATE regions SET active = ?,"
            " activated_at = CASE WHEN ? = 1 AND activated_at IS NULL THEN ? ELSE activated_at END"
            " WHERE key = ?",
            (int(active), int(active), _now(), region),
        )
    return True


def activate_if_new(conn: sqlite3.Connection, region: str) -> bool:
    """First selection of a region activates it. Returns True when it just became active (never
    for a region that was activated before, even if it was switched off on purpose since)."""
    with _area_write_lock, conn:
        row = conn.execute("SELECT activated_at FROM regions WHERE key = ?", (region,)).fetchone()
        if row is not None and row["activated_at"] is not None:
            return False
        conn.execute(
            "INSERT INTO regions (key, active, activated_at) VALUES (?, 1, ?)"
            " ON CONFLICT(key) DO UPDATE SET active = 1, activated_at = excluded.activated_at",
            (region, _now()),
        )
    return True


def get_selected_region(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM app_state WHERE key = 'selected_region'").fetchone()
    return row["value"] if row and row["value"] else DEFAULT_REGION


def set_selected_region(conn: sqlite3.Connection, region: str) -> None:
    with _area_write_lock, conn:
        conn.execute(
            "INSERT INTO app_state (key, value) VALUES ('selected_region', ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (region,),
        )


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


def create_run_source(
    conn: sqlite3.Connection,
    run_id: int,
    source: str,
    region: str | None = None,
    status: str = "running",
) -> int:
    """A job's row. The runner creates all rows up front as 'pending' (no start time yet) and
    flips each to 'running' with start_run_source when its turn comes."""
    with conn:
        cur = conn.execute(
            "INSERT INTO run_sources (run_id, source, status, started_at, region)"
            " VALUES (?, ?, ?, ?, ?)",
            (run_id, source, status, _now() if status == "running" else None, region),
        )
    return int(cur.lastrowid)


def start_run_source(conn: sqlite3.Connection, run_source_id: int) -> None:
    with conn:
        conn.execute(
            "UPDATE run_sources SET status = 'running', started_at = ? WHERE id = ?",
            (_now(), run_source_id),
        )


def close_open_run_sources(conn: sqlite3.Connection, run_id: int, error: str) -> int:
    """A run that ends abnormally must not leave its jobs 'pending'/'running' forever."""
    with conn:
        cur = conn.execute(
            "UPDATE run_sources SET status = 'failed', finished_at = ?, error = ?"
            " WHERE run_id = ? AND status IN ('pending', 'running')",
            (_now(), error, run_id),
        )
    return cur.rowcount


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
    links_gone: int = 0,
) -> None:
    with conn:
        conn.execute(
            "UPDATE run_sources SET status = ?, found = ?, new_count = ?, updated = ?,"
            " price_changed = ?, removed = ?, blocked = ?, error = ?, finished_at = ?,"
            " links_gone = ? WHERE id = ?",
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
                links_gone,
                run_source_id,
            ),
        )


def list_runs(
    conn: sqlite3.Connection, limit: int, region: str | None = None
) -> list[dict[str, Any]]:
    """Newest first, each with its per-source rows. With `region`, only runs that scraped it
    (a run row for that region exists); their rows of other regions are still included, the
    caller picks what to show."""
    if region is None:
        runs = conn.execute(
            "SELECT id, started_at, finished_at, status, trigger FROM runs"
            " ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    else:
        runs = conn.execute(
            "SELECT id, started_at, finished_at, status, trigger FROM runs"
            " WHERE id IN (SELECT run_id FROM run_sources WHERE region = ?)"
            " ORDER BY id DESC LIMIT ?",
            (region, limit),
        ).fetchall()
    result = []
    for run in runs:
        sources = conn.execute(
            "SELECT source, region, status, found, new_count, updated, price_changed, removed,"
            " links_gone, blocked, error, started_at, finished_at FROM run_sources"
            " WHERE run_id = ?"
            " ORDER BY id",
            (run["id"],),
        ).fetchall()
        result.append({**dict(run), "sources": [dict(s) for s in sources]})
    return result


# ---- listings ----------------------------------------------------------------------------

LISTING_COLUMNS = (
    "id, source, source_id, url, title, type, price, area_m2, plot_ares, rooms, address,"
    " lat, lon, geo_precision, thumbnail_path, first_seen, last_seen, removed_at,"
    " missed_runs, in_polygon, detail_fetched_at, region, location_manual_at, manual_address,"
    " scraped_lat, scraped_lon, scraped_geo_precision, group_id, price_alerts_ignored_at,"
    " gone_reason, link_checked_at, link_gone_strikes"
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
            " detail_fetched_at, region, first_seen, last_seen) VALUES (:source, :source_id,"
            " :url, :title, :type, :price, :area_m2, :plot_ares, :rooms, :address, :lat, :lon,"
            " :geo_precision, :thumbnail_path, :in_polygon, :detail_fetched_at, :region,"
            " :now, :now)",
            {"detail_fetched_at": None, "region": "palanga", **values, "now": now},
        )
        listing_id = int(cur.lastrowid)
        if values["price"] is not None:
            conn.execute(
                "INSERT INTO price_history (listing_id, price, seen_at) VALUES (?, ?, ?)",
                (listing_id, values["price"], now),
            )
    return listing_id


def update_listing(
    conn: sqlite3.Connection,
    listing_id: int,
    values: dict[str, Any],
    new_price: int | None,
    was_manual: bool = False,
) -> None:
    """Refresh a seen listing: new field values, last_seen, miss counter reset, removal cleared.
    A price_history row is added only when `new_price` is given (the caller saw a change).
    `was_manual`: the caller read the row as hand-placed, so its in_polygon verdict (judged on
    that point) may be written; a point saved by the API after the caller's read is not touched."""
    now = _now()
    with conn:
        conn.execute(
            "UPDATE listings SET url = :url, title = :title, type = :type, price = :price,"
            " area_m2 = :area_m2, plot_ares = :plot_ares, rooms = :rooms, address = :address,"
            # A position the owner placed by hand is never replaced by what the scraper found.
            " lat = CASE WHEN location_manual_at IS NULL THEN :lat ELSE lat END,"
            " lon = CASE WHEN location_manual_at IS NULL THEN :lon ELSE lon END,"
            " geo_precision = CASE WHEN location_manual_at IS NULL THEN :geo_precision"
            " ELSE geo_precision END,"
            " thumbnail_path = :thumbnail_path,"
            # For a manual row the runner judged the stored point against the (possibly new)
            # region's area: that verdict is kept, unless the point itself changed meanwhile.
            " in_polygon = CASE WHEN location_manual_at IS NULL OR :was_manual"
            " THEN :in_polygon ELSE in_polygon END,"
            " detail_fetched_at = :detail_fetched_at, region = :region, last_seen = :now,"
            " missed_runs = 0,"
            # Seen in a search again: the ad is back (or the check was wrong). Withdraw the
            # removal and the link-check verdict, including the ignore the check set itself
            # (never one the user set), and start the strikes afresh; a plain refresh of a listed
            # row keeps its strikes (they span several runs). EXCEPT a strike-removed row: the
            # search listed it all along, so only an alive link check may restore it.
            " removed_at = CASE WHEN "
            "(link_gone_strikes >= 2 AND gone_reason IS NOT NULL"
            " AND removed_at IS NOT NULL) THEN removed_at ELSE NULL END,"
            " link_gone_strikes = CASE WHEN removed_at IS NOT NULL AND NOT "
            "(link_gone_strikes >= 2 AND gone_reason IS NOT NULL"
            " AND removed_at IS NOT NULL) THEN 0 ELSE link_gone_strikes END,"
            " price_alerts_ignored_at = CASE WHEN link_gone_ignored = 1 AND NOT "
            "(link_gone_strikes >= 2 AND gone_reason IS NOT NULL"
            " AND removed_at IS NOT NULL) THEN NULL ELSE price_alerts_ignored_at END,"
            " link_gone_ignored = CASE WHEN "
            "(link_gone_strikes >= 2 AND gone_reason IS NOT NULL"
            " AND removed_at IS NOT NULL) THEN link_gone_ignored"
            " ELSE 0 END,"
            " gone_reason = CASE WHEN "
            "(link_gone_strikes >= 2 AND gone_reason IS NOT NULL"
            " AND removed_at IS NOT NULL) THEN gone_reason ELSE NULL END"
            " WHERE id = :id",
            {
                "detail_fetched_at": None,
                "region": "palanga",
                **values,
                "was_manual": int(was_manual),
                "now": now,
                "id": listing_id,
            },
        )
        if new_price is not None:
            conn.execute(
                "INSERT INTO price_history (listing_id, price, seen_at) VALUES (?, ?, ?)",
                (listing_id, new_price, now),
            )


def register_misses(
    conn: sqlite3.Connection,
    source: str,
    seen_ids: set[str],
    limit: int,
    region: str | None = None,
) -> int:
    """After a SUCCESSFUL, complete run of `source`: bump the miss counter of every listing
    not seen; at `limit` consecutive misses set removed_at. Returns how many were newly removed.
    With `region` only that region's listings are judged: a region that was not scraped (or not
    in this search) proves nothing about the others. None = region-agnostic source: all rows."""
    removed = 0
    with conn:
        if region is None:
            rows = conn.execute(
                "SELECT id, source_id, missed_runs, removed_at FROM listings WHERE source = ?",
                (source,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, source_id, missed_runs, removed_at FROM listings"
                " WHERE source = ? AND region = ?",
                (source, region),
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


# ---- link check (C1) -----------------------------------------------------------------------
# Is a stored listing's page still there? The runner opens a few per source and run; these are
# the queries behind it. A listing is "checked" when its page was opened, whatever the verdict.

LINK_RECHECK_DAYS = 7
# A listing with a strike (one "gone" verdict while the search still showed it) is looked at again
# after this long, and a second strike needs at least this gap to the first.
LINK_STRIKE_GAP_HOURS = 20
LINK_STRIKES_TO_REMOVE = 2
# A row the link check removed on two strikes while searches kept listing it. Such a removal is
# not undone by the search (that would remove and restore it forever); only a later check that
# finds the page ALIVE restores it. Removals by a single check or by misses are undone by a search.
# SQL conditions below repeat this test literally (never built from strings):
# link_gone_strikes >= 2 AND gone_reason IS NOT NULL AND removed_at IS NOT NULL


def is_strike_removed(row: Any) -> bool:
    """Python twin of the SQL test "strike removed" for a row read with LISTING_COLUMNS."""
    return bool(
        row["link_gone_strikes"] >= LINK_STRIKES_TO_REMOVE
        and row["gone_reason"]
        and row["removed_at"]
    )


def _ago(**delta: float) -> str:
    return (datetime.now(UTC) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def active_unseen(
    conn: sqlite3.Connection, source: str, seen_ids: set[str], region: str | None
) -> list[int]:
    """Ids of active listings of the job (source, region; None = every region) that a complete
    crawl did not see: the first candidates for the link check. Rows with the fewest misses
    first: those at the miss limit are about to be removed by the ordinary rule anyway, so the
    capped budget goes to the ones whose fate is still open."""
    if region is None:
        rows = conn.execute(
            "SELECT id, source_id FROM listings WHERE source = ? AND removed_at IS NULL"
            " ORDER BY missed_runs, last_seen DESC, id",
            (source,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, source_id FROM listings WHERE source = ? AND region = ?"
            " AND removed_at IS NULL ORDER BY missed_runs, last_seen DESC, id",
            (source, region),
        ).fetchall()
    return [r["id"] for r in rows if r["source_id"] not in seen_ids]


def link_check_rotation(
    conn: sqlite3.Connection,
    source: str,
    regions: set[str] | None,
    exclude: set[int],
    limit: int,
    restores_only: bool = False,
) -> list[sqlite3.Row]:
    """Up to `limit` listings of the source for the weekly rotation. `restores_only` (a source
    without rotation) returns at most one due two-strike removal and no active listing: only
    this check can undo a wrong removal, and there is usually none, so it costs no page loads.

    `regions` are the regions
    scraped in this run (None = region-agnostic source: every row, even without a region);
    `exclude` are ids already queued.

    Slots are reserved first, so a long queue of due listings cannot starve them: max(1,
    limit // 5) go to rows the check removed on two strikes (checked over LINK_RECHECK_DAYS ago,
    oldest first; only an alive page restores them). The rest go to active listings never
    checked or not within LINK_RECHECK_DAYS, struck ones first (due again after
    LINK_STRIKE_GAP_HOURS), then never-checked, then the longest-unchecked."""
    if limit <= 0 or (regions is not None and not regions):
        return []
    region_sql, region_params = "", []
    if regions is not None:
        region_sql = " AND region IN (" + ",".join("?" * len(regions)) + ")"
        region_params = sorted(regions)
    weekly = _ago(days=LINK_RECHECK_DAYS)
    removed = conn.execute(
        "SELECT id, source_id, url, region, removed_at FROM listings WHERE source = ?"  # noqa: S608
        " AND link_gone_strikes >= 2 AND gone_reason IS NOT NULL AND removed_at IS NOT NULL"
        " AND (link_checked_at IS NULL OR link_checked_at < ?)"
        + region_sql
        + " ORDER BY link_checked_at IS NOT NULL, link_checked_at, id",
        [source, weekly, *region_params],
    ).fetchall()
    removed = [r for r in removed if r["id"] not in exclude][: max(1, limit // 5)]
    if restores_only:
        return removed[:1]
    active = conn.execute(
        "SELECT id, source_id, url, region, removed_at FROM listings WHERE source = ?"  # noqa: S608
        " AND removed_at IS NULL AND (link_checked_at IS NULL OR link_checked_at < ?"
        " OR (link_gone_strikes > 0 AND link_checked_at < ?))"
        + region_sql
        + " ORDER BY link_gone_strikes = 0, link_checked_at IS NOT NULL, link_checked_at, id",
        [source, weekly, _ago(hours=LINK_STRIKE_GAP_HOURS), *region_params],
    ).fetchall()
    active = [r for r in active if r["id"] not in exclude]
    return (removed + active[: max(0, limit - len(removed))])[:limit]


def get_link_targets(conn: sqlite3.Connection, listing_ids: list[int]) -> list[sqlite3.Row]:
    """What the check needs to open each listing (id, source_id, url, region), in the order of
    `listing_ids`; ids that no longer exist are left out."""
    if not listing_ids:
        return []
    rows = conn.execute(
        "SELECT id, source_id, url, region, removed_at FROM listings WHERE id IN ("  # noqa: S608
        + ",".join("?" * len(listing_ids))
        + ")",
        listing_ids,
    ).fetchall()
    by_id = {r["id"]: r for r in rows}
    return [by_id[i] for i in listing_ids if i in by_id]


def mark_link_gone(conn: sqlite3.Connection, listing_id: int, reason: str) -> None:
    """The check found the page gone: ignore price alerts (keeping an older stamp), mark the
    listing removed (keeping an earlier removal time) and say why. A later search that lists it
    again clears removed_at as for any listing; the ignore stays."""
    now = _now()
    with conn:
        conn.execute(
            # link_gone_ignored (read before the stamp changes) records that the check, not the
            # user, muted the listing; a stamp that already exists keeps its owner.
            "UPDATE listings SET link_gone_ignored = CASE WHEN price_alerts_ignored_at IS NULL"
            " THEN 1 ELSE link_gone_ignored END,"
            " price_alerts_ignored_at = COALESCE(price_alerts_ignored_at, ?),"
            " removed_at = COALESCE(removed_at, ?), gone_reason = ?, link_checked_at = ?"
            " WHERE id = ?",
            (now, now, reason, now, listing_id),
        )


def add_link_strike(conn: sqlite3.Connection, listing_id: int) -> int:
    """A listing the search still shows was judged gone: count one strike and return the total.
    Not counted (the current total is returned) when the previous check is less than
    LINK_STRIKE_GAP_HOURS old and already carries a strike, so two strikes never come from one
    day."""
    with conn:
        row = conn.execute(
            "SELECT link_gone_strikes, link_checked_at FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()
        if row is None:
            return 0
        strikes = row["link_gone_strikes"]
        if (
            strikes > 0
            and row["link_checked_at"]
            and row["link_checked_at"] >= _ago(hours=LINK_STRIKE_GAP_HOURS)
        ):
            return int(strikes)
        conn.execute(
            "UPDATE listings SET link_gone_strikes = ?, link_checked_at = ? WHERE id = ?",
            (strikes + 1, _now(), listing_id),
        )
    return int(strikes + 1)


def set_links_gone(conn: sqlite3.Connection, run_source_id: int, count: int) -> None:
    """The link check ran after the job was recorded: add its count to the job's row."""
    with conn:
        conn.execute("UPDATE run_sources SET links_gone = ? WHERE id = ?", (count, run_source_id))


def mark_link_alive(conn: sqlite3.Connection, listing_id: int) -> None:
    """The page answers: stamp the check and reset the strikes. A row the check had removed on
    two strikes is restored (removal, reason and the ignore the check set are withdrawn)."""
    with conn:
        conn.execute(
            "UPDATE listings SET link_checked_at = ?,"
            " removed_at = CASE WHEN "
            "(link_gone_strikes >= 2 AND gone_reason IS NOT NULL"
            " AND removed_at IS NOT NULL) THEN NULL ELSE removed_at END,"
            " price_alerts_ignored_at = CASE WHEN "
            "(link_gone_strikes >= 2 AND gone_reason IS NOT NULL"
            " AND removed_at IS NOT NULL) AND link_gone_ignored = 1"
            " THEN NULL ELSE price_alerts_ignored_at END,"
            " link_gone_ignored = CASE WHEN "
            "(link_gone_strikes >= 2 AND gone_reason IS NOT NULL"
            " AND removed_at IS NOT NULL) THEN 0"
            " ELSE link_gone_ignored END,"
            " gone_reason = CASE WHEN "
            "(link_gone_strikes >= 2 AND gone_reason IS NOT NULL"
            " AND removed_at IS NOT NULL) THEN NULL ELSE gone_reason END,"
            " link_gone_strikes = 0 WHERE id = ?",
            (_now(), listing_id),
        )


def mark_link_checked(conn: sqlite3.Connection, listing_id: int) -> None:
    """Stamp a check that changes nothing (a removed row whose page is still gone)."""
    with conn:
        conn.execute("UPDATE listings SET link_checked_at = ? WHERE id = ?", (_now(), listing_id))


def recompute_in_polygon(
    conn: sqlite3.Connection, ring: list[tuple[float, float]], region: str = "palanga"
) -> int:
    """Rebuild listings.in_polygon for the rows of `region` against `ring`. Call after that
    region's area changes; other regions are untouched."""
    with _area_write_lock, conn:
        return _recompute_in_polygon(conn, ring, region)


def _recompute_in_polygon(
    conn: sqlite3.Connection, ring: list[tuple[float, float]], region: str
) -> int:
    from app.core.geo import point_in_polygon  # local import keeps repo importable standalone

    changed = 0
    for row in conn.execute(
        "SELECT id, lat, lon, in_polygon FROM listings WHERE region = ?", (region,)
    ).fetchall():
        if row["lat"] is None or row["lon"] is None:
            continue
        inside = int(point_in_polygon(row["lon"], row["lat"], ring))
        if inside != row["in_polygon"]:
            conn.execute("UPDATE listings SET in_polygon = ? WHERE id = ?", (inside, row["id"]))
            changed += 1
    return changed


def recompute_groups(conn: sqlite3.Connection, region: str | None = None) -> int:
    """Cross-site dedupe (app.core.dedupe) over all active listings (or one region's); writes
    group_id. Manual decisions (dedupe_overrides) are applied. Singletons and removed listings
    get NULL. One transaction, only changed rows are written. Returns how many rows changed.
    Meant for the runner's own connection; the API uses _recompute_groups inside its own
    locked transaction."""
    with _area_write_lock, conn:  # so a manual merge/split cannot be overwritten meanwhile
        return _recompute_groups(conn, region)


def _recompute_groups(conn: sqlite3.Connection, region: str | None = None) -> int:
    """recompute_groups without opening a transaction (the caller has one)."""
    from app.core.dedupe import group_listings

    rows = conn.execute(
        "SELECT id, source, type, price, area_m2, plot_ares, address, lat, lon, geo_precision,"
        " group_id, region, scraped_lat, scraped_lon, scraped_geo_precision FROM listings"
        " WHERE removed_at IS NULL AND (? IS NULL OR region = ?)",
        (region, region),
    ).fetchall()
    overrides = conn.execute("SELECT low_id, high_id, verdict FROM dedupe_overrides").fetchall()
    same = [(o["low_id"], o["high_id"]) for o in overrides if o["verdict"] == "same"]
    different = [(o["low_id"], o["high_id"]) for o in overrides if o["verdict"] == "different"]
    # Duplicates are only looked for within one region: the same flat cannot be in two cities,
    # and the same street name in Kaunas and Vilnius must never merge.
    by_region: dict[str | None, list[sqlite3.Row]] = {}
    for row in rows:
        by_region.setdefault(row["region"], []).append(row)
    groups: dict[int, int] = {}
    for key, members in by_region.items():
        if key is not None:  # unplaced listings are never shown, so never grouped
            groups.update(group_listings(members, same, different))
    changed = 0
    for row in rows:
        wanted = groups.get(row["id"])
        if wanted != row["group_id"]:
            conn.execute("UPDATE listings SET group_id = ? WHERE id = ?", (wanted, row["id"]))
            changed += 1
    # Listings that went away since the last run leave their group too.
    cur = conn.execute(
        "UPDATE listings SET group_id = NULL WHERE removed_at IS NOT NULL"
        " AND group_id IS NOT NULL AND (? IS NULL OR region = ?)",
        (region, region),
    )
    return changed + cur.rowcount


class ManualDedupeError(Exception):
    """A manual merge/split that cannot be done. `kind` tells the API which status to answer:
    unknown (404), invalid (422), not_grouped (409)."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def _pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


def mark_duplicates(conn: sqlite3.Connection, ids: list[int]) -> dict[str, Any]:
    """Merge the listings `ids` (and everything already grouped with them) into one group, by
    hand. Two ads of one site may be merged. Stores a star of 'same' rows from the smallest id
    and removes 'different' rows inside the set, so an earlier split no longer vetoes it.
    Returns {"group_id", "ids"}. Raises ManualDedupeError for unknown ids (unknown) and for
    removed, unplaced or mixed-region listings (invalid)."""
    with _area_write_lock, conn:
        marks = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT id, region, removed_at, group_id FROM listings WHERE id IN ({marks})",  # noqa: S608
            ids,
        ).fetchall()
        if len(rows) != len(set(ids)):
            raise ManualDedupeError("unknown", "Unknown listing")
        if any(r["removed_at"] is not None for r in rows):
            raise ManualDedupeError("invalid", "Removed listings cannot be merged")
        if any(r["region"] is None for r in rows):
            raise ManualDedupeError("invalid", "Listings without a region cannot be merged")
        if len({r["region"] for r in rows}) > 1:
            raise ManualDedupeError("invalid", "Listings of different regions cannot be merged")
        region = rows[0]["region"]
        chosen = {r["id"] for r in rows}
        group_ids = {r["group_id"] for r in rows if r["group_id"] is not None}
        if group_ids:
            marks = ",".join("?" * len(group_ids))
            chosen |= {
                r["id"]
                for r in conn.execute(
                    f"SELECT id FROM listings WHERE removed_at IS NULL AND group_id IN ({marks})",  # noqa: S608
                    list(group_ids),
                )
            }
        members = sorted(chosen)
        marks = ",".join("?" * len(members))
        conn.execute(
            f"DELETE FROM dedupe_overrides WHERE verdict = 'different'"  # noqa: S608
            f" AND low_id IN ({marks}) AND high_id IN ({marks})",
            members + members,
        )
        for other in members[1:]:
            conn.execute(
                "INSERT OR REPLACE INTO dedupe_overrides (low_id, high_id, verdict, created_at)"
                " VALUES (?, ?, 'same', ?)",
                (members[0], other, _now()),
            )
        _recompute_groups(conn, region)
        _spread_manual_locations(conn, region)  # a hand-placed member moves the new ones too
        group_id = conn.execute(
            "SELECT group_id FROM listings WHERE id = ?", (members[0],)
        ).fetchone()["group_id"]
        final = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM listings WHERE group_id = ? AND removed_at IS NULL ORDER BY id",
                (group_id,),
            )
        ]
    return {"group_id": group_id, "ids": final}


def split_listing(conn: sqlite3.Connection, listing_id: int) -> None:
    """Take a listing out of its group, for good: it is declared 'different' from every other
    active member (so the automatic rules cannot bring it back, not even through a third
    listing) and its manual 'same' links are dropped. Members that
    were linked by hand only through it are linked to each other instead; automatic members
    stay automatic. Raises ManualDedupeError: unknown (no such id), not_grouped (no group)."""
    with _area_write_lock, conn:
        row = conn.execute(
            "SELECT region, group_id, removed_at FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()
        if row is None:
            raise ManualDedupeError("unknown", "Unknown listing")
        if row["group_id"] is None or row["removed_at"] is not None:
            raise ManualDedupeError("not_grouped", "Listing is not in a group")
        others = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM listings WHERE group_id = ? AND removed_at IS NULL AND id != ?"
                " ORDER BY id",
                (row["group_id"], listing_id),
            )
        ]
        # Only the manual 'same' links go; earlier 'different' vetoes of this listing stay.
        partners = [
            r["low_id"] if r["high_id"] == listing_id else r["high_id"]
            for r in conn.execute(
                "SELECT low_id, high_id FROM dedupe_overrides WHERE verdict = 'same'"
                " AND (low_id = ? OR high_id = ?)",
                (listing_id, listing_id),
            )
        ]
        conn.execute(
            "DELETE FROM dedupe_overrides WHERE verdict = 'same' AND (low_id = ? OR high_id = ?)",
            (listing_id, listing_id),
        )
        for other in others:
            low, high = _pair(listing_id, other)
            conn.execute(
                "INSERT OR REPLACE INTO dedupe_overrides (low_id, high_id, verdict, created_at)"
                " VALUES (?, ?, 'different', ?)",
                (low, high, _now()),
            )
        # Members that were linked to each other only through the split-out listing stay
        # together: re-link those manual partners (and only them) to the smallest of them.
        kept = sorted(p for p in partners if p in others)
        for other in kept[1:]:
            conn.execute(
                "INSERT OR IGNORE INTO dedupe_overrides (low_id, high_id, verdict, created_at)"
                " VALUES (?, ?, 'same', ?)",
                (kept[0], other, _now()),
            )
        # The split-out listing is a property of its own now: it goes back to the position the
        # scraper found (the others keep the manual one).
        _restore_scraped_locations(conn, [listing_id])
        _recompute_groups(conn, row["region"])


# ---- manual location ---------------------------------------------------------------------
# A hand-placed position (typed address or dragged pin) lives in lat/lon like any other, flagged
# by location_manual_at; scraped_* keep the scraper's own answer for "Reset to scraped". It always
# applies to a whole duplicate group: dedupe vetoes trusted positions > 500 m apart, so moving one
# member alone would split the group and leave two pins for one property.


class ManualLocationError(Exception):
    """A manual location change that cannot be done. `kind` tells the API which status to
    answer: unknown (404), no_region / removed / not_manual (409)."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def _region_ring(conn: sqlite3.Connection, region: str) -> list[tuple[float, float]]:
    """The region's current search polygon. Never writes: a region without a saved area is
    judged against the seed it would be created from."""
    from app.core.geo import validate_polygon
    from app.core.regions import default_polygon

    area = get_default_area(conn, region)
    return validate_polygon(json.loads(area["geojson"]) if area else default_polygon(region))


def _in_polygon(
    conn: sqlite3.Connection,
    rings: dict[str, list[tuple[float, float]]],
    region: str | None,
    lat: float | None,
    lon: float | None,
) -> int | None:
    """1/0 for inside/outside the region's area, None when unknown. `rings` caches per call."""
    from app.core.geo import point_in_polygon

    if region is None or lat is None or lon is None:
        return None
    if region not in rings:
        rings[region] = _region_ring(conn, region)
    return int(point_in_polygon(lon, lat, rings[region]))


def _active_group_ids(conn: sqlite3.Connection, listing_id: int, group_id: int | None) -> list[int]:
    """The listing plus every active member of its group, smallest id first."""
    ids = {listing_id}
    if group_id is not None:
        ids |= {
            r["id"]
            for r in conn.execute(
                "SELECT id FROM listings WHERE group_id = ? AND removed_at IS NULL", (group_id,)
            )
        }
    return sorted(ids)


def _move_to_manual(
    conn: sqlite3.Connection,
    ids: list[int],
    lat: float,
    lon: float,
    address: str | None,
    inside: int | None,
    stamp: str,
) -> None:
    """Put the listings at a hand-placed position. The scraper's own position is saved once:
    only rows that are not manual yet snapshot it (a second correction keeps the first)."""
    marks = ",".join("?" * len(ids))
    conn.execute(
        "UPDATE listings SET"  # noqa: S608 - only placeholders are formatted in
        " scraped_lat = CASE WHEN location_manual_at IS NULL THEN lat ELSE scraped_lat END,"
        " scraped_lon = CASE WHEN location_manual_at IS NULL THEN lon ELSE scraped_lon END,"
        " scraped_geo_precision = CASE WHEN location_manual_at IS NULL THEN geo_precision"
        " ELSE scraped_geo_precision END,"
        " lat = ?, lon = ?, geo_precision = 'exact', in_polygon = ?,"
        " location_manual_at = ?, manual_address = ?"
        f" WHERE id IN ({marks})",
        [lat, lon, inside, stamp, address, *ids],
    )


def _restore_scraped_locations(conn: sqlite3.Connection, ids: list[int]) -> list[int]:
    """Give every manual listing among `ids` its scraped position back. detail_fetched_at is
    cleared so the next run may fetch the detail page again (it was skipped while manual).
    Returns the ids that were restored."""
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        "SELECT id, region, scraped_lat, scraped_lon, scraped_geo_precision FROM listings"  # noqa: S608
        f" WHERE location_manual_at IS NOT NULL AND id IN ({marks})",
        ids,
    ).fetchall()
    rings: dict[str, list[tuple[float, float]]] = {}
    for r in rows:
        inside = _in_polygon(conn, rings, r["region"], r["scraped_lat"], r["scraped_lon"])
        conn.execute(
            "UPDATE listings SET lat = ?, lon = ?, geo_precision = ?, in_polygon = ?,"
            " location_manual_at = NULL, manual_address = NULL, scraped_lat = NULL,"
            " scraped_lon = NULL, scraped_geo_precision = NULL, detail_fetched_at = NULL"
            " WHERE id = ?",
            (r["scraped_lat"], r["scraped_lon"], r["scraped_geo_precision"], inside, r["id"]),
        )
    return [r["id"] for r in rows]


def set_manual_location(
    conn: sqlite3.Connection, listing_id: int, lat: float, lon: float, address: str | None
) -> dict[str, Any]:
    """Place the listing, and every active member of its group, at (lat, lon). Returns
    {"ids", "in_area"}. Raises ManualLocationError: unknown, no_region (the position could not be
    judged against any area), removed."""
    with _area_write_lock, conn:
        row = conn.execute(
            "SELECT region, group_id, removed_at FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()
        if row is None:
            raise ManualLocationError("unknown", "Unknown listing")
        if row["region"] is None:
            raise ManualLocationError("no_region", "Listing has no region")
        if row["removed_at"] is not None:
            raise ManualLocationError("removed", "Removed listings cannot be moved")
        ids = _active_group_ids(conn, listing_id, row["group_id"])
        inside = _in_polygon(conn, {}, row["region"], lat, lon)
        _move_to_manual(conn, ids, lat, lon, address, inside, _now())
        _recompute_groups(conn, row["region"])
        # The new point may bring listings within reach (same property on another site): they
        # join now and take the position over.
        _spread_manual_locations(conn, row["region"])
    return {"ids": ids, "in_area": bool(inside)}


def clear_manual_location(conn: sqlite3.Connection, listing_id: int) -> dict[str, Any]:
    """Undo manual placement for the listing's group: every member goes back to its own scraped
    position. Returns {"ids"} of the restored listings. Raises ManualLocationError: unknown,
    not_manual (nothing to reset)."""
    with _area_write_lock, conn:
        row = conn.execute(
            "SELECT region, group_id FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()
        if row is None:
            raise ManualLocationError("unknown", "Unknown listing")
        restored = _restore_scraped_locations(
            conn, _active_group_ids(conn, listing_id, row["group_id"])
        )
        if not restored:
            raise ManualLocationError("not_manual", "Location was not set by hand")
        if row["region"] is not None:  # members may now be far apart again: regroup
            _recompute_groups(conn, row["region"])
            _spread_manual_locations(conn, row["region"])
    return {"ids": restored}


def spread_manual_locations(conn: sqlite3.Connection, region: str | None = None) -> int:
    """After a regroup: every member of a group with a hand-placed member takes over its position
    (the newest decision when there are several). Returns how many listings moved. Meant for the
    runner's own connection."""
    with _area_write_lock, conn:
        return _spread_manual_locations(conn, region)


def _spread_manual_locations(conn: sqlite3.Connection, region: str | None = None) -> int:
    """spread_manual_locations without opening a transaction (the caller has one)."""
    rows = conn.execute(
        "SELECT id, group_id, region, lat, lon, manual_address, location_manual_at FROM listings"
        " WHERE removed_at IS NULL AND group_id IS NOT NULL AND (? IS NULL OR region = ?)"
        " ORDER BY id",
        (region, region),
    ).fetchall()
    groups: dict[int, list[sqlite3.Row]] = {}
    for r in rows:
        groups.setdefault(r["group_id"], []).append(r)
    rings: dict[str, list[tuple[float, float]]] = {}
    moved = 0
    for members in groups.values():
        manual = [m for m in members if m["location_manual_at"] is not None]
        if not manual:
            continue
        # Several hand-placed members (two groups merged): the most recent decision wins for
        # everyone. Members already on that point are left alone.
        source = max(manual, key=lambda m: (m["location_manual_at"], m["id"]))
        behind = [
            m
            for m in members
            if m["location_manual_at"] is None
            or (m["lat"], m["lon"]) != (source["lat"], source["lon"])
        ]
        if not behind:
            continue
        inside = _in_polygon(conn, rings, source["region"], source["lat"], source["lon"])
        _move_to_manual(
            conn,
            [m["id"] for m in behind],
            source["lat"],
            source["lon"],
            source["manual_address"],
            inside,
            source["location_manual_at"],
        )
        moved += len(behind)
    return moved


def group_members(conn: sqlite3.Connection, group_id: int) -> list[sqlite3.Row]:
    """The active members of one group, oldest first, with the columns link_strength reads."""
    return conn.execute(
        "SELECT id, source, type, price, area_m2, plot_ares, address, lat, lon, geo_precision,"
        " scraped_lat, scraped_lon, scraped_geo_precision"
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
    " l.removed_at, l.group_id, l.region, l.location_manual_at, l.manual_address,"
    " l.gone_reason, l.link_checked_at,"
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
    region: str | None = None,
) -> list[dict[str, Any]]:
    """Listings of `region` (None = any) inside its default area (in_polygon = 1), filtered.
    `since` is an ISO timestamp in the DB's own format; only listings first seen after it are
    returned.

    group_by: show one row per duplicate group, its representative: among the active members
    inside the area, the best position precision, then the oldest. A group is visible when any
    active member is inside. Filters apply to that representative row only: a group matches
    when its representative does.

    Every row carries group_size and group_sources (the sources of ALL active members of its
    group, outside the area too), read under the same lock as the rows themselves."""
    where = ["l.in_polygon = 1"]
    params: list[Any] = []
    if region is not None:
        where.append("l.region = ?")
        params.append(region)
    if group_by:
        where.append(_IS_REPRESENTATIVE)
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


def _set_price_alerts_ignored_locked(
    conn: sqlite3.Connection, listing_id: int, ignored: bool
) -> bool:
    """The write of set_price_alerts_ignored; the caller holds the lock and the transaction."""
    row = conn.execute("SELECT group_id FROM listings WHERE id = ?", (listing_id,)).fetchone()
    if row is None:
        return False
    group_id = row["group_id"]
    if ignored:
        conn.execute(
            "UPDATE listings SET"
            " price_alerts_ignored_at = COALESCE(price_alerts_ignored_at, ?),"
            " link_gone_ignored = 0 WHERE id = ?"
            " OR (? IS NOT NULL AND group_id = ? AND removed_at IS NULL)",
            (_now(), listing_id, group_id, group_id),
        )
    else:
        conn.execute(
            "UPDATE listings SET price_alerts_ignored_at = NULL, link_gone_ignored = 0"
            " WHERE id = ? OR (? IS NOT NULL AND group_id = ?)",
            (listing_id, group_id, group_id),
        )
    return True


def set_price_alerts_ignored(conn: sqlite3.Connection, listing_id: int, ignored: bool) -> bool:
    """Mute (or unmute) price-drop alerts for the listing's whole group, in one transaction.
    Muting stamps the listing and every current group member (keeping older stamps); unmuting
    clears all of them, so the effective flag really turns off. Returns False for an unknown id."""
    with _area_write_lock, conn:
        return _set_price_alerts_ignored_locked(conn, listing_id, ignored)


def set_price_alerts_ignored_many(
    conn: sqlite3.Connection, listing_ids: Sequence[int], ignored: bool
) -> int:
    """set_price_alerts_ignored for many listings in ONE transaction: all of them change or, on an
    error, none. Each id applies to its whole group, exactly as a single toggle does. Ids that do
    not exist are skipped; returns how many existed."""
    found = 0
    with _area_write_lock, conn:
        for listing_id in dict.fromkeys(listing_ids):
            if _set_price_alerts_ignored_locked(conn, listing_id, ignored):
                found += 1
    return found


def is_price_alerts_ignored(conn: sqlite3.Connection, listing_id: int) -> bool:
    """Effective flag (own or any active group member's) for one listing."""
    with _area_write_lock:
        row = conn.execute(
            f"SELECT {_IGNORED_SQL} AS ignored FROM listings l WHERE l.id = ?",  # noqa: S608
            (listing_id,),
        ).fetchone()
    return bool(row["ignored"]) if row else False
