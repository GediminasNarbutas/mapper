"""Browser tests for the "Scrape now" menu: choosing regions and sources.

The real scraper must never run, so every POST to /api/runs is answered by the test itself and
the requests are recorded. Run with `pytest -m e2e`.
"""

from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Page, expect

from app.db import repo
from app.db.connection import connect, migrate
from tests.e2e.conftest import run_server
from tests.seed_data import seed_listings

pytestmark = pytest.mark.e2e


def prepare(data_dir: Path) -> None:
    conn = connect(data_dir / "mapper.db")
    try:
        migrate(conn)
        seed_listings(conn)
        # A finished run, so the status polling after "Scrape now" ends at its first check.
        run_id = repo.create_run(conn, "manual")
        repo.finish_run(conn, run_id, "ok")
    finally:
        conn.close()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    with run_server(tmp_path, prepare) as base:
        yield base


@pytest.fixture
def posts(page: Page) -> list[str]:
    """Answers every POST /api/runs with 202 and records its URL."""
    seen: list[str] = []

    def answer(route) -> None:  # noqa: ANN001 - playwright Route
        if route.request.method == "POST":
            seen.append(route.request.url)
            route.fulfill(status=202, content_type="application/json", body='{"status":"started"}')
        else:
            route.continue_()

    page.route("**/api/runs?*", answer)
    return seen


def query_of(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query)


def open_menu(page: Page, server: str) -> None:
    page.goto(server + "/")
    expect(page.locator("#scrape-sources label")).not_to_have_count(0)
    page.click("#scrape-menu > summary")


def region_box(page: Page, name: str):
    return page.locator("#scrape-regions label", has_text=name).locator("input")


def source_box(page: Page, name: str):
    return page.locator("#scrape-sources label", has_text=name).locator("input")


def test_default_is_the_region_on_screen_with_all_sources(
    page: Page, server: str, posts: list[str]
) -> None:
    open_menu(page, server)
    expect(page.locator("#scrape-regions label")).to_have_count(7)
    expect(region_box(page, "Palanga")).to_be_checked()
    expect(region_box(page, "Kaunas")).not_to_be_checked()
    expect(region_box(page, "Kaunas")).to_be_enabled()  # inactive regions can be scraped one-off
    expect(page.locator("#scrape-regions")).to_contain_text("Kaunas (not in daily scrape)")
    expect(source_box(page, "All sources")).to_be_checked()
    expect(source_box(page, "domoplius")).to_be_checked()
    expect(page.locator("#scrape-sources")).to_contain_text("ntpulsas (national crawl)")

    page.click("#btn-scrape")
    expect(page.locator("#btn-scrape")).to_be_enabled()  # polling ended: the run is not running
    assert len(posts) == 1
    assert query_of(posts[0]) == {"regions": ["palanga"]}  # no `sources`: all of them


def test_choosing_one_source_and_two_regions(page: Page, server: str, posts: list[str]) -> None:
    open_menu(page, server)
    region_box(page, "Kaunas").check()
    source_box(page, "All sources").uncheck()
    expect(source_box(page, "domoplius")).not_to_be_checked()
    source_box(page, "domoplius").check()
    expect(source_box(page, "All sources")).not_to_be_checked()  # not every source is ticked

    page.click("#btn-scrape")
    expect(page.locator("#btn-scrape")).to_be_enabled()
    assert query_of(posts[0]) == {"regions": ["palanga,kaunas"], "sources": ["domoplius"]}


def test_sources_follow_the_ticked_regions(page: Page, server: str, posts: list[str]) -> None:
    open_menu(page, server)
    expect(source_box(page, "kurortont")).to_have_count(1)  # Palanga-only source
    region_box(page, "Kaunas").check()
    region_box(page, "Palanga").uncheck()
    expect(source_box(page, "kurortont")).to_have_count(0)
    expect(source_box(page, "domoplius")).to_be_checked()
    region_box(page, "Kaunas").uncheck()
    expect(page.locator("#scrape-sources")).to_contain_text("No source covers")
    page.click("#btn-scrape")
    expect(page.locator("#run-message")).to_have_text("Tick at least one region.")
    assert posts == []


def test_unticking_every_source_sends_nothing(page: Page, server: str, posts: list[str]) -> None:
    open_menu(page, server)
    source_box(page, "All sources").uncheck()
    page.click("#btn-scrape")
    expect(page.locator("#run-message")).to_have_text("Tick at least one source.")
    assert posts == []


def test_changing_the_region_on_screen_resets_the_choice(page: Page, server: str) -> None:
    open_menu(page, server)
    region_box(page, "Kaunas").check()
    source_box(page, "domoplius").uncheck()
    page.select_option("#region", "klaipeda")
    expect(region_box(page, "Klaip")).to_be_checked()
    expect(region_box(page, "Palanga")).not_to_be_checked()
    expect(region_box(page, "Kaunas")).not_to_be_checked()
    expect(source_box(page, "domoplius")).to_be_checked()


def test_a_422_from_the_server_is_shown(page: Page, server: str) -> None:
    page.route(
        "**/api/runs?*",
        lambda route: (
            route.fulfill(
                status=422,
                content_type="application/json",
                body='{"detail":"No chosen source covers <b>x</b>"}',
            )
            if route.request.method == "POST"
            else route.continue_()
        ),
    )
    open_menu(page, server)
    page.click("#btn-scrape")
    expect(page.locator("#run-message")).to_have_text("No chosen source covers <b>x</b>")
    assert page.locator("#run-message b").count() == 0  # text, not markup
    expect(page.locator("#btn-scrape")).to_be_enabled()


def test_region_hint_scrape_now_still_works(page: Page, server: str, posts: list[str]) -> None:
    page.goto(server + "/")
    expect(page.locator("#region option")).to_have_count(7)
    page.select_option("#region", "kaunas")  # first selection activates it and shows the hint
    expect(page.locator("#region-hint")).to_be_visible()
    page.click("#region-hint-scrape")
    expect(page.locator("#region-hint")).to_be_hidden()
    assert len(posts) == 1
    assert query_of(posts[0]) == {"region": ["kaunas"]}
