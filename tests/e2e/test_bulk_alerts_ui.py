"""Browser tests for turning price alerts off/on for many listings at once: the ticks, "Select all
shown", the two bulk buttons, and how they follow the Show filter. Run with `pytest -m e2e`."""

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


def open_map(page: Page, server: str) -> int:
    page.goto(server + "/")
    rows = page.locator("#list-body tr")
    expect(rows).not_to_have_count(0)
    return rows.count()


def test_select_all_then_alerts_off_and_on(page: Page, server: str) -> None:
    total = open_map(page, server)
    assert total >= 2
    off, on = page.locator("#btn-alerts-off"), page.locator("#btn-alerts-on")
    expect(off).to_be_disabled()
    expect(on).to_be_disabled()

    page.locator("#pick-all").check()
    expect(page.locator("#list-body input.pick-box:checked")).to_have_count(total)
    expect(off).to_have_text(f"Turn alerts off ({total})")
    expect(on).to_have_text(f"Turn alerts on ({total})")

    off.click()
    expect(page.locator("#bulk-message")).to_have_text(re.compile(rf"off for {total} listing"))
    expect(page.locator("#list-body tr.row-muted")).to_have_count(total)
    # Selection stays, so the same click can be undone.
    expect(off).to_have_text(f"Turn alerts off ({total})")

    on.click()
    expect(page.locator("#bulk-message")).to_have_text(re.compile(rf"on for {total} listing"))
    expect(page.locator("#list-body tr.row-muted")).to_have_count(0)
    assert page.problems == []  # type: ignore[attr-defined]


def test_only_the_ticked_rows_change_and_select_all_shows_partial_state(
    page: Page, server: str
) -> None:
    total = open_map(page, server)
    page.locator("#list-body input.pick-box").first.check()
    expect(page.locator("#btn-alerts-off")).to_have_text("Turn alerts off (1)")
    assert page.locator("#pick-all").evaluate("e => e.indeterminate") is True
    page.locator("#btn-alerts-off").click()
    expect(page.locator("#list-body tr.row-muted")).to_have_count(1)
    assert page.locator("#list-body tr").count() == total
    # Unticking everything disables the buttons again.
    page.locator("#list-body input.pick-box").first.uncheck()
    expect(page.locator("#btn-alerts-off")).to_be_disabled()
    assert page.locator("#pick-all").evaluate("e => e.indeterminate") is False


def test_selection_follows_the_filter_and_survives_a_change_of_filter(
    page: Page, server: str
) -> None:
    open_map(page, server)
    page.locator("#list-body input.pick-box").first.check()
    page.locator("#btn-alerts-off").click()
    expect(page.locator("#list-body tr.row-muted")).to_have_count(1)

    # Filter to "Not ignored", select what is shown, mute it: everything is ignored now.
    page.select_option("select[name=status]", "not_ignored")
    shown = page.locator("#list-body tr")
    expect(page.locator("#list-count")).not_to_have_text("(0)")
    page.locator("#pick-all").check()
    page.locator("#btn-alerts-off").click()
    expect(shown).to_have_count(0)  # nothing is "not ignored" any more
    expect(page.locator("#pick-all")).to_be_disabled()

    page.select_option("select[name=status]", "ignored")
    expect(page.locator("#list-body tr")).not_to_have_count(0)
    expect(page.locator("#list-body tr:not(.row-muted)")).to_have_count(0)
    # Select all of the ignored ones and turn the alerts back on.
    page.locator("#pick-all").check()
    page.locator("#btn-alerts-on").click()
    expect(page.locator("#list-body tr")).to_have_count(0)
    assert page.problems == []  # type: ignore[attr-defined]


def test_server_error_is_shown_and_nothing_changes(page: Page, server: str) -> None:
    open_map(page, server)
    page.route(
        "**/api/listings/price-alerts",
        lambda route: route.fulfill(status=500, content_type="application/json", body="{}"),
    )
    page.locator("#pick-all").check()
    page.locator("#btn-alerts-off").click()
    expect(page.locator("#bulk-message")).to_contain_text("Request failed (500)")
    expect(page.locator("#bulk-message")).to_have_class("error")
    expect(page.locator("#list-body tr.row-muted")).to_have_count(0)
    expect(page.locator("#btn-alerts-off")).to_be_enabled()


def test_bulk_buttons_work_on_a_phone_sized_screen(page: Page, server: str) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(server + "/")
    page.locator("#tabbar button[data-view=list]").click()
    expect(page.locator("#list-body tr").first).to_be_visible()
    page.locator("#pick-all").check()
    page.locator("#btn-alerts-off").click()
    expect(page.locator("#list-body tr.row-muted").first).to_be_visible()
    assert page.problems == []  # type: ignore[attr-defined]


def test_merging_a_select_all_selection_asks_first_and_cancel_changes_nothing(
    page: Page, server: str
) -> None:
    total = open_map(page, server)
    asked: list[str] = []

    def refuse(dialog) -> None:  # noqa: ANN001
        asked.append(dialog.message)
        dialog.dismiss()

    page.on("dialog", refuse)
    page.locator("#pick-all").check()
    page.locator("#btn-duplicates").click()
    expect(page.locator("#btn-duplicates")).to_be_enabled()
    assert len(asked) == 1 and str(total) in asked[0]
    assert page.locator("#list-body tr").count() == total  # nothing was merged
    assert page.problems == []  # type: ignore[attr-defined]
