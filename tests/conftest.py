from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import Settings

TEST_USER = "tester"
TEST_PASSWORD = "test-password-123"  # noqa: S105 - test credential, not a real secret


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        app_user=TEST_USER,
        app_password=TEST_PASSWORD,
        data_dir=tmp_path / "data",
        scheduler_enabled=False,  # tests must never start the cron thread
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    # `with` runs the lifespan (dirs + migrations). Client IP is loopback, as a LAN user's would be.
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as c:
        yield c


@pytest.fixture
def auth() -> tuple[str, str]:
    return (TEST_USER, TEST_PASSWORD)
