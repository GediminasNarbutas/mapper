"""Runner lifecycle with a fake Source and fake fetcher: no browser, no network."""

import dataclasses
from pathlib import Path

import httpx
import pytest

from app.core.regions import REGION_KEYS
from app.db import repo
from app.scraping import runner
from app.scraping.base import ListingType, NoResults, RawListing
from app.scraping.browser import FetchedPage, SiteBlocked
from app.scraping.runner import RunResult, download_thumbnail, run_scrape
from app.settings import Settings

SEED_AREA = Path(__file__).parents[2] / "seed" / "default_area.geojson"
INSIDE = (55.95, 21.06)  # (lat, lon) inside the seed polygon
OUTSIDE = (55.95, 21.50)

JPEG = b"\xff\xd8\xff\xe0fake-jpeg"


def raw(source_id: str, price: int | None = 100_000, coords=INSIDE, **kw) -> RawListing:
    values = {
        "source": "fake",
        "source_id": source_id,
        "url": f"https://fake.lt/{source_id}",
        "title": f"Butas {source_id}",
        "type": "apartment",
        "price_eur": price,
        "area_m2": 50.0,
        "address": "Palanga",
        "lat": coords[0] if coords else None,
        "lon": coords[1] if coords else None,
        "thumbnail_url": None,
    }
    return RawListing(**{**values, **kw})


class FakeSource:
    """Pages are {url: (listings, next_url)} or {url: (listings, next_url, raw_count)};
    raw_count defaults to len(listings). Tests mutate `pages` between runs."""

    domain = "fake.lt"
    regions = frozenset(REGION_KEYS)

    def __init__(self, name: str = "fake", pages: dict | None = None) -> None:
        self.name = name
        self.pages = pages if pages is not None else {}
        self.start_urls = ["https://fake.lt/search"]
        self.searched: list[str | None] = []  # region of each search_urls call

    def search_urls(self, types: tuple[ListingType, ...], region: str | None) -> list[str]:
        self.searched.append(region)
        return list(self.start_urls)

    def parse_list(self, html: str, page_url: str):
        listings, next_url, *rest = self.pages[page_url]
        raw_count = rest[0] if rest else len(listings)
        found = [dataclasses.replace(item, source=self.name) for item in listings]
        return found, next_url, raw_count


class FakeFetcher:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.errors: dict[str, Exception] = {}  # url -> exception to raise
        self.closed_sites: list[str] = []

    def fetch(self, site: str, url: str) -> FetchedPage:
        self.calls.append((site, url))
        if url in self.errors:
            raise self.errors[url]
        return FetchedPage(url=url, status=200, html="")

    def close_site(self, site: str) -> None:
        self.closed_sites.append(site)

    def close(self) -> None:
        pass


class FakeGeocoder:
    """Embedded coords -> exact, otherwise a fixed approximate point inside the area."""

    def resolve(self, listing: RawListing):
        if listing.lat is not None:
            return listing.lat, listing.lon, "exact"
        return 55.9175, 21.0686, "approx"

    def close(self) -> None:
        pass


def go(settings: Settings, sources, fetcher: FakeFetcher | None = None, **kw) -> RunResult:
    return run_scrape(
        settings,
        sources,
        "manual",
        fetcher=fetcher or FakeFetcher(),
        geocoder=kw.pop("geocoder", FakeGeocoder()),
        http_client=kw.pop("http_client", httpx.Client(transport=httpx.MockTransport(_no_http))),
        **kw,
    )


