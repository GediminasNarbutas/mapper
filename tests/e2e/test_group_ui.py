"""Browser test: the same property on two sites is one marker with a count badge, a popup that
links both sites, and one list row saying "2 sites". Run with `pytest -m e2e`."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from app.db import repo
from app.db.connection import connect, migrate
from tests.e2e.conftest import run_server
from tests.seed_data import _values

pytestmark = pytest.mark.e2e

SPOT = (55.93, 21.07)


def prepare(data_dir: Path) -> None:
    conn = connect(data_dir / "mapper.db")
    try:
        migrate(conn)
        same = {"lat": SPOT[0], "lon": SPOT[1], "address": "Vaivorykstes g. 12, Palanga"}
        repo.insert_listing(conn, _values("dup-a", price=150000, area_m2=55.0, **same))
        repo.insert_listing(
            conn,
            _values(
                "dup-b",
                source="kampas",
                url="https://www.kampas.lt/skelbimas/dup-b",
                price=152000,
                area_m2=55.5,
                **same,
            ),
        )
        repo.insert_listing(conn, _values("solo", price=90000, lat=55.95, lon=21.05))
        repo.recompute_groups(conn)  # what the runner does after each scrape
    finally:
        conn.close()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    with run_server(tmp_path, prepare) as base:
        yield base


def test_duplicates_are_one_marker_with_both_links(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(page.locator("#list-body tr")).to_have_count(2)  # 3 ads, one is a group of two
    expect(page.locator("#list-body tr", has_text="2 sites")).to_have_count(1)

    page.evaluate(
        "([lat, lon]) => window.mapperMap.setView([lat, lon], 18, { animate: false })", SPOT
    )
    pin = page.locator(".leaflet-marker-icon.pin-group")
    expect(pin).to_have_count(1)
    expect(pin.locator(".pin-count")).to_have_text("×2")

    pin.click()
    popup = page.locator(".leaflet-popup")
    expect(popup.locator("a.card-link")).to_have_count(2)
    expect(popup).to_contain_text("domoplius: € 150 000")
    expect(popup).to_contain_text("kampas: € 152 000")
    hrefs = [a.get_attribute("href") for a in popup.locator("a.card-link").all()]
    assert sorted(hrefs) == [
        "https://domoplius.lt/skelbimai/dup-a.html",
        "https://www.kampas.lt/skelbimas/dup-b",
    ]
    assert page.problems == []  # type: ignore[attr-defined]  # no CSP or script errors
