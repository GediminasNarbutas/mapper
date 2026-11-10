"""Browser tests for "ignore price alerts": the popup button, the list-row bell, the muted look
and the Show "Ignored" / "Not ignored" filter (kept in the URL). Run with `pytest -m e2e`."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from app.db.connection import connect, migrate
from tests.e2e.conftest import run_server
from tests.seed_data import seed_listings, write_thumbnail

pytestmark = pytest.mark.e2e

MUTED = re.compile("row-muted")
APT = (55.92, 21.06)  # seeded apartment (price drop)


def prepare(data_dir: Path) -> None:
    conn = connect(data_dir / "mapper.db")
    try:
        migrate(conn)
        seed_listings(conn)
        write_thumbnail(data_dir)
    finally:
        conn.close()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    with run_server(tmp_path, prepare) as base:
        yield base


def open_map(page: Page, server: str, query: str = "") -> None:
    page.goto(server + "/" + query)
    expect(page.locator("#list-body tr")).not_to_have_count(0)


def zoom_to(page: Page, where: tuple[float, float]) -> None:
    page.evaluate(
        "([lat, lon]) => window.mapperMap.setView([lat, lon], 18, { animate: false })", where
    )


def popup(page: Page):  # noqa: ANN201
    # A refetch re-opens the popup; the old one fades out for a moment, so take the newest.
    return page.locator(".leaflet-popup").last


def apt_row(page: Page):  # noqa: ANN201
    return page.locator("#list-body tr", has_text="€ 150 000")


def test_popup_button_toggles_state_and_muted_style(page: Page, server: str) -> None:
    open_map(page, server)
    zoom_to(page, APT)
    pin = page.locator(".leaflet-marker-icon.pin-apartment.pin-drop")
    pin.click()
    button = popup(page).locator(".alert-toggle")
    expect(button).to_have_text("Ignore price alerts")
    button.click()
    expect(popup(page).locator(".alert-toggle")).to_have_text("Watch price alerts")
    expect(page.locator(".leaflet-marker-icon.pin-muted .pin-mute")).to_have_count(1)
    expect(apt_row(page)).to_have_class(MUTED)
    expect(popup(page).locator(".card-meta")).to_contain_text("price alerts ignored")
    # And back.
    popup(page).locator(".alert-toggle").click()
    expect(popup(page).locator(".alert-toggle")).to_have_text("Ignore price alerts")
    expect(page.locator(".leaflet-marker-icon.pin-muted")).to_have_count(0)
    assert page.problems == []  # type: ignore[attr-defined]


def test_popup_shows_error_when_server_refuses(page: Page, server: str) -> None:
    open_map(page, server)
    zoom_to(page, APT)
    page.route(
        "**/price-alerts",
        lambda route: route.fulfill(status=500, content_type="application/json", body="{}"),
    )
    page.locator(".leaflet-marker-icon.pin-apartment.pin-drop").click()
    popup(page).locator(".alert-toggle").click()
    expect(popup(page).locator(".alert-error")).to_contain_text("Request failed (500)")
    expect(popup(page).locator(".alert-toggle")).to_have_text("Ignore price alerts")
    expect(page.locator(".leaflet-marker-icon.pin-muted")).to_have_count(0)


def test_list_row_toggle_works_with_keyboard(page: Page, server: str) -> None:
    open_map(page, server)
    button = apt_row(page).locator("button.mute-btn")
    expect(button).to_have_attribute("aria-label", "Ignore price alerts")
    button.focus()
    page.keyboard.press("Enter")
    row = apt_row(page)
    expect(row).to_have_class(MUTED)
    expect(row.locator("button.mute-btn")).to_have_attribute(
        "aria-label", "Watch price alerts (currently ignored)"
    )
    # Persisted server side: survives a reload.
    page.reload()
    expect(apt_row(page)).to_have_class(MUTED)
    apt_row(page).locator("button.mute-btn").click()
    expect(apt_row(page)).not_to_have_class(MUTED)
    assert page.problems == []  # type: ignore[attr-defined]


def test_show_filter_ignored_and_not_ignored_persists_in_url(page: Page, server: str) -> None:
    open_map(page, server)
    apt_row(page).locator("button.mute-btn").click()
    expect(apt_row(page)).to_have_class(MUTED)

    page.select_option("select[name=status]", "ignored")
    expect(page.locator("#list-body tr")).to_have_count(1)
    expect(page.locator("#list-count")).to_have_text("(1)")
    zoom_to(page, APT)
    expect(page.locator(".leaflet-marker-icon.pin-muted")).to_have_count(1)
    assert "status=ignored" in page.url

    page.reload()
    expect(page.locator("select[name=status]")).to_have_value("ignored")
    expect(page.locator("#list-body tr")).to_have_count(1)

    page.select_option("select[name=status]", "not_ignored")
    expect(page.locator("#list-body tr")).to_have_count(5)
    expect(apt_row(page)).to_have_count(0)
    assert "status=not_ignored" in page.url
    page.reload()
    expect(page.locator("select[name=status]")).to_have_value("not_ignored")
    expect(page.locator("#list-body tr")).to_have_count(5)

    # Still visible under "All".
    page.select_option("select[name=status]", "all")
    expect(page.locator("#list-body tr")).to_have_count(6)
    assert page.problems == []  # type: ignore[attr-defined]
