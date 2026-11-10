"""SQLite connection + a minimal forward-only migration runner."""

import sqlite3
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
NL = chr(10)


def connect(db_path: Path) -> sqlite3.Connection:
    # check_same_thread=False: FastAPI runs sync routes in a thread pool.
    conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def migrate(conn: sqlite3.Connection, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply NNN_*.sql files not yet recorded in schema_migrations. Returns applied names."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " name TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    done = {row["name"] for row in conn.execute("SELECT name FROM schema_migrations")}
    applied: list[str] = []
    for path in sorted(migrations_dir.glob("[0-9][0-9][0-9]_*.sql")):
        if path.name in done:
            continue
        # executescript() commits first and then runs the script in autocommit, so the script
        # opens its own transaction: DDL is transactional in SQLite, so a failing statement
        # leaves neither half the schema change nor a schema_migrations row behind. The
        # bookkeeping row joins the same transaction.
        script = path.read_text(encoding="utf-8")
        try:
            conn.executescript("BEGIN;" + NL + script)  # stays open until the commit below
            conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (path.name,))
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        applied.append(path.name)
    return applied
