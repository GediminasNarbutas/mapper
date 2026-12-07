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
        "006_area_default_unique.sql",
        "007_dedupe_overrides.sql",
        "008_manual_location.sql",
        "009_link_check.sql",
        "010_default_region_kaunas.sql",
    ]
    assert migrate(conn) == []  # second run applies nothing
    assert TABLES <= table_names(conn)
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 10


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

    assert migrate(conn) == [
        "005_regions.sql",
        "006_area_default_unique.sql",
        "007_dedupe_overrides.sql",
        "008_manual_location.sql",
        "009_link_check.sql",
        "010_default_region_kaunas.sql",
    ]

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


def _v5_db(tmp_path: Path):
    old_dir = tmp_path / "v5"
    old_dir.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("00[1-5]_*.sql")):
        (old_dir / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    conn = connect(tmp_path / "v5.db")
    migrate(conn, old_dir)
    return conn


def test_006_repairs_duplicate_defaults_keeping_the_newest_then_enforces_uniqueness(
    tmp_path: Path,
) -> None:
    conn = _v5_db(tmp_path)
    for region, default in [("kaunas", 1), ("kaunas", 1), ("kaunas", 0), ("vilnius", 1)]:
        conn.execute(
            "INSERT INTO areas (geojson, is_default, created_at, region) VALUES ('{}', ?, 't', ?)",
            (default, region),
        )
    conn.commit()
    assert migrate(conn) == [
        "006_area_default_unique.sql",
        "007_dedupe_overrides.sql",
        "008_manual_location.sql",
        "009_link_check.sql",
        "010_default_region_kaunas.sql",
    ]
    rows = conn.execute("SELECT id, region, is_default FROM areas ORDER BY id").fetchall()
    assert [(r[1], r[2]) for r in rows] == [
        ("kaunas", 0), ("kaunas", 1), ("kaunas", 0), ("vilnius", 1),
    ]  # fmt: skip
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO areas (geojson, is_default, created_at, region)"
            " VALUES ('{}', 1, 't', 'kaunas')"
        )
    conn.execute(  # a second non-default row, and a default for another region, are fine
        "INSERT INTO areas (geojson, is_default, created_at, region)"
        " VALUES ('{}', 0, 't', 'kaunas')"
    )
    assert migrate(conn) == []  # idempotent


def test_failed_migration_rolls_back_and_is_not_recorded(tmp_path: Path) -> None:
    d = tmp_path / "m"
    d.mkdir()
    (d / "001_a.sql").write_text("CREATE TABLE a (x);", encoding="utf-8")
    (d / "002_b.sql").write_text(
        "CREATE TABLE b (x); ALTER TABLE a ADD COLUMN y; SELECT * FROM missing_table;",
        encoding="utf-8",
    )
    conn = connect(tmp_path / "t.db")
    with pytest.raises(sqlite3.Error):
        migrate(conn, d)
    assert "b" not in table_names(conn)  # half-applied DDL did not stick
    assert [c[1] for c in conn.execute("PRAGMA table_info(a)")] == ["x"]
    assert {r[0] for r in conn.execute("SELECT name FROM schema_migrations")} == {"001_a.sql"}
    (d / "002_b.sql").write_text("CREATE TABLE b (x);", encoding="utf-8")
    assert migrate(conn, d) == ["002_b.sql"]  # a fixed file applies on the next start


def test_008_adds_manual_location_columns_empty_for_existing_rows(tmp_path: Path) -> None:
    old_dir = tmp_path / "v7"
    old_dir.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("00[1-7]_*.sql")):
        (old_dir / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    conn = connect(tmp_path / "t.db")
    migrate(conn, old_dir)
    conn.execute(
        "INSERT INTO listings (source, source_id, url, title, type, first_seen, last_seen)"
        " VALUES ('s', '1', 'u', 't', 'apartment', 'x', 'x')"
    )
    conn.commit()
    migrate(conn)
    row = conn.execute("SELECT * FROM listings").fetchone()
    for column in (
        "location_manual_at", "manual_address", "scraped_lat", "scraped_lon",
        "scraped_geo_precision",
    ):  # fmt: skip
        assert row[column] is None


def test_010_a_new_database_starts_on_kaunas(tmp_path: Path) -> None:
    conn = connect(tmp_path / "new.db")
    migrate(conn)
    regions = conn.execute("SELECT key, active FROM regions").fetchall()
    assert [(r[0], r[1]) for r in regions] == [("kaunas", 1)]
    state = conn.execute("SELECT value FROM app_state WHERE key = 'selected_region'").fetchone()
    assert state[0] == "kaunas"


def test_010_an_existing_install_keeps_its_regions(tmp_path: Path) -> None:
    """A database that already has data (here: one area) must not be moved to Kaunas."""
    conn = _v5_db(tmp_path)
    conn.execute(
        "INSERT INTO areas (geojson, is_default, created_at, region)"
        " VALUES ('{}', 1, 't', 'palanga')"
    )
    conn.commit()
    migrate(conn)
    regions = conn.execute("SELECT key, active FROM regions").fetchall()
    assert [(r[0], r[1]) for r in regions] == [("palanga", 1)]
    state = conn.execute("SELECT value FROM app_state WHERE key = 'selected_region'").fetchone()
    assert state[0] == "palanga"


def test_010_listings_alone_also_keep_an_install_on_its_regions(tmp_path: Path) -> None:
    conn = _v5_db(tmp_path)
    conn.execute(
        "INSERT INTO listings (source, source_id, url, first_seen, last_seen)"
        " VALUES ('s', '1', 'https://x', 't', 't')"
    )
    conn.commit()
    migrate(conn)
    regions = conn.execute("SELECT key FROM regions").fetchall()
    assert [r[0] for r in regions] == ["palanga"]
