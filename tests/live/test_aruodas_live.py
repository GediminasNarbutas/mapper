"""Live smoke test: ONE real page load of aruodas.lt through the real browser module.

Run by hand: uv run pytest -m live -k aruodas
Rate limited by BrowserFetcher like a real run; do not loop it.

The site is behind PerimeterX. A load is often challenged: that is expected (the
runner then records the source as blocked and the manual-solve flow takes over), so a block
SKIPS this test with the reason instead of failing it. It uses the persistent profile
`data/browser/aruodas`, so a
challenge a human solved earlier (headed, via the app's captcha flow) is honoured; close any
browser window using that profile first."""

import os
from pathlib import Path

import pytest

from app.scraping.browser import BrowserFetcher, SiteBlocked
from app.scraping.sources.aruodas import SOURCE

pytestmark = pytest.mark.live

PROFILES = Path(__file__).resolve().parents[2] / "data" / "browser"


def test_first_apartments_page_parses() -> None:
    fetcher = BrowserFetcher(
        PROFILES,
        headed_sites=frozenset({SOURCE.name}),
        unautomated_sites=frozenset({SOURCE.name}),
        in_container=os.environ.get("IN_CONTAINER") == "1",
    )
    try:
        (url,) = SOURCE.search_urls(("apartment",))
        try:
            page = fetcher.fetch(SOURCE.name, url)
        except SiteBlocked as exc:
            pytest.skip(f"aruodas.lt blocked the headed fetch ({exc.reason}); solve it manually")
        listings, _, raw = SOURCE.parse_list(page.html, page.url)
    finally:
        fetcher.close()
    assert raw >= 1 and len(listings) >= 1
    first = listings[0]
    assert first.source_id and first.price_eur and first.url.startswith("https://www.aruodas.lt/")
