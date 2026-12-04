"""Browser test: tick two list rows, "Mark as duplicates (N)" merges them into one property,
and "Not the same property" in the popup splits one out again. The decision is stored by the
server, so it also survives a reload. Run with `pytest -m e2e`."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from app.db import repo
from app.db.connection import connect, migrate
from tests.e2e.conftest import run_server
from tests.seed_data import _values

pytestmark = pytest.mark.e2e

SPOT = (55.93, 21.07)  # where the first ad (the group's representative) sits


def prepare(data_dir: Path) -> None:
    conn = connect(data_dir / "mapper.db")
    try:
        migrate(conn)
        # Two ads of one site that no automatic rule would link (other type, other price).
        repo.insert_listing(conn, _values("one", price=150000, lat=SPOT[0], lon=SPOT[1]))
        repo.insert_listing(
            conn, _values("two", type="house", price=400000, area_m2=140.0, lat=55.95, lon=21.05)
        )
        repo.insert_listing(conn, _values("solo", price=90000, lat=55.94, lon=21.04))
        repo.recompute_groups(conn)
    finally:
        conn.close()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    with run_server(tmp_path, prepare) as base:
        yield base


def rows(page: Page):  # noqa: ANN201
    return page.locator("#list-body tr")


def pick(page: Page, price_text: str) -> None:
    rows(page).filter(has_text=price_text).locator("input.pick-box").check()


def test_merge_then_split_by_hand(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(rows(page)).to_have_count(3)
    button = page.locator("#btn-duplicates")
    expect(button).to_have_text("Mark as duplicates (0)")
    expect(button).to_be_disabled()

    pick(page, "€ 150 000")
    expect(button).to_be_disabled()  # one is not enough
    pick(page, "€ 400 000")
    expect(button).to_have_text("Mark as duplicates (2)")
    expect(button).to_be_enabled()
    button.click()

    expect(rows(page)).to_have_count(2)  # one property now
    expect(rows(page).filter(has_text="2 ads")).to_have_count(1)
    expect(button).to_have_text("Mark as duplicates (0)")  # selection cleared

    page.reload()  # stored on the server, not just in the page
    expect(rows(page)).to_have_count(2)

    page.evaluate(
        "([lat, lon]) => window.mapperMap.setView([lat, lon], 18, { animate: false })", SPOT
    )
    page.locator(".leaflet-marker-icon.pin-group").click()
    popup = page.locator(".leaflet-popup").last
    expect(popup.locator(".split-btn")).to_have_count(2)
    popup.locator(".split-btn").first.click()

    expect(rows(page)).to_have_count(3)  # split again: three separate ads
    expect(page.locator(".leaflet-marker-icon.pin-group")).to_have_count(0)
    assert page.problems == []  # type: ignore[attr-defined]


def test_ticked_rows_survive_sorting_and_row_click_is_not_triggered(
    page: Page, server: str
) -> None:
    page.goto(server + "/")
    expect(rows(page)).to_have_count(3)
    pick(page, "€ 90 000")
    page.locator("#list-table th[data-sort=price]").click()
    expect(rows(page).filter(has_text="€ 90 000").locator("input.pick-box")).to_be_checked()
    expect(page.locator("#btn-duplicates")).to_have_text("Mark as duplicates (1)")
    expect(page.locator(".leaflet-popup")).to_have_count(0)  # ticking did not open a popup


def test_server_refusal_is_shown(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(rows(page)).to_have_count(3)
    page.route(
        "**/api/listings/duplicates",
        lambda route: route.fulfill(
            status=422, content_type="application/json", body='{"detail":"nope"}'
        ),
    )
    pick(page, "€ 150 000")
    pick(page, "€ 400 000")
    page.locator("#btn-duplicates").click()
    expect(page.locator("#dup-message")).to_contain_text("nope")
    expect(page.locator("#btn-duplicates")).to_have_text("Mark as duplicates (2)")
