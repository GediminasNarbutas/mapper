import sqlite3
from pathlib import Path

import pytest

from app.db.connection import MIGRATIONS_DIR, connect, migrate

TABLES = {
    "areas",
    "listings",
    "price_history",
    "runs",
    "run_sources",
    "geocode_cache",
    "schema_migrations",
}


def table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {r["name"] for r in rows}


def test_migrations_are_idempotent(tmp_path: Path) -> None:
    conn = connect(tmp_path / "t.db")
    assert migrate(conn) == [
        "001_init.sql",
        "002_scraping.sql",
        "003_detail_fetched.sql",
        "004_price_alerts_ignored.sql",
        "005_regions.sql",
    ]
    assert migrate(conn) == []  # second run applies nothing
    assert TABLES <= table_names(conn)
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 5


def test_connection_pragmas(tmp_path: Path) -> None:
    conn = connect(tmp_path / "t.db")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_listing_unique_per_source(tmp_path: Path) -> None:
    conn = connect(tmp_path / "t.db")
    migrate(conn)
    insert = (
        "INSERT INTO listings (source, source_id, url, first_seen, last_seen)"
        " VALUES ('s', '1', 'https://x', 't', 't')"
    )
    conn.execute(insert)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert)


def test_price_alerts_ignored_column_exists_and_defaults_to_null(tmp_path: Path) -> None:
    conn = connect(tmp_path / "t.db")
    migrate(conn)
    conn.execute(
        "INSERT INTO listings (source, source_id, url, first_seen, last_seen)"
        " VALUES ('s', '1', 'https://x', 't', 't')"
    )
    assert conn.execute("SELECT price_alerts_ignored_at FROM listings").fetchone()[0] is None


def test_005_backfills_existing_rows_to_palanga(tmp_path: Path) -> None:
    """A v1 database (migrations 001-004 applied, with data) upgrades without losing anything."""
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("00[1-4]_*.sql")):
        (old_dir / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    conn = connect(tmp_path / "v1.db")
    migrate(conn, old_dir)
    for n in (1, 2):
        conn.execute(
            "INSERT INTO areas (geojson, is_default, created_at) VALUES (?, ?, 't')",
            (f'{{"n": {n}}}', 1 if n == 2 else 0),
        )
    conn.execute(
        "INSERT INTO listings (source, source_id, url, first_seen, last_seen)"
        " VALUES ('s', '1', 'https://x', 't', 't')"
    )
    conn.execute("INSERT INTO runs (started_at) VALUES ('t')")
    conn.execute("INSERT INTO run_sources (run_id, source) VALUES (1, 's')")
    conn.commit()

    assert migrate(conn) == ["005_regions.sql"]

    assert conn.execute("SELECT region FROM listings").fetchone()[0] == "palanga"
    rows = conn.execute("SELECT region, is_default FROM areas ORDER BY id").fetchall()
    assert [(r[0], r[1]) for r in rows] == [("palanga", 0), ("palanga", 1)]  # history kept
    assert conn.execute("SELECT region FROM run_sources").fetchone()[0] == "palanga"
    regions = conn.execute("SELECT key, active FROM regions").fetchall()
    assert [(r[0], r[1]) for r in regions] == [("palanga", 1)]
    state = conn.execute("SELECT value FROM app_state WHERE key = 'selected_region'").fetchone()
    assert state[0] == "palanga"
    indexes = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"idx_listings_region", "idx_areas_region"} <= indexes