def _no_http(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected HTTP request {request.url}")


def row(conn, source_id: str, source: str = "fake"):
    return repo.get_listing(conn, source, source_id)


def test_new_listings_are_stored_with_flags_and_price_history(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1"), raw("2", coords=OUTSIDE)], None)})
    result = go(settings, [src])

    assert result.status == "ok"
    assert (result.sources[0].found, result.sources[0].new) == (2, 2)
    inside, outside = row(conn, "1"), row(conn, "2")
    assert inside["in_polygon"] == 1 and inside["geo_precision"] == "exact"
    assert outside["in_polygon"] == 0
    assert inside["first_seen"] and inside["last_seen"] and inside["removed_at"] is None
    history = conn.execute("SELECT price FROM price_history WHERE listing_id = ?", (inside["id"],))
    assert [r["price"] for r in history] == [100_000]
    # only the in-polygon listing is worth a notification
    assert [e.source_id for e in result.new_in_polygon] == ["1"]


def test_run_rows_are_recorded(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1")], None)})
    result = go(settings, [src])
    run = repo.list_runs(conn, 1)[0]
    assert run["id"] == result.run_id and run["status"] == "ok" and run["finished_at"]
    assert run["trigger"] == "manual"
    rs = run["sources"][0]
    assert (rs["source"], rs["status"], rs["found"], rs["new_count"], rs["blocked"]) == (
        "fake",
        "ok",
        1,
        1,
        0,
    )


def test_rerun_without_changes_creates_no_duplicates(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1"), raw("2")], None)})
    go(settings, [src])
    second = go(settings, [src])
    assert conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0] == 2
    s = second.sources[0]
    assert (s.new, s.updated, s.price_changed, s.removed) == (0, 0, 0, 0)
    assert second.new_in_polygon == []


def test_field_change_counts_as_update_and_price_drop_is_recorded(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1", price=100_000)], None)})
    go(settings, [src])
    src.pages["https://fake.lt/search"] = ([raw("1", price=90_000, title="Cheaper")], None)
    result = go(settings, [src])

    s = result.sources[0]
    assert (s.new, s.updated, s.price_changed) == (0, 1, 1)
    listing = row(conn, "1")
    assert listing["price"] == 90_000 and listing["title"] == "Cheaper"
    history = conn.execute("SELECT price FROM price_history ORDER BY id").fetchall()
    assert [r["price"] for r in history] == [100_000, 90_000]
    assert [(e.price, e.old_price) for e in result.price_drops] == [(90_000, 100_000)]


def test_price_increase_is_recorded_but_not_a_drop(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1", price=100_000)], None)})
    go(settings, [src])
    src.pages["https://fake.lt/search"] = ([raw("1", price=120_000)], None)
    result = go(settings, [src])
    assert result.sources[0].price_changed == 1
    assert result.price_drops == []
    assert conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0] == 2


def test_removed_after_two_successful_runs_and_restored_when_back(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1"), raw("2")], None)})
    go(settings, [src])

    src.pages["https://fake.lt/search"] = ([raw("1")], None)  # "2" disappears
    first_miss = go(settings, [src])
    assert row(conn, "2")["removed_at"] is None and row(conn, "2")["missed_runs"] == 1
    assert first_miss.sources[0].removed == 0

    second_miss = go(settings, [src])
    assert row(conn, "2")["removed_at"] is not None
    assert second_miss.sources[0].removed == 1
    assert row(conn, "1")["removed_at"] is None

    third = go(settings, [src])  # already removed: not counted again
    assert third.sources[0].removed == 0

    src.pages["https://fake.lt/search"] = ([raw("1"), raw("2")], None)  # "2" is back
    go(settings, [src])
    restored = row(conn, "2")
    assert restored["removed_at"] is None and restored["missed_runs"] == 0


def test_miss_counter_resets_when_seen_again(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1"), raw("2")], None)})
    go(settings, [src])
    src.pages["https://fake.lt/search"] = ([raw("1")], None)
    go(settings, [src])  # one miss for "2"
    src.pages["https://fake.lt/search"] = ([raw("1"), raw("2")], None)
    go(settings, [src])  # seen: counter back to 0
    src.pages["https://fake.lt/search"] = ([raw("1")], None)
    go(settings, [src])  # a single miss again, not two in total
    assert row(conn, "2")["removed_at"] is None


def test_blocked_run_does_not_count_as_a_miss(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1")], None)})
    go(settings, [src])

    fetcher = FakeFetcher()
    fetcher.errors["https://fake.lt/search"] = SiteBlocked("HTTP 403")
    for _ in range(3):
        result = go(settings, [src], fetcher=fetcher)
    s = result.sources[0]
    assert s.status == "blocked" and s.error == "HTTP 403"
    assert row(conn, "1")["missed_runs"] == 0 and row(conn, "1")["removed_at"] is None
    rs = repo.list_runs(conn, 1)[0]["sources"][0]
    assert rs["blocked"] == 1 and rs["status"] == "blocked"
    assert result.status == "failed"


def test_failed_run_does_not_count_as_a_miss(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1")], None)})
    go(settings, [src])
    fetcher = FakeFetcher()
    fetcher.errors["https://fake.lt/search"] = RuntimeError("boom " + "x" * 1000)
    result = go(settings, [src], fetcher=fetcher)
    assert result.sources[0].status == "failed"
    assert len(result.sources[0].error or "") <= 300
    assert row(conn, "1")["missed_runs"] == 0


def test_zero_listings_everywhere_is_treated_as_blocked(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([], None)})
    result = go(settings, [src])
    assert result.sources[0].status == "blocked"


def test_failure_in_one_source_does_not_stop_the_other(settings, conn) -> None:
    bad = FakeSource("bad", pages={"https://fake.lt/search": ([raw("1")], None)})
    good = FakeSource("good", pages={"https://fake.lt/search": ([raw("9")], None)})

    class ExplodingFetcher(FakeFetcher):
        def fetch(self, site: str, url: str) -> FetchedPage:
            if site == "bad":
                raise RuntimeError("bad site is down")
            return super().fetch(site, url)

    result = go(settings, [bad, good], fetcher=ExplodingFetcher())
    assert [(s.name, s.status) for s in result.sources] == [("bad", "failed"), ("good", "ok")]
    assert result.status == "partial"
    assert row(conn, "9", "good") is not None


def test_pagination_follows_next_and_stops_on_last_page(settings, conn) -> None:
    src = FakeSource(
        pages={
            "https://fake.lt/search": ([raw("1"), raw("2")], "https://fake.lt/search?page=2"),
            "https://fake.lt/search?page=2": ([raw("3")], None),
        }
    )
    fetcher = FakeFetcher()
    result = go(settings, [src], fetcher=fetcher)
    assert result.sources[0].found == 3
    assert [u for _, u in fetcher.calls] == [
        "https://fake.lt/search",
        "https://fake.lt/search?page=2",
    ]


def test_pagination_stops_when_a_page_has_no_new_ids(settings, conn) -> None:
    # A site that keeps serving the same page for ?page=N must not loop forever.
    src = FakeSource(
        pages={
            "https://fake.lt/search": ([raw("1")], "https://fake.lt/search?page=2"),
            "https://fake.lt/search?page=2": ([raw("1")], "https://fake.lt/search?page=3"),
        }
    )
    fetcher = FakeFetcher()
    go(settings, [src], fetcher=fetcher)
    assert len(fetcher.calls) == 2


def test_page_cap_stops_and_skips_removal_logic(settings, conn) -> None:
    pages = {
        f"https://fake.lt/search?page={n}": (
            [raw(f"p{n}")],
            f"https://fake.lt/search?page={n + 1}" if n < 9 else None,
        )
        for n in range(1, 10)
    }
    pages["https://fake.lt/search"] = ([raw("first")], "https://fake.lt/search?page=1")
    src = FakeSource(pages=pages)
    go(settings, [src])  # stores everything up to the cap (default 20 > 10 pages: all of them)

    capped = dataclasses.replace(settings, scrape_max_pages=2)
    fetcher = FakeFetcher()
    result = go(capped, [src], fetcher=fetcher)
    assert len(fetcher.calls) == 2
    assert result.sources[0].status == "ok"
    # A partial crawl proves nothing about the listings it did not reach.
    assert result.sources[0].removed == 0
    assert row(conn, "p5")["missed_runs"] == 0


def test_in_polygon_follows_the_default_area_and_can_be_recomputed(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1")], None)})
    go(settings, [src])
    assert row(conn, "1")["in_polygon"] == 1

    small_area = [(21.0, 55.0), (21.01, 55.0), (21.01, 55.01), (21.0, 55.0)]
    changed = repo.recompute_in_polygon(conn, small_area)
    assert changed == 1 and row(conn, "1")["in_polygon"] == 0


def test_listing_without_any_location_has_null_in_polygon(settings, conn) -> None:
    class NoGeo:
        def resolve(self, listing):
            return None

        def close(self) -> None:
            pass

    src = FakeSource(pages={"https://fake.lt/search": ([raw("1", coords=None)], None)})
    go(settings, [src], geocoder=NoGeo())
    listing = row(conn, "1")
    assert listing["lat"] is None and listing["in_polygon"] is None


# ---- detail pages ---------------------------------------------------------------------------


class DetailSource(FakeSource):
    """List pages have no coordinates; the detail page provides them."""

    def parse_detail(self, html: str, listing: RawListing) -> RawListing:
        return dataclasses.replace(listing, lat=INSIDE[0], lon=INSIDE[1])


def test_detail_fetched_once_then_exact_coordinates_are_reused(settings, conn) -> None:
    src = DetailSource(pages={"https://fake.lt/search": ([raw("1", coords=None)], None)})
    fetcher = FakeFetcher()
    go(settings, [src], fetcher=fetcher)
    assert ("fake", "https://fake.lt/1") in fetcher.calls
    assert row(conn, "1")["geo_precision"] == "exact"

    fetcher2 = FakeFetcher()
    go(settings, [src], fetcher=fetcher2)
    assert ("fake", "https://fake.lt/1") not in fetcher2.calls  # coords already known
    assert row(conn, "1")["lat"] == INSIDE[0]


def test_detail_cap_limits_fetches(settings, conn) -> None:
    items = [raw(str(i), coords=None) for i in range(5)]
    src = DetailSource(pages={"https://fake.lt/search": (items, None)})
    fetcher = FakeFetcher()
    go(dataclasses.replace(settings, scrape_max_details=2), [src], fetcher=fetcher)
    detail_calls = [u for _, u in fetcher.calls if u != "https://fake.lt/search"]
    assert len(detail_calls) == 2
    assert row(conn, "4")["geo_precision"] == "approx"  # fell back to the centroid


def test_detail_failure_only_costs_that_listing_its_exact_position(settings, conn) -> None:
    src = DetailSource(pages={"https://fake.lt/search": ([raw("1", coords=None)], None)})
    fetcher = FakeFetcher()
    fetcher.errors["https://fake.lt/1"] = RuntimeError("HTTP 404")
    result = go(settings, [src], fetcher=fetcher)
    assert result.sources[0].status == "ok"
    assert row(conn, "1")["geo_precision"] == "approx"


def test_block_on_detail_page_blocks_the_source(settings, conn) -> None:
    src = DetailSource(pages={"https://fake.lt/search": ([raw("1", coords=None)], None)})
    fetcher = FakeFetcher()
    fetcher.errors["https://fake.lt/1"] = SiteBlocked("HTTP 429")
    assert go(settings, [src], fetcher=fetcher).sources[0].status == "blocked"


def test_detail_url_off_domain_is_not_fetched(settings, conn) -> None:
    item = raw("1", coords=None, url="https://evil.example/1")
    src = DetailSource(pages={"https://fake.lt/search": ([item], None)})
    fetcher = FakeFetcher()
    go(settings, [src], fetcher=fetcher)
    assert [u for _, u in fetcher.calls] == ["https://fake.lt/search"]


def test_unresolvable_detail_is_not_refetched_every_run(settings, conn) -> None:
    class NoCoords(DetailSource):
        def parse_detail(self, html: str, listing: RawListing) -> RawListing:
            return dataclasses.replace(listing, address="Svencelės g., Svencelė")

    src = NoCoords(pages={"https://fake.lt/search": ([raw("1", coords=None, address=None)], None)})
    fetcher = FakeFetcher()
    go(settings, [src], fetcher=fetcher)
    assert ("fake", "https://fake.lt/1") in fetcher.calls
    assert row(conn, "1")["detail_fetched_at"]

    again = FakeFetcher()
    go(settings, [src], fetcher=again)
    assert ("fake", "https://fake.lt/1") not in again.calls  # fetched < 7 days ago
    # the list page lacks the address; it is seeded from the row, not lost
    assert row(conn, "1")["address"] == "Svencelės g., Svencelė"


def test_detail_is_refetched_after_seven_days(settings, conn) -> None:
    src = DetailSource(pages={"https://fake.lt/search": ([raw("1", coords=None)], None)})
    src.parse_detail = lambda html, listing: listing  # type: ignore[method-assign]
    go(settings, [src])
    stale = "2000-01-01T00:00:00Z"
    conn.execute("UPDATE listings SET detail_fetched_at = ?", (stale,))
    conn.commit()
    fetcher = FakeFetcher()
    go(settings, [src], fetcher=fetcher)
    assert ("fake", "https://fake.lt/1") in fetcher.calls
    assert row(conn, "1")["detail_fetched_at"] > stale


def test_failed_detail_fetch_is_not_retried_daily(settings, conn) -> None:
    src = DetailSource(pages={"https://fake.lt/search": ([raw("1", coords=None)], None)})
    fetcher = FakeFetcher()
    fetcher.errors["https://fake.lt/1"] = RuntimeError("HTTP 404")
    go(settings, [src], fetcher=fetcher)
    again = FakeFetcher()
    again.errors["https://fake.lt/1"] = RuntimeError("HTTP 404")
    go(settings, [src], fetcher=again)
    assert ("fake", "https://fake.lt/1") not in again.calls


def test_blocked_detail_fetch_does_not_stamp_the_listing(settings, conn) -> None:
    src = DetailSource(pages={"https://fake.lt/search": ([raw("1", coords=None)], None)})
    first = FakeFetcher()
    go(settings, [src], fetcher=first)  # listing stored (and stamped) by a good run
    conn.execute("UPDATE listings SET detail_fetched_at = NULL, geo_precision = 'approx'")
    conn.commit()
    blocked = FakeFetcher()
    blocked.errors["https://fake.lt/1"] = SiteBlocked("HTTP 429")
    go(settings, [src], fetcher=blocked)
    assert row(conn, "1")["detail_fetched_at"] is None


# ---- thumbnails -----------------------------------------------------------------------------


def image_client(
    calls: list[str], content_type: str = "image/jpeg", body: bytes = JPEG
) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=body, headers={"content-type": content_type})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_thumbnail_downloaded_once_and_path_stored(settings, conn) -> None:
    item = raw("1", thumbnail_url="https://fake.lt/img/1.jpg")
    src = FakeSource(pages={"https://fake.lt/search": ([item], None)})
    calls: list[str] = []
    go(settings, [src], http_client=image_client(calls))
    stored = row(conn, "1")["thumbnail_path"]
    assert stored == "fake/1.jpg"
    assert (settings.thumbnails_dir / stored).read_bytes() == JPEG

    go(settings, [src], http_client=image_client(calls))
    assert len(calls) == 1  # second run: file exists, no download


def test_thumbnail_downloaded_again_if_file_vanished(settings, conn) -> None:
    item = raw("1", thumbnail_url="https://fake.lt/img/1.jpg")
    src = FakeSource(pages={"https://fake.lt/search": ([item], None)})
    calls: list[str] = []
    go(settings, [src], http_client=image_client(calls))
    (settings.thumbnails_dir / "fake/1.jpg").unlink()
    go(settings, [src], http_client=image_client(calls))
    assert len(calls) == 2


def test_thumbnail_rejects_non_images_oversize_and_http(tmp_path) -> None:
    calls: list[str] = []
    html = image_client(calls, content_type="text/html", body=b"<html>")
    assert download_thumbnail(html, "https://x.lt/a", tmp_path, "s", "1") is None
    big = image_client(calls, body=b"x" * (2 * 1024 * 1024 + 1))
    assert download_thumbnail(big, "https://x.lt/a", tmp_path, "s", "1") is None
    ok = image_client(calls)
    assert download_thumbnail(ok, "http://x.lt/a", tmp_path, "s", "1") is None  # not https
    assert download_thumbnail(ok, "https://x.lt/a", tmp_path, "s", "../evil") is None
    assert not list(tmp_path.rglob("*.*"))  # nothing was written


def test_thumbnail_failure_does_not_fail_the_listing(settings, conn) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    item = raw("1", thumbnail_url="https://fake.lt/img/1.jpg")
    src = FakeSource(pages={"https://fake.lt/search": ([item], None)})
    result = go(settings, [src], http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert result.sources[0].status == "ok"
    assert row(conn, "1")["thumbnail_path"] is None


def test_stale_running_rows_are_closed_at_startup(settings, conn) -> None:
    run_id = repo.create_run(conn, "manual")
    repo.create_run_source(conn, run_id, "fake")
    assert repo.fail_stale_runs(conn) == 1
    run = repo.list_runs(conn, 1)[0]
    assert run["status"] == "failed" and run["sources"][0]["status"] == "failed"


# ---- review fixes ---------------------------------------------------------------------------


def test_off_domain_thumbnail_is_not_downloaded(settings, conn) -> None:
    item = raw("1", thumbnail_url="https://evil.example/1.jpg")
    src = FakeSource(pages={"https://fake.lt/search": ([item], None)})
    calls: list[str] = []
    go(settings, [src], http_client=image_client(calls))
    assert calls == [] and row(conn, "1")["thumbnail_path"] is None


def test_thumbnail_from_declared_image_host_is_downloaded(settings, conn) -> None:
    item = raw("1", thumbnail_url="https://cdn.fake-img.net/1.jpg")
    src = FakeSource(pages={"https://fake.lt/search": ([item], None)})
    src.image_hosts = ("fake.lt", "fake-img.net")  # type: ignore[attr-defined]
    calls: list[str] = []
    go(settings, [src], http_client=image_client(calls))
    assert len(calls) == 1


def test_off_domain_next_url_is_never_fetched(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1")], "https://evil.example/p2")})
    fetcher = FakeFetcher()
    result = go(settings, [src], fetcher=fetcher)
    assert [u for _, u in fetcher.calls] == ["https://fake.lt/search"]
    assert result.sources[0].status == "failed"


def test_empty_page_with_next_page_is_a_soft_block_and_counts_no_misses(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1"), raw("2")], None)})
    go(settings, [src])
    src.pages = {
        "https://fake.lt/search": ([raw("1")], "https://fake.lt/search?page=2"),
        "https://fake.lt/search?page=2": ([], "https://fake.lt/search?page=3"),
    }
    result = go(settings, [src])
    assert result.sources[0].status == "blocked"
    assert result.sources[0].removed == 0
    assert row(conn, "2")["missed_runs"] == 0


def test_page_whose_cards_were_all_filtered_out_is_not_a_soft_block(settings, conn) -> None:
    # e.g. an all-sold page: the parser saw 5 cards and dropped them all, a next page exists
    src = FakeSource(
        pages={
            "https://fake.lt/search": ([], "https://fake.lt/search?page=2", 5),
            "https://fake.lt/search?page=2": ([raw("1")], None),
        }
    )
    result = go(settings, [src])
    assert result.sources[0].status == "ok"
    assert (result.sources[0].found, result.sources[0].new) == (1, 1)


def test_all_filtered_everywhere_is_still_a_soft_block(settings, conn) -> None:
    # raw cards exist but nothing is for sale anywhere: no removal bookkeeping on that basis
    src = FakeSource(pages={"https://fake.lt/search": ([], None, 3)})
    assert go(settings, [src]).sources[0].status == "blocked"


def test_repeated_page_at_the_end_still_counts_as_complete(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1"), raw("2")], None)})
    go(settings, [src])
    src.pages = {
        "https://fake.lt/search": ([raw("1")], "https://fake.lt/search?page=2"),
        "https://fake.lt/search?page=2": ([raw("1")], None),
    }
    go(settings, [src])
    assert row(conn, "2")["missed_runs"] == 1


def _unclosed_http() -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(_no_http))


def test_close_failures_still_finish_the_run(settings, conn, monkeypatch) -> None:
    class BadClose(FakeFetcher):
        def close(self) -> None:
            raise RuntimeError("close failed")

    monkeypatch.setattr(runner, "BrowserFetcher", lambda *_a, **_k: BadClose())
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1")], None)})
    with pytest.raises(RuntimeError, match="close failed"):
        run_scrape(settings, [src], "manual", geocoder=FakeGeocoder(), http_client=_unclosed_http())
    assert repo.list_runs(conn, 1)[0]["status"] == "ok"


def test_nothing_leaks_when_create_run_fails(settings, monkeypatch) -> None:
    closed: list[str] = []

    class Tracking(FakeFetcher):
        def close(self) -> None:
            closed.append("fetcher")

    def boom(*_args):
        raise OSError("db full")

    monkeypatch.setattr(runner.repo, "create_run", boom)
    monkeypatch.setattr(runner, "BrowserFetcher", lambda *_a, **_k: Tracking())
    with pytest.raises(OSError):
        run_scrape(settings, [], "manual", geocoder=FakeGeocoder(), http_client=_unclosed_http())
    assert closed == ["fetcher"]


def test_missing_fields_on_rescrape_keep_stored_values(settings, conn) -> None:
    full = raw("1", price=100_000, rooms=3, plot_ares=5.0, address="Vaivorykštės g., Palanga")
    src = FakeSource(pages={"https://fake.lt/search": ([full], None)})
    go(settings, [src])
    sparse = raw("1", price=None, area_m2=None, rooms=None, plot_ares=None, address=None)
    src.pages = {"https://fake.lt/search": ([sparse], None)}
    go(settings, [src])
    r = row(conn, "1")
    assert (r["price"], r["area_m2"], r["rooms"], r["plot_ares"]) == (100_000, 50.0, 3, 5.0)
    assert r["address"] == "Vaivorykštės g., Palanga"


def test_thumbnail_download_has_a_total_deadline(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(runner, "THUMBNAIL_DEADLINE_S", -1.0)
    client = image_client([])
    assert download_thumbnail(client, "https://x.lt/a", tmp_path, "s", "1") is None
    assert not list(tmp_path.rglob("*.*"))


# ---- cross-site dedupe after a run ---------------------------------------------------------


def group_of(conn, listing_id: int):
    return repo.get_group_id(conn, listing_id)


def test_run_groups_duplicates_and_announces_the_property_once(settings, conn) -> None:
    a = FakeSource("site_a", {"https://fake.lt/search": ([raw("1", address="Gatve g. 5")], None)})
    b = FakeSource("site_b", {"https://fake.lt/search": ([raw("9", address="Gatve g. 5")], None)})
    result = go(settings, [a, b])

    first, second = row(conn, "1", "site_a"), row(conn, "9", "site_b")
    assert group_of(conn, first["id"]) == group_of(conn, second["id"]) == first["id"]
    # Found in the same run on two sites: one "new" event, the oldest, listing the other site.
    assert [e.source for e in result.new_in_polygon] == ["site_a"]
    assert result.new_in_polygon[0].also_on == ["site_b"]


def test_listing_joining_an_existing_group_is_not_new(settings, conn) -> None:
    a = FakeSource("site_a", {"https://fake.lt/search": ([raw("1")], None)})
    first = go(settings, [a])
    assert len(first.new_in_polygon) == 1

    b = FakeSource("site_b", {"https://fake.lt/search": ([raw("9")], None)})
    second = go(settings, [b])
    assert second.sources[0].new == 1  # stored as a new row...
    assert second.new_in_polygon == []  # ...but not announced: same property as site_a's
    assert group_of(conn, row(conn, "9", "site_b")["id"]) == row(conn, "1", "site_a")["id"]


def test_weak_link_to_older_member_is_announced_as_possibly_the_same(settings, conn) -> None:
    # Same address but one side has no size: only a weak link, so it must not go silent.
    a = FakeSource("site_a", {"https://fake.lt/search": ([raw("1", address="Gatve g. 5")], None)})
    go(settings, [a])
    b_raw = raw("9", address="Gatve g. 5", area_m2=None)
    b = FakeSource("site_b", {"https://fake.lt/search": ([b_raw], None)})
    result = go(settings, [b])
    assert group_of(conn, row(conn, "9", "site_b")["id"]) == row(conn, "1", "site_a")["id"]
    assert [e.source for e in result.new_in_polygon] == ["site_b"]
    assert result.new_in_polygon[0].possibly_same_as == ["site_a"]
    assert result.new_in_polygon[0].also_on == []


def test_strong_link_to_older_member_is_suppressed_and_logged(settings, conn, caplog) -> None:
    a = FakeSource("site_a", {"https://fake.lt/search": ([raw("1")], None)})
    go(settings, [a])
    b = FakeSource("site_b", {"https://fake.lt/search": ([raw("9")], None)})
    with caplog.at_level("INFO"):
        result = go(settings, [b])
    assert result.new_in_polygon == []
    new_id = row(conn, "9", "site_b")["id"]
    group = row(conn, "1", "site_a")["id"]
    assert f"event=notify_suppressed listing_id={new_id} group_id={group}" in caplog.text


def test_price_drop_on_a_group_member_still_notifies(settings, conn) -> None:
    a = FakeSource("site_a", {"https://fake.lt/search": ([raw("1")], None)})
    b = FakeSource("site_b", {"https://fake.lt/search": ([raw("9")], None)})
    go(settings, [a, b])
    b.pages["https://fake.lt/search"] = ([raw("9", price=95_000)], None)
    result = go(settings, [b])
    assert [e.source for e in result.price_drops] == ["site_b"]


# ---- ignored price alerts ------------------------------------------------------------------


def test_price_drop_of_ignored_listing_is_suppressed_and_logged(settings, conn, caplog) -> None:
    a = FakeSource("site_a", {"https://fake.lt/search": ([raw("1")], None)})
    go(settings, [a])
    listing_id = row(conn, "1", "site_a")["id"]
    assert repo.set_price_alerts_ignored(conn, listing_id, True)
    a.pages["https://fake.lt/search"] = ([raw("1", price=90_000)], None)
    with caplog.at_level("INFO"):
        result = go(settings, [a])
    assert result.price_drops == []
    assert row(conn, "1", "site_a")["price"] == 90_000  # still tracked, only the alert is muted
    expected = f"event=notify_suppressed reason=price_alerts_ignored listing_id={listing_id}"
    assert expected in caplog.text


def test_group_inherited_ignore_suppresses_drop_of_later_member(settings, conn) -> None:
    a = FakeSource("site_a", {"https://fake.lt/search": ([raw("1")], None)})
    go(settings, [a])
    repo.set_price_alerts_ignored(conn, row(conn, "1", "site_a")["id"], True)
    b = FakeSource("site_b", {"https://fake.lt/search": ([raw("9")], None)})
    go(settings, [b])  # joins a's group in this run
    b.pages["https://fake.lt/search"] = ([raw("9", price=95_000)], None)
    result = go(settings, [b])
    assert result.price_drops == []


def test_ignore_does_not_affect_new_alerts_or_other_drops(settings, conn) -> None:
    a = FakeSource(
        "site_a", {"https://fake.lt/search": ([raw("1"), raw("2", address="Kita g. 9")], None)}
    )
    go(settings, [a])
    repo.set_price_alerts_ignored(conn, row(conn, "1", "site_a")["id"], True)
    a.pages["https://fake.lt/search"] = (
        [
            raw("1", price=90_000),
            raw("2", price=80_000, address="Kita g. 9"),
            raw("3", address="Trecia g. 1"),
        ],
        None,
    )
    result = go(settings, [a])
    assert [e.source_id for e in result.price_drops] == ["2"]
    assert [e.source_id for e in result.new_in_polygon] == ["3"]


def test_each_sites_browser_is_closed_after_its_last_job_before_the_next_site(
    settings, conn
) -> None:
    events: list[str] = []

    class Ordered(FakeFetcher):
        def fetch(self, site, url):
            events.append(f"fetch {site}")
            return super().fetch(site, url)

        def close_site(self, site):
            events.append(f"close {site}")
            super().close_site(site)

    pages = {"https://fake.lt/search": ([raw("1")], None)}
    first, second = FakeSource("one", dict(pages)), FakeSource("two", dict(pages))
    fetcher = Ordered()
    go(settings, [first, second], fetcher)
    assert fetcher.closed_sites == ["one", "two"]  # once per source, not once per region
    assert events.index("close one") < events.index("fetch two")
    assert events[-1] == "close two"


def test_the_browser_is_closed_even_when_the_last_job_failed(settings, conn) -> None:
    fetcher = FakeFetcher()
    fetcher.errors["https://fake.lt/search"] = RuntimeError("boom")
    go(settings, [FakeSource("one", {})], fetcher)
    assert fetcher.closed_sites == ["one"]


def test_a_failing_close_site_does_not_fail_the_run(settings, conn) -> None:
    class BadClose(FakeFetcher):
        def close_site(self, site):
            raise RuntimeError("close failed")

    pages = {"https://fake.lt/search": ([raw("1")], None)}
    result = go(settings, [FakeSource("one", pages)], BadClose())
    assert result.status == "ok"


# ---- parse failures leave a debug snapshot ----------------------------------------------------


class BrokenParseSource(FakeSource):
    def parse_list(self, html: str, page_url: str):
        raise ValueError("fake.lt page has no results list (markup changed)")


class SnapshotFetcher(FakeFetcher):
    def __init__(self) -> None:
        super().__init__()
        self.saved: list[tuple] = []

    def fetch(self, site: str, url: str) -> FetchedPage:
        super().fetch(site, url)
        return FetchedPage(url=url + "?final", status=200, html="<html>odd</html>")

    def save_parse_failure(self, site, url, html, error, region=None, final_url=None) -> str:
        self.saved.append((site, url, html, error, region, final_url))
        return f"debug/{site}/20261204T000000000Z-parse-error.html"


def test_parse_failure_saves_a_snapshot_and_names_it_in_the_error(settings, conn) -> None:
    fetcher = SnapshotFetcher()
    result = go(settings, [BrokenParseSource("fake")], fetcher=fetcher)
    res = result.sources[0]
    assert res.status == "failed"
    assert res.error.endswith("snapshot debug/fake/20261204T000000000Z-parse-error.html")
    assert "no results list" in res.error and len(res.error) <= runner.ERROR_MAX_CHARS
    site, url, html, error, region, final_url = fetcher.saved[0]
    assert (site, url, html) == ("fake", "https://fake.lt/search", "<html>odd</html>")
    assert "markup changed" in error and final_url == "https://fake.lt/search?final"
    assert region in REGION_KEYS or region is None


def test_parse_failure_keeps_snapshot_visible_when_the_message_is_huge(settings, conn) -> None:
    class Huge(BrokenParseSource):
        def parse_list(self, html: str, page_url: str):
            raise ValueError("x" * 1000)

    result = go(settings, [Huge("fake")], fetcher=SnapshotFetcher())
    error = result.sources[0].error
    assert len(error) <= runner.ERROR_MAX_CHARS and error.endswith("parse-error.html")


def test_parse_failure_without_snapshot_support_keeps_the_plain_error(settings, conn) -> None:
    result = go(settings, [BrokenParseSource("fake")])  # FakeFetcher has no save_parse_failure
    assert (
        result.sources[0].error == "ValueError: fake.lt page has no results list (markup changed)"
    )


def test_parse_failure_survives_a_failing_snapshot_writer(settings, conn) -> None:
    class Boom(SnapshotFetcher):
        def save_parse_failure(self, *args, **kwargs) -> str:
            raise OSError("disk full")

    result = go(settings, [BrokenParseSource("fake")], fetcher=Boom())
    assert result.sources[0].status == "failed" and "markup changed" in result.sources[0].error


# ---- explicit "no results" pages ---------------------------------------------------------------


class EmptyAwareSource(FakeSource):
    """Pages marked "explicit" raise NoResults; "silent" returns no cards; others as FakeSource."""

    def __init__(self, kinds: dict[str, str], pages: dict | None = None) -> None:
        super().__init__("fake", pages=pages)
        self.kinds = kinds
        self.start_urls = list(kinds)

    def parse_list(self, html: str, page_url: str):
        kind = self.kinds[page_url.split("?")[0]]
        if kind == "explicit":
            raise NoResults("nothing found")
        if kind == "silent":
            return [], None, 0
        return super().parse_list(html, page_url.split("?")[0])


def test_all_start_urls_explicitly_empty_is_ok_with_zero_found(settings, conn) -> None:
    source = EmptyAwareSource({"https://fake.lt/a": "explicit", "https://fake.lt/b": "explicit"})
    fetcher = SnapshotFetcher()
    result = go(settings, [source], fetcher=fetcher)
    res = result.sources[0]
    assert (res.status, res.found, res.complete) == ("ok", 0, True)
    assert fetcher.saved == []  # a genuine empty page is no parse failure


def test_explicit_empty_plus_silent_empty_is_still_a_soft_block(settings, conn) -> None:
    source = EmptyAwareSource({"https://fake.lt/a": "explicit", "https://fake.lt/b": "silent"})
    assert go(settings, [source]).sources[0].status == "blocked"


def test_one_explicitly_empty_type_with_listings_elsewhere_is_ok(settings, conn) -> None:
    source = EmptyAwareSource(
        {"https://fake.lt/a": "explicit", "https://fake.lt/b": "pages"},
        pages={"https://fake.lt/b": ([raw("1")], None)},
    )
    res = go(settings, [source]).sources[0]
    assert (res.status, res.found) == ("ok", 1)


def test_site_blocked_from_parse_list_stays_blocked(settings, conn) -> None:
    class Blocking(FakeSource):
        def parse_list(self, html: str, page_url: str):
            raise SiteBlocked("challenge page")

    fetcher = SnapshotFetcher()
    res = go(settings, [Blocking("fake")], fetcher=fetcher).sources[0]
    assert res.status == "blocked" and "challenge page" in res.error
    assert fetcher.saved == []


# ---- manual location (a position the owner placed by hand) -----------------------------------

MOVED = (55.93, 21.07)  # inside the seed area, ~2 km from INSIDE


class ExplodingGeocoder:
    def resolve(self, listing: RawListing):
        raise AssertionError("a hand-placed listing must not be geocoded")

    def close(self) -> None:
        pass


def fix_location(conn, source_id: str, source: str = "fake") -> None:
    repo.set_manual_location(
        conn, row(conn, source_id, source)["id"], *MOVED, "Vytauto g. 5, Palanga"
    )


def test_rescrape_never_overwrites_a_manual_position(settings, conn) -> None:
    src = FakeSource(pages={"https://fake.lt/search": ([raw("1")], None)})
    go(settings, [src])
    fix_location(conn, "1")

    src.pages["https://fake.lt/search"] = ([raw("1", coords=(55.99, 21.01))], None)
    result = go(settings, [src])

    listing = row(conn, "1")
    assert (listing["lat"], listing["lon"], listing["geo_precision"]) == (*MOVED, "exact")
    assert listing["in_polygon"] == 1 and listing["location_manual_at"] is not None
    assert result.sources[0].updated == 0  # the scraper's coordinates are not a change


def test_manual_listing_skips_geocoding_and_the_detail_page(settings, conn) -> None:
    src = DetailSource(pages={"https://fake.lt/search": ([raw("1", coords=None)], None)})
    go(settings, [src])
    fix_location(conn, "1")
    conn.execute("UPDATE listings SET detail_fetched_at = NULL")  # a detail fetch would be due
    conn.commit()

    fetcher = FakeFetcher()
    result = go(settings, [src], fetcher=fetcher, geocoder=ExplodingGeocoder())
    assert result.sources[0].status == "ok"
    assert ("fake", "https://fake.lt/1") not in fetcher.calls
    assert (row(conn, "1")["lat"], row(conn, "1")["lon"]) == MOVED


def test_listing_joining_a_manually_placed_group_inherits_its_position(settings, conn) -> None:
    a = FakeSource("site_a", {"https://fake.lt/search": ([raw("1")], None)})
    go(settings, [a])
    fix_location(conn, "1", "site_a")

    # ~40 m from the corrected spot: the rules link it (same flat), the run moves it onto the spot.
    b = FakeSource(
        "site_b",
        {"https://fake.lt/search": ([raw("9", coords=(MOVED[0] + 0.0003, MOVED[1]))], None)},
    )
    go(settings, [b])

    first, second = row(conn, "1", "site_a"), row(conn, "9", "site_b")
    assert group_of(conn, second["id"]) == first["id"]
    assert (second["lat"], second["lon"]) == MOVED
    assert second["location_manual_at"] is not None
    assert second["manual_address"] == "Vytauto g. 5, Palanga"
    assert second["scraped_lat"] == pytest.approx(MOVED[0] + 0.0003)


def test_ad_at_the_wrong_scraped_spot_joins_the_moved_group_and_inherits_the_fix(
    settings, conn
) -> None:
    a = FakeSource("site_a", {"https://fake.lt/search": ([raw("1")], None)})
    go(settings, [a])
    fix_location(conn, "1", "site_a")  # ~2 km from where site_a (and site_b) place the ad

    b = FakeSource("site_b", {"https://fake.lt/search": ([raw("9")], None)})  # same wrong spot
    result = go(settings, [b])

    first, second = row(conn, "1", "site_a"), row(conn, "9", "site_b")
    assert group_of(conn, second["id"]) == first["id"]
    assert (second["lat"], second["lon"]) == MOVED
    assert result.new_in_polygon == []  # same property as site_a's: not announced as new
