"""Link check inside a run (fake source and fetcher): what is opened, what is concluded."""

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from app.db import repo
from app.scraping import runner
from app.scraping.browser import FetchedPage, FetchError, SiteBlocked
from tests.unit.test_runner import FakeFetcher, FakeSource, go, raw, row

SEARCH = "https://fake.lt/search"


@pytest.fixture(autouse=True)
def clean_flag():
    runner._stop.clear()
    yield
    runner._stop.clear()


class CheckFetcher(FakeFetcher):
    """Search pages and listing pages are told apart by URL. `answers[url]` is a FetchedPage or an
    exception for a listing URL; everything else is a normal live page (the id is in the URL)."""

    def __init__(self) -> None:
        super().__init__()
        self.answers: dict[str, object] = {}
        self.on_check = None  # called with the url before each listing-page load

    def checked(self) -> list[str]:
        return [url for _site, url in self.calls if url != SEARCH]

    def fetch(self, site: str, url: str) -> FetchedPage:
        if url == SEARCH:
            return super().fetch(site, url)
        self.calls.append((site, url))
        if self.on_check:
            self.on_check(url)
        answer = self.answers.get(url)
        if isinstance(answer, Exception):
            raise answer
        return answer or FetchedPage(url=url, status=200, html="<h1>Butas</h1>")


def source_of(ids: list[str]) -> FakeSource:
    return FakeSource(pages={SEARCH: ([raw(i) for i in ids], None)})


def with_checks(settings, rotation: int = 0, missing: int = 40):
    return dataclasses.replace(
        settings, scrape_link_checks=rotation, scrape_link_checks_missing=missing
    )


def url(source_id: str) -> str:
    return f"https://fake.lt/{source_id}"


def first_run(settings, ids: list[str]) -> None:
    go(settings, [source_of(ids)])  # checks are off in the plain fixture


