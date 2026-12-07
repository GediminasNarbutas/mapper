from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import repo
from app.db.connection import connect, migrate
from app.main import create_app
from app.settings import Settings

SEED_AREA = Path(__file__).parents[1] / "seed" / "default_area.geojson"
TEST_USER = "tester"
TEST_PASSWORD = "test-password-123"  # noqa: S105 - test credential, not a real secret


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        app_user=TEST_USER,
        app_password=TEST_PASSWORD,
        data_dir=tmp_path / "data",
        scheduler_enabled=False,  # tests must never start the cron thread
        allowed_hosts=("testserver", "127.0.0.1", "localhost"),
        captcha_solve_enabled=False,  # tests of the solve flow opt in explicitly
        scrape_link_checks=0,  # link-check tests opt in (they count the fetcher's page loads)
        scrape_link_checks_missing=0,
    )


def pin_palanga(conn) -> None:
    """Most tests were written around one region with a 'palanga' seed polygon. A brand-new
    database now starts on Kaunas (migration 010), so those tests start from a Palanga state:
    Palanga active and selected, no other region activated yet, Kaunas without an area. Tests of
    the real defaults use `fresh_client` / `fresh_conn` instead."""
    with conn:
        conn.execute(
            "INSERT INTO regions (key, active, activated_at)"
            " VALUES ('palanga', 1, datetime('now')) ON CONFLICT(key) DO UPDATE SET active = 1"
        )
        conn.execute("DELETE FROM regions WHERE key != 'palanga'")
        conn.execute("UPDATE app_state SET value = 'palanga' WHERE key = 'selected_region'")
        conn.execute("DELETE FROM areas WHERE region = 'kaunas'")
    if repo.count_areas(conn, "palanga") == 0:
        repo.insert_default_area(conn, SEED_AREA.read_text(encoding="utf-8"))


@pytest.fixture
def fresh_client(settings: Settings) -> Iterator[TestClient]:
    # `with` runs the lifespan (dirs + migrations). Client IP is loopback, as a LAN user's would be.
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as c:
        yield c


@pytest.fixture
def client(fresh_client: TestClient) -> TestClient:
    pin_palanga(fresh_client.app.state.db)
    return fresh_client


@pytest.fixture
def auth() -> tuple[str, str]:
    return (TEST_USER, TEST_PASSWORD)


@pytest.fixture
def fresh_conn(settings: Settings):
    settings.ensure_dirs()
    c = connect(settings.db_path)
    migrate(c)
    yield c
    c.close()


@pytest.fixture
def conn(fresh_conn):
    pin_palanga(fresh_conn)
    return fresh_conn
