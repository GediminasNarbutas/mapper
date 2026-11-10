"""Live smoke test: ONE real page load of pajuriobustai.lt through the real browser module.

Run by hand: uv run pytest -m live -k pajuriobustai
Rate limited by BrowserFetcher like a real run; do not loop it."""

import pytest

from app.scraping.browser import BrowserFetcher
from app.scraping.sources.pajuriobustai import SOURCE

pytestmark = pytest.mark.live


def test_first_houses_page_parses(tmp_path) -> None:
    fetcher = BrowserFetcher(tmp_path / "browser")
    try:
        (url,) = SOURCE.search_urls(("house",))
        page = fetcher.fetch(SOURCE.name, url)
        listings, _, _ = SOURCE.parse_list(page.html, page.url)
    finally:
        fetcher.close()
    assert len(listings) >= 1
    first = listings[0]
    assert first.source_id and first.price_eur and first.url.startswith("https://pajuriobustai.lt/")