def test_a_missing_listing_with_a_404_page_is_ignored_and_removed(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    fetcher = CheckFetcher()
    fetcher.answers[url("b")] = FetchError("HTTP 404 for /b", status=404)

    result = go(with_checks(settings), [source_of(["a"])], fetcher)

    b = row(conn, "b")
    assert b["removed_at"] and b["price_alerts_ignored_at"]
    assert b["gone_reason"] == "HTTP 404" and b["link_checked_at"]
    assert b["missed_runs"] == 1  # still the ordinary miss; the check just did not wait for the 2nd
    assert row(conn, "a")["removed_at"] is None
    assert fetcher.checked() == [url("b")]  # "a" was seen in the search, rotation is off
    assert result.sources[0].links_gone == 1
    assert repo.list_runs(conn, 1)[0]["sources"][0]["links_gone"] == 1
    assert result.status == "ok"


def test_a_missing_listing_that_is_alive_stays_and_is_stamped(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    fetcher = CheckFetcher()
    go(with_checks(settings), [source_of(["a"])], fetcher)

    b = row(conn, "b")
    assert b["removed_at"] is None and b["gone_reason"] is None
    assert b["price_alerts_ignored_at"] is None
    assert b["link_checked_at"]


def test_redirect_to_the_list_page_is_gone(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    fetcher = CheckFetcher()
    fetcher.answers[url("b")] = FetchedPage(
        url="https://fake.lt/search-results", status=200, html=""
    )
    go(with_checks(settings), [source_of(["a"])], fetcher)
    assert row(conn, "b")["gone_reason"] == "redirected away from the listing"


def test_an_ended_marker_in_the_title_is_gone(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    fetcher = CheckFetcher()
    fetcher.answers[url("b")] = FetchedPage(
        url=url("b"), status=200, html="<title>Skelbimas nebegalioja</title>"
    )
    go(with_checks(settings), [source_of(["a"])], fetcher)
    assert row(conn, "b")["gone_reason"] == "marker: skelbimas nebegalioja"


def test_other_fetch_errors_give_no_verdict(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    fetcher = CheckFetcher()
    fetcher.answers[url("b")] = FetchError("HTTP 500 for /b", status=500)
    result = go(with_checks(settings), [source_of(["a"])], fetcher)
    b = row(conn, "b")
    assert b["removed_at"] is None and b["link_checked_at"] is None  # tried again next run
    assert result.sources[0].links_gone == 0 and result.status == "ok"


def test_missing_listings_are_capped(settings, conn) -> None:
    first_run(settings, ["a", "b", "c", "d"])
    fetcher = CheckFetcher()
    go(with_checks(settings, missing=2), [source_of(["a"])], fetcher)
    assert len(fetcher.checked()) == 2


def capped_search() -> FakeSource:
    """A crawl that stops at the page cap: "a" is seen, the rest is unreached (not "missing")."""
    return FakeSource(pages={SEARCH: ([raw("a")], "https://fake.lt/p2")})


def capped(settings, rotation: int, **kw):
    return dataclasses.replace(with_checks(settings, rotation, **kw), scrape_max_pages=1)


def test_rotation_opens_unreached_listings_longest_unchecked_first(settings, conn) -> None:
    first_run(settings, ["a", "b", "c", "d"])
    repo.mark_link_alive(conn, row(conn, "b")["id"])  # b was just checked: not due
    fetcher = CheckFetcher()
    go(capped(settings, 2), [capped_search()], fetcher)
    assert fetcher.checked() == [url("a"), url("c")]  # never checked, lowest ids first


def age_check(conn, source_id: str, days: int) -> None:
    """Pretend the listing's last check was `days` ago (runs in a test all share one second)."""
    when = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with conn:
        conn.execute(
            "UPDATE listings SET link_checked_at = ? WHERE source_id = ?", (when, source_id)
        )


def gone_fetcher(*source_ids: str) -> CheckFetcher:
    fetcher = CheckFetcher()
    for source_id in source_ids:
        fetcher.answers[url(source_id)] = FetchError(f"HTTP 404 for /{source_id}", status=404)
    return fetcher


def test_a_seen_listing_judged_gone_gets_a_strike_and_no_action(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    fetcher = gone_fetcher("a")
    result = go(with_checks(settings, rotation=5), [source_of(["a", "b"])], fetcher)
    a = row(conn, "a")
    assert url("a") in fetcher.checked()
    assert a["link_gone_strikes"] == 1
    assert a["removed_at"] is None and a["gone_reason"] is None
    assert a["price_alerts_ignored_at"] is None
    assert result.sources[0].links_gone == 0
    assert row(conn, "b")["link_gone_strikes"] == 0


def test_the_second_strike_on_a_later_run_removes_it(settings, conn) -> None:
    first_run(settings, ["a"])
    cfg = with_checks(settings, rotation=5)
    go(cfg, [source_of(["a"])], gone_fetcher("a"))
    age_check(conn, "a", 2)  # the next run is a day or more later
    result = go(cfg, [source_of(["a"])], gone_fetcher("a"))
    a = row(conn, "a")
    assert a["removed_at"] and a["price_alerts_ignored_at"] and a["gone_reason"] == "HTTP 404"
    assert result.sources[0].links_gone == 1


def test_a_struck_listing_is_not_opened_again_within_a_day(settings, conn) -> None:
    first_run(settings, ["a"])
    cfg = with_checks(settings, rotation=5)
    go(cfg, [source_of(["a"])], gone_fetcher("a"))
    again = gone_fetcher("a")
    go(cfg, [source_of(["a"])], again)  # same day: neither eligible nor a second strike
    assert again.checked() == []
    assert row(conn, "a")["link_gone_strikes"] == 1 and row(conn, "a")["removed_at"] is None


def test_the_second_check_never_happens_in_the_same_run(settings, conn) -> None:
    first_run(settings, ["a"])
    fetcher = gone_fetcher("a")
    go(with_checks(settings, rotation=5, missing=5), [source_of(["a"])], fetcher)
    assert fetcher.checked() == [url("a")]  # once, however many candidate lists name it


def test_struck_listings_come_first_in_the_rotation(settings, conn) -> None:
    first_run(settings, ["a", "b", "c"])
    cfg = with_checks(settings, rotation=1)
    go(cfg, [source_of(["a", "b", "c"])], gone_fetcher("c"))  # lowest ids a was checked first...
    # the first run checked "a" (alive). Make c struck and due, a and b old:
    with conn:
        conn.execute("UPDATE listings SET link_gone_strikes = 1 WHERE source_id = 'c'")
    for sid in ("a", "b", "c"):
        age_check(conn, sid, 2 if sid == "c" else 30)
    fetcher = CheckFetcher()
    go(cfg, [source_of(["a", "b", "c"])], fetcher)
    assert fetcher.checked() == [url("c")]


def test_an_alive_verdict_resets_the_strikes(settings, conn) -> None:
    first_run(settings, ["a"])
    cfg = with_checks(settings, rotation=5)
    go(cfg, [source_of(["a"])], gone_fetcher("a"))
    age_check(conn, "a", 2)
    go(cfg, [source_of(["a"])], CheckFetcher())  # the page answers again
    assert row(conn, "a")["link_gone_strikes"] == 0
    age_check(conn, "a", 8)  # due for the weekly rotation again
    go(cfg, [source_of(["a"])], gone_fetcher("a"))  # a new first strike, not a second
    assert row(conn, "a")["removed_at"] is None and row(conn, "a")["link_gone_strikes"] == 1


def test_a_plain_search_refresh_keeps_the_strikes(settings, conn) -> None:
    first_run(settings, ["a"])
    go(with_checks(settings, rotation=5), [source_of(["a"])], gone_fetcher("a"))
    go(settings, [source_of(["a"])])  # checks off: only the search updates the row
    assert row(conn, "a")["link_gone_strikes"] == 1


def test_a_redirect_on_a_seen_listing_gives_no_verdict(settings, conn) -> None:
    first_run(settings, ["a"])
    fetcher = CheckFetcher()
    elsewhere = "https://fake.lt/search-results"
    fetcher.answers[url("a")] = FetchedPage(url=elsewhere, status=200, html="")
    go(with_checks(settings, rotation=5), [source_of(["a"])], fetcher)
    a = row(conn, "a")
    assert a["link_gone_strikes"] == 0 and a["removed_at"] is None


def test_no_verdict_keeps_strikes_and_does_not_restore(settings, conn) -> None:
    cfg = strike_removed(settings, conn)
    age_check(conn, "a", 8)
    fetcher = CheckFetcher()  # an odd answer: sent off the site entirely
    fetcher.answers[url("a")] = FetchedPage(url="https://elsewhere.example/x", status=200, html="")
    go(cfg, [source_of(["a"])], fetcher)
    a = row(conn, "a")
    assert a["removed_at"] and a["link_gone_strikes"] == 2  # not "alive": nothing restored
    assert a["link_checked_at"] > "2026-12"  # but the check is stamped (not retried at once)


def test_no_verdict_does_not_reset_a_strike(settings, conn) -> None:
    first_run(settings, ["a"])
    cfg = with_checks(settings, rotation=5)
    go(cfg, [source_of(["a"])], gone_fetcher("a"))
    age_check(conn, "a", 2)
    fetcher = CheckFetcher()
    fetcher.answers[url("a")] = FetchedPage(url="https://elsewhere.example/x", status=200, html="")
    go(cfg, [source_of(["a"])], fetcher)
    assert row(conn, "a")["link_gone_strikes"] == 1


def test_a_marker_on_a_seen_listing_is_a_strike(settings, conn) -> None:
    first_run(settings, ["a"])
    fetcher = CheckFetcher()
    fetcher.answers[url("a")] = FetchedPage(url=url("a"), status=200, html="<h1>Parduota</h1>")
    go(with_checks(settings, rotation=5), [source_of(["a"])], fetcher)
    assert row(conn, "a")["link_gone_strikes"] == 1 and row(conn, "a")["removed_at"] is None


def test_an_unseen_listing_keeps_the_single_check(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    go(with_checks(settings), [source_of(["a"])], gone_fetcher("b"))
    assert row(conn, "b")["removed_at"] and row(conn, "b")["gone_reason"] == "HTTP 404"


def strike_removed(settings, conn, price: int = 100_000) -> object:
    """Listing "a" removed on two strikes while the search keeps listing it."""
    first_run(settings, ["a"])
    cfg = with_checks(settings, rotation=5)
    go(cfg, [source_of(["a"])], gone_fetcher("a"))
    age_check(conn, "a", 2)
    go(cfg, [source_of(["a"])], gone_fetcher("a"))
    assert row(conn, "a")["removed_at"]
    return cfg


def test_a_strike_removed_listing_stays_removed_while_searches_list_it(settings, conn) -> None:
    strike_removed(settings, conn)
    cheaper = FakeSource(pages={SEARCH: ([raw("a", price=80_000)], None)})
    result = go(settings, [cheaper])  # the search shows it again, cheaper
    a = row(conn, "a")
    assert a["removed_at"] and a["gone_reason"] == "HTTP 404" and a["link_gone_strikes"] == 2
    assert a["price_alerts_ignored_at"] is not None
    assert a["price"] == 80_000  # fields and price history still update
    history = conn.execute("SELECT price FROM price_history WHERE listing_id = ?", (a["id"],))
    assert [r["price"] for r in history] == [100_000, 80_000]
    assert result.price_drops == [] and result.new_in_polygon == []  # and nobody is told


def test_an_alive_check_restores_a_strike_removed_listing(settings, conn) -> None:
    cfg = strike_removed(settings, conn)
    age_check(conn, "a", 8)  # due for the weekly rotation again
    fetcher = CheckFetcher()  # the page answers
    result = go(cfg, [source_of(["a"])], fetcher)
    a = row(conn, "a")
    assert fetcher.checked() == [url("a")]
    assert a["removed_at"] is None and a["gone_reason"] is None and a["link_gone_strikes"] == 0
    assert a["price_alerts_ignored_at"] is None  # the check's own ignore is withdrawn
    assert result.sources[0].links_gone == 0


def test_a_strike_removed_listing_that_is_still_gone_is_not_counted_again(settings, conn) -> None:
    cfg = strike_removed(settings, conn)
    age_check(conn, "a", 8)
    result = go(cfg, [source_of(["a"])], gone_fetcher("a"))
    assert row(conn, "a")["removed_at"] and result.sources[0].links_gone == 0


def test_a_strike_removed_listing_is_rechecked_only_weekly(settings, conn) -> None:
    cfg = strike_removed(settings, conn)
    fetcher = CheckFetcher()
    go(cfg, [source_of(["a"])], fetcher)  # a day later at most: not due
    age_check(conn, "a", 2)
    go(cfg, [source_of(["a"])], fetcher)
    assert fetcher.checked() == []


def test_a_single_check_removal_is_undone_by_a_search(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    go(with_checks(settings), [source_of(["a"])], gone_fetcher("b"))
    assert row(conn, "b")["removed_at"]
    go(settings, [source_of(["a", "b"])])  # b is listed again
    b = row(conn, "b")
    assert b["removed_at"] is None and b["gone_reason"] is None
    assert b["price_alerts_ignored_at"] is None  # the check's own ignore is withdrawn


def test_bot_protected_sources_use_the_smaller_rotation(settings, conn) -> None:
    ids = ["a", "b", "c", "d", "e", "f", "g", "h"]
    protected = FakeSource(name="skelbiu", pages={SEARCH: ([raw("z")], "https://fake.lt/p2")})
    go(settings, [FakeSource(name="skelbiu", pages={SEARCH: ([raw(i) for i in ids], None)})])
    fetcher = CheckFetcher()
    cfg = dataclasses.replace(capped(settings, 20), scrape_link_checks_protected=3)
    go(cfg, [protected], fetcher)
    assert len(fetcher.checked()) == 3


def test_a_source_without_rotation_checks_only_missing_listings(settings, conn) -> None:
    first = FakeSource(name="aruodas", pages={SEARCH: ([raw(i) for i in "abc"], None)})
    go(settings, [first])
    fetcher = CheckFetcher()
    later = FakeSource(name="aruodas", pages={SEARCH: ([raw("a"), raw("b")], None)})
    go(with_checks(settings, rotation=20), [later], fetcher)
    assert fetcher.checked() == [url("c")]  # missing from the search; a and b are not rotated


def test_a_source_without_rotation_still_rechecks_its_two_strike_removals(settings, conn) -> None:
    source = FakeSource(name="aruodas", pages={SEARCH: ([raw("a"), raw("b")], None)})
    go(settings, [source])
    conn.execute(
        "UPDATE listings SET link_gone_strikes = 2, gone_reason = 'HTTP 404',"
        " removed_at = '2026-01-01T00:00:00Z', link_checked_at = NULL WHERE source_id = 'b'"
    )
    conn.commit()
    fetcher = CheckFetcher()
    go(with_checks(settings, rotation=20), [source], fetcher)
    assert fetcher.checked() == [url("b")]  # without this a wrong removal would never heal
    restored = conn.execute("SELECT removed_at FROM listings WHERE source_id = 'b'").fetchone()
    assert restored["removed_at"] is None


def test_missing_are_checked_and_not_opened_again_by_the_rotation(settings, conn) -> None:
    first_run(settings, ["a", "b", "c"])
    fetcher = CheckFetcher()
    go(with_checks(settings, rotation=5, missing=1), [source_of(["a", "b"])], fetcher)
    assert fetcher.checked() == [url("c"), url("a"), url("b")]  # c as missing, then the rotation


def test_zero_limits_switch_the_check_off(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    fetcher = CheckFetcher()
    go(with_checks(settings, 0, 0), [source_of(["a"])], fetcher)
    assert fetcher.checked() == []


def test_a_blocked_source_is_not_checked(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    fetcher = CheckFetcher()
    fetcher.errors[SEARCH] = SiteBlocked("HTTP 403")
    result = go(with_checks(settings, rotation=5), [source_of(["a"])], fetcher)
    assert result.sources[0].status == "blocked"
    assert fetcher.checked() == []
    assert row(conn, "b")["removed_at"] is None


def test_a_block_during_the_check_stops_that_site_without_further_verdicts(settings, conn) -> None:
    first_run(settings, ["a", "b", "c"])
    fetcher = CheckFetcher()
    fetcher.answers[url("b")] = SiteBlocked("HTTP 403")
    fetcher.answers[url("c")] = FetchError("HTTP 404 for /c", status=404)
    result = go(with_checks(settings), [source_of(["a"])], fetcher)
    assert fetcher.checked() == [url("b")]  # c was never opened
    assert row(conn, "b")["removed_at"] is None and row(conn, "c")["removed_at"] is None
    assert result.sources[0].status == "ok" and result.sources[0].links_gone == 0


def test_only_regions_scraped_in_this_run_are_rotated(settings, conn) -> None:
    first_run(settings, ["a"])
    with conn:
        conn.execute("UPDATE listings SET region = 'kaunas'")
    fetcher = CheckFetcher()
    go(with_checks(settings, rotation=5), [source_of(["x"])], fetcher, regions=["palanga"])
    assert url("a") not in fetcher.checked()  # a Kaunas listing, Kaunas was not scraped


def test_an_incomplete_crawl_does_not_queue_missing_listings(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    fetcher = CheckFetcher()
    capped = dataclasses.replace(with_checks(settings), scrape_max_pages=1)
    src = FakeSource(pages={SEARCH: ([raw("a")], "https://fake.lt/p2")})
    go(capped, [src], fetcher)  # hits the page cap: "b" not seen proves nothing
    assert fetcher.checked() == []


def test_a_new_listing_judged_gone_in_its_own_run_is_only_struck(settings, conn) -> None:
    fetcher = gone_fetcher("a")
    result = go(with_checks(settings, rotation=5), [source_of(["a", "b"])], fetcher)
    assert row(conn, "a")["link_gone_strikes"] == 1 and row(conn, "a")["removed_at"] is None
    assert [e.source_id for e in result.new_in_polygon] == ["a", "b"]


def test_a_manual_location_listing_is_checked_like_any_other(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    with conn:
        conn.execute("UPDATE listings SET location_manual_at = '2026-01-01T00:00:00Z'")
    fetcher = CheckFetcher()
    fetcher.answers[url("b")] = FetchError("HTTP 404 for /b", status=404)
    go(with_checks(settings), [source_of(["a"])], fetcher)
    assert row(conn, "b")["gone_reason"] == "HTTP 404"


def test_a_gone_listing_leaves_its_group(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    with conn:
        conn.execute("UPDATE listings SET group_id = 5")
    fetcher = CheckFetcher()
    fetcher.answers[url("b")] = FetchError("HTTP 404 for /b", status=404)
    go(with_checks(settings), [source_of(["a"])], fetcher)
    assert row(conn, "b")["group_id"] is None  # regrouped at the end of the run


def test_an_off_domain_stored_url_is_skipped(settings, conn) -> None:
    first_run(settings, ["a", "b"])
    with conn:
        conn.execute("UPDATE listings SET url = 'https://evil.example/b' WHERE source_id = 'b'")
    fetcher = CheckFetcher()
    go(with_checks(settings), [source_of(["a"])], fetcher)
    assert fetcher.checked() == []


def test_progress_reports_the_checking_links_phase(settings, conn) -> None:
    first_run(settings, ["a", "b", "c"])
    fetcher = CheckFetcher()
    seen: list[dict] = []
    fetcher.on_check = lambda _url: seen.append(runner.progress.snapshot()["current"])
    go(with_checks(settings), [source_of(["a"])], fetcher)

    assert [c["phase"] for c in seen] == ["checking_links"] * 2
    assert [(c["links_checked"], c["links_total"]) for c in seen] == [(0, 2), (1, 2)]
    assert seen[0]["source"] == "fake"


def test_the_scraping_phase_is_named_in_progress(settings, conn) -> None:
    seen: list[dict] = []
    fetcher = CheckFetcher()
    original = fetcher.fetch

    def spy(site: str, page_url: str) -> FetchedPage:
        seen.append(runner.progress.snapshot()["current"])
        return original(site, page_url)

    fetcher.fetch = spy  # type: ignore[method-assign]
    go(settings, [source_of(["a"])], fetcher)
    assert seen[0]["phase"] == "scraping"


def test_stop_during_the_check_ends_it_and_the_run_is_stopped(settings, conn) -> None:
    first_run(settings, ["a", "b", "c"])
    fetcher = CheckFetcher()
    fetcher.on_check = lambda _url: runner.request_stop()
    result = go(with_checks(settings), [source_of(["a"])], fetcher)
    assert len(fetcher.checked()) == 1  # the page being loaded finishes, then no more
    assert result.status == "stopped"
