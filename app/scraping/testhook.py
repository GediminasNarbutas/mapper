"""A fake source that gets blocked once, for exercising the CAPTCHA flow end to end.

Only switched on by MAPPER_TEST_FAKE_BLOCK together with MAPPER_TESTING=1 (see Settings), never by
anything the HTTP API can send. With it set, a run contains only this source:
  "1"      block -> pending solve -> (Done) -> second fetch succeeds. No browser is opened.
  "headed" the same, but a real headed browser shows a stand-in challenge page, so the display
           / VNC / noVNC chain can be checked in Docker.
"""

from typing import Any

from app.scraping.base import ListingType, RawListing
from app.scraping.browser import BrowserFetcher, FetchedPage, SiteBlocked

SITE = "fakeblock"
CHALLENGE_URL = (
    "data:text/html,<title>Fake challenge</title>"
    "<body style='font:32px sans-serif;background:%23fde68a'>"
    "<h1>Fake CAPTCHA challenge</h1><p>Mapper manual-solve test page</p></body>"
)


class FakeBlockSource:
    name = SITE
    domain = "fakeblock.test"
    regions = frozenset({"palanga"})

    def search_urls(self, types: tuple[ListingType, ...], region: str | None) -> list[str]:
        return ["https://fakeblock.test/search"]

    def parse_list(self, html: str, page_url: str) -> tuple[list[RawListing], str | None, int]:
        listing = RawListing(
            source=SITE,
            source_id="1",
            url="https://fakeblock.test/listing/1",
            title="Test flat after CAPTCHA",
            type="apartment",
            price_eur=123_000,
            lat=55.95,  # inside the seed polygon
            lon=21.06,
        )
        return [listing], None, 1


class FakeBlockFetcher:
    """Raises SiteBlocked on the first fetch; delegates the headed window to a real browser
    only in "headed" mode."""

    def __init__(self, browser_dir: Any, mode: str) -> None:
        self._real = BrowserFetcher(browser_dir) if mode == "headed" else None
        self._blocked_once = False

    def fetch(self, site: str, url: str) -> FetchedPage:
        if not self._blocked_once:
            self._blocked_once = True
            raise SiteBlocked("test block", url=CHALLENGE_URL)
        return FetchedPage(url=url, status=200, html="")

    def begin_solve(self, site: str, url: str, display: str | None) -> None:
        if self._real is not None:
            self._real.begin_solve(site, url, display)

    def save_parse_failure(self, *args: Any, **kwargs: Any) -> str:
        return ""  # nothing is ever parsed from this fake

    def solve_check(self, site: str) -> str | None:
        return None

    def end_solve(self, site: str) -> None:
        if self._real is not None:
            self._real.end_solve(site)

    def close_site(self, site: str) -> None:
        if self._real is not None:
            self._real.close_site(site)

    def close(self) -> None:
        if self._real is not None:
            self._real.close()
