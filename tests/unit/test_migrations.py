import sqlite3
from pathlib import Path

import pytest

from app.db.connection import connect, migrate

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
    ]
    assert migrate(conn) == []  # second run applies nothing
    assert TABLES <= table_names(conn)
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 4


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
