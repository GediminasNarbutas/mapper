"""Runner with several regions: which jobs run, region assignment, scoped removal, dedupe."""

import dataclasses

import pytest

from app.core.notify import Notifier, region_tag
from app.db import repo
from app.scraping.base import ListingType
from app.scraping.browser import SiteBlocked
from app.scraping.captcha import registry
from app.scraping.runner import plan_jobs
from tests.unit.test_runner import FakeSource, go, raw, row
from tests.unit.test_runner_solve import RecordingNotifier, SolveFetcher

KAUNAS = (54.90, 23.90)  # inside the Kaunas seed polygon
KLAIPEDA = (55.70, 21.15)  # inside the Klaipeda seed polygon
NIDA = (55.304, 21.005)  # inside the Neringa seed polygon


class PerRegionSource(FakeSource):
    """One results page per region: https://fake.lt/search-<region>."""

    def search_urls(self, types: tuple[ListingType, ...], region: str | None) -> list[str]:
        self.searched.append(region)
        return [f"https://fake.lt/search-{region}"]


class AgnosticSource(FakeSource):
    """A national catalogue without a city filter, like ntpulsas."""

    region_agnostic = True
    regions = frozenset({"palanga", "klaipeda"})


def activate(conn, *keys: str) -> None:
    for key in keys:
        assert repo.set_region_active(conn, key, True)


def test_only_active_regions_are_scraped(settings, conn) -> None:
    src = PerRegionSource(pages={"https://fake.lt/search-palanga": ([raw("1")], None)})
    result = go(settings, [src])
    assert src.searched == ["palanga"]
    assert [(s.name, s.region) for s in result.sources] == [("fake", "palanga")]


def test_each_active_region_gets_its_own_search_run_row_and_listings(settings, conn) -> None:
    activate(conn, "kaunas")
    src = PerRegionSource(
        pages={
            "https://fake.lt/search-palanga": ([raw("p1")], None),
            "https://fake.lt/search-kaunas": ([raw("k1", coords=KAUNAS, address="Kaunas")], None),
        }
    )
    result = go(settings, [src])

    assert src.searched == ["palanga", "kaunas"]  # registry order, sequential
    assert [(s.region, s.found) for s in result.sources] == [("palanga", 1), ("kaunas", 1)]
    p, k = row(conn, "p1"), row(conn, "k1")
    assert (p["region"], p["in_polygon"]) == ("palanga", 1)
    # in_polygon is judged against the Kaunas polygon (seeded on first use), not Palanga's
    assert (k["region"], k["in_polygon"]) == ("kaunas", 1)
    rows = repo.list_runs(conn, 1)[0]["sources"]
    assert [(r["source"], r["region"]) for r in rows] == [("fake", "palanga"), ("fake", "kaunas")]
    assert {e.region for e in result.new_in_polygon} == {"palanga", "kaunas"}


def test_a_source_not_covering_a_region_is_skipped(settings, conn) -> None:
    activate(conn, "kaunas")
    src = PerRegionSource(pages={"https://fake.lt/search-palanga": ([raw("1")], None)})
    src.regions = frozenset({"palanga"})
    go(settings, [src])
    assert src.searched == ["palanga"]


def test_regions_argument_limits_the_run(settings, conn) -> None:
    activate(conn, "kaunas")
    src = PerRegionSource(
        pages={"https://fake.lt/search-kaunas": ([raw("k1", coords=KAUNAS)], None)}
    )
    go(settings, [src], regions=["kaunas"])
    assert src.searched == ["kaunas"]


def test_region_agnostic_source_runs_once_and_assigns_regions(settings, conn) -> None:
    activate(conn, "klaipeda")
    src = AgnosticSource(
        pages={
            "https://fake.lt/search": (
                [
                    raw("a", address="Šviesos g., Monciškės, Palanga"),
                    raw("b", address="Turistų g., Klaipėda", coords=KLAIPEDA),
                    raw("c", address="Svencelė, Klaipėdos r.", coords=(55.60, 21.20)),
                    raw("d", address="Somewhere", coords=(55.0, 22.5)),  # near no region
                ],
                None,
            )
        }
    )
    result = go(settings, [src])

    assert src.searched == [None]  # once, not once per region
    assert [(s.name, s.region) for s in result.sources] == [("fake", None)]
    regions = {sid: row(conn, sid)["region"] for sid in "abcd"}
    assert regions["a"] == "palanga" and regions["b"] == "klaipeda"
    assert regions["c"] == "klaipeda"  # "Klaipėdos r." names no city: coordinates decide (12 km)
    assert regions["d"] is None  # stored, never shown
    assert row(conn, "d")["in_polygon"] is None
    assert row(conn, "b")["in_polygon"] == 1
    assert {e.source_id for e in result.new_in_polygon} == {"a", "b"}


def test_agnostic_source_is_skipped_when_no_active_region_is_covered(settings, conn) -> None:
    repo.set_region_active(conn, "kaunas", True)
    repo.set_region_active(conn, "palanga", False)
    src = AgnosticSource(pages={"https://fake.lt/search": ([raw("a")], None)})
    result = go(settings, [src])
    assert src.searched == [] and result.sources == []


def test_agnostic_source_in_inactive_region_is_stored_but_silent(settings, conn) -> None:
    src = AgnosticSource(
        pages={"https://fake.lt/search": ([raw("b", address="Klaipėda", coords=KLAIPEDA)], None)}
    )
    result = go(settings, [src])  # only palanga active
    assert row(conn, "b")["region"] == "klaipeda" and row(conn, "b")["in_polygon"] == 1
    assert result.new_in_polygon == []  # klaipeda is not scraped daily: no alerts for it


def test_removal_is_scoped_to_the_scraped_region(settings, conn) -> None:
    activate(conn, "kaunas")
    src = PerRegionSource(
        pages={
            "https://fake.lt/search-palanga": ([raw("p1"), raw("p2")], None),
            "https://fake.lt/search-kaunas": ([raw("k1", coords=KAUNAS)], None),
        }
    )
    go(settings, [src])
    # Kaunas goes inactive: only Palanga is scraped (twice = MISS_LIMIT) and p2 disappears.
    repo.set_region_active(conn, "kaunas", False)
    src.pages["https://fake.lt/search-palanga"] = ([raw("p1")], None)
    go(settings, [src])
    go(settings, [src])
    assert row(conn, "p2")["removed_at"] is not None  # judged: it was searched
    assert row(conn, "k1")["removed_at"] is None  # untouched: its region was not scraped
    assert row(conn, "k1")["missed_runs"] == 0


def test_removal_within_a_region_run_ignores_other_regions_rows(settings, conn) -> None:
    activate(conn, "kaunas")
    src = PerRegionSource(
        pages={
            "https://fake.lt/search-palanga": ([raw("p1")], None),
            "https://fake.lt/search-kaunas": ([raw("k1", coords=KAUNAS)], None),
        }
    )
    go(settings, [src])
    for _ in range(2):
        go(settings, [src])  # both regions fully seen again: nothing is ever missed
    assert row(conn, "p1")["missed_runs"] == 0 and row(conn, "k1")["missed_runs"] == 0


def test_agnostic_removal_covers_all_regions_of_the_source(settings, conn) -> None:
    src = AgnosticSource(
        pages={
            "https://fake.lt/search": (
                [raw("a"), raw("b", address="Klaipėda", coords=KLAIPEDA)],
                None,
            )
        }
    )
    go(settings, [src])
    src.pages["https://fake.lt/search"] = ([raw("a")], None)
    go(settings, [src])
    go(settings, [src])
    assert row(conn, "b")["removed_at"] is not None  # the whole catalogue was crawled


def test_dedupe_never_groups_across_regions(conn) -> None:
    from tests.seed_data import _values

    def add(source: str, source_id: str, region: str) -> int:
        return repo.insert_listing(
            conn,
            _values(
                source_id,
                source=source,
                region=region,
                address="Savanorių pr. 5, Kaunas",
                lat=54.90,
                lon=23.90,
                price=100_000,
                area_m2=50.0,
            ),
        )

    a, b = add("domoplius", "a", "kaunas"), add("aruodas", "b", "vilnius")
    repo.recompute_groups(conn)
    assert repo.get_group_id(conn, a) is None and repo.get_group_id(conn, b) is None

    c = add("rinka", "c", "kaunas")  # same region as a: now they do group
    repo.recompute_groups(conn)
    assert repo.get_group_id(conn, a) == repo.get_group_id(conn, c) is not None
    assert repo.get_group_id(conn, b) is None


def test_notifications_are_tagged_with_the_region_name(settings, conn) -> None:
    sent: list[tuple[str, list]] = []

    class Recorder(Notifier):
        def send(self, content, embeds=None) -> bool:  # type: ignore[override]
            sent.append((content, embeds or []))
            return True

    activate(conn, "kaunas")
    src = PerRegionSource(
        pages={
            "https://fake.lt/search-palanga": ([raw("p1")], None),
            "https://fake.lt/search-kaunas": ([raw("k1", coords=KAUNAS, title="Butas")], None),
        }
    )
    go(settings, [src], notifier=Recorder("https://discord.example/h", "http://x"))
    titles = [e["title"] for _, embeds in sent for e in embeds]
    assert "[Kaunas] Butas" in titles and "[Palanga] Butas p1" in titles


def test_digest_lines_and_failures_carry_the_region_tag() -> None:
    from app.scraping.runner import ListingEvent

    events = [
        ListingEvent(i, "fake", str(i), "https://fake.lt/x", f"T{i}", "apartment", 1000 + i,
                     region="kaunas")
        for i in range(8)
    ]  # fmt: skip
    _, embeds = Notifier("", "http://x")._digest("new listings", events, {}, 1)
    lines = embeds[0]["description"].splitlines()
    assert lines[0].startswith("[Kaunas] ")
    assert region_tag("klaipeda") == "[Klaipėda] " and region_tag(None) == ""
    assert region_tag("../evil") == ""  # only registry keys are ever tagged


# ---- alerts of a single-region manual run -------------------------------------------------


class NationalSource(AgnosticSource):
    regions = frozenset({"palanga", "neringa", "klaipeda"})


def test_single_region_run_still_notifies_for_other_active_regions(settings, conn) -> None:
    sent: list[str] = []

    class Recorder(Notifier):
        def send(self, content, embeds=None) -> bool:  # type: ignore[override]
            sent.extend(e["title"] for e in embeds or [])
            return True

    activate(conn, "neringa")  # palanga + neringa are active, klaipeda is not
    src = NationalSource(
        pages={
            "https://fake.lt/search": (
                [
                    raw("n", address="Pušyno g., Nida", coords=NIDA, title="Butas Nida"),
                    raw("k", address="Klaipėda", coords=KLAIPEDA, title="Butas Klp"),
                ],
                None,
            )
        }
    )
    result = go(
        settings, [src], regions=["palanga"],
        notifier=Recorder("https://discord.example/h", "http://x"),
    )  # fmt: skip
    assert {e.source_id for e in result.new_in_polygon} == {"n"}  # klaipeda: inactive, silent
    assert "[Neringa] Butas Nida" in sent
    assert not any("Butas Klp" in t for t in sent)
    assert row(conn, "k")["in_polygon"] == 1  # still stored


# ---- page caps and removals ----------------------------------------------------------------


def two_page_source() -> PerRegionSource:
    return PerRegionSource(
        pages={
            "https://fake.lt/search-palanga": ([raw("1")], "https://fake.lt/page2"),
            "https://fake.lt/page2": ([raw("2")], None),
        }
    )


def test_page_cap_resolution_per_region(settings) -> None:
    capped = dataclasses.replace(
        settings, scrape_max_pages=5, scrape_max_pages_regions=(("vilnius", 60),)
    )
    assert capped.max_pages_for("vilnius") == 60
    assert capped.max_pages_for("palanga") == 5
    assert capped.max_pages_for(None) == 5


def test_region_page_cap_lets_a_big_city_finish_and_remove(settings, conn) -> None:
    src = two_page_source()
    wide = dataclasses.replace(
        settings, scrape_max_pages=1, scrape_max_pages_regions=(("palanga", 5),)
    )
    go(wide, [src])
    src.pages["https://fake.lt/search-palanga"] = ([raw("1")], None)  # "2" is gone
    go(wide, [src])
    go(wide, [src])
    assert row(conn, "2")["removed_at"] is not None  # the raised cap made removal judgeable


def test_capped_jobs_never_register_removals(settings, conn) -> None:
    src = two_page_source()
    go(settings, [src])  # an uncapped run learns both listings
    narrow = dataclasses.replace(settings, scrape_max_pages=1)
    first = go(narrow, [src])
    assert first.sources[0].complete is False
    for _ in range(3):
        go(narrow, [src])  # "2" is beyond the cap: not seen, but nothing proves it is gone
    assert row(conn, "2")["removed_at"] is None and row(conn, "2")["missed_runs"] == 0


def test_uncapped_crawl_is_marked_complete(settings, conn) -> None:
    result = go(settings, [two_page_source()])
    assert result.sources[0].complete is True


# ---- a source blocked while covering two regions -------------------------------------------


def blocked_two_regions() -> PerRegionSource:
    return PerRegionSource(
        pages={
            "https://fake.lt/search-palanga": ([raw("p1")], None),
            "https://fake.lt/search-kaunas": ([raw("k1", coords=KAUNAS, address="Kaunas")], None),
        }
    )


class ReblockFetcher(SolveFetcher):
    """Blocked until the "human" solves it; afterwards the pages whose URL ends with one of
    `reblock` are still blocked (a challenge that did not take for them)."""

    def __init__(self, blocked: set[str], reblock: tuple[str, ...] = (), action="done") -> None:
        super().__init__(blocked, action=action)
        self.reblock = reblock
        self.solved = False

    def begin_solve(self, site: str, url: str, display) -> None:
        super().begin_solve(site, url, display)
        self.solved = self.action == "done"

    def fetch(self, site: str, url: str):
        if self.solved and url.endswith(self.reblock):
            self.calls.append((site, url))
            raise SiteBlocked("still blocked", url="https://fake.lt/challenge")
        return super().fetch(site, url)


@pytest.fixture
def solving(settings):
    registry.clear()
    return dataclasses.replace(settings, captcha_solve_enabled=True)


def region_rows(conn):
    return [(r["region"], r["status"]) for r in repo.list_runs(conn, 1)[0]["sources"]]


def test_blocked_multi_region_source_notifies_once_and_skips_the_rest(settings, conn) -> None:
    activate(conn, "kaunas")
    fetcher = SolveFetcher({"fake"})
    notifier = RecordingNotifier()
    result = go(settings, [blocked_two_regions()], fetcher, notifier=notifier)  # solve disabled
    assert notifier.captcha == [("fake", "test block", False)]  # one alert, not one per region
    assert [(s.region, s.status) for s in result.sources] == [
        ("palanga", "blocked"), ("kaunas", "blocked"),
    ]  # fmt: skip
    assert result.sources[1].error.startswith("skipped")
    assert len(fetcher.calls) == 1  # the second region was never requested
    assert region_rows(conn) == [("palanga", "blocked"), ("kaunas", "blocked")]


def test_solved_multi_region_source_rescrapes_every_region(solving, conn) -> None:
    activate(conn, "kaunas")
    notifier = RecordingNotifier()
    result = go(solving, [blocked_two_regions()], SolveFetcher({"fake"}), notifier=notifier)

    assert len(notifier.captcha) == 1
    assert [(s.region, s.status, s.new) for s in result.sources] == [
        ("palanga", "ok", 1), ("kaunas", "ok", 1),
    ]  # fmt: skip
    assert region_rows(conn) == [("palanga", "ok"), ("kaunas", "ok")]
    assert row(conn, "p1")["region"] == "palanga" and row(conn, "k1")["region"] == "kaunas"
    assert {e.region for e in result.new_in_polygon} == {"palanga", "kaunas"}
    assert result.status == "ok"


def test_first_retry_blocked_again_keeps_all_blocked_and_removes_nothing(solving, conn) -> None:
    activate(conn, "kaunas")
    src = blocked_two_regions()
    go(solving, [src], SolveFetcher(set()), notifier=RecordingNotifier())  # both listings known
    src.pages["https://fake.lt/search-palanga"] = ([raw("p0")], None)
    src.pages["https://fake.lt/search-kaunas"] = ([raw("k0", coords=KAUNAS)], None)
    for _ in range(3):
        fetcher = ReblockFetcher({"fake"}, reblock=("search-palanga",))
        result = go(solving, [src], fetcher, notifier=RecordingNotifier())
        assert [s.status for s in result.sources] == ["blocked", "blocked"]
    for sid in ("p1", "k1"):
        assert row(conn, sid)["removed_at"] is None and row(conn, sid)["missed_runs"] == 0
    assert row(conn, "p0") is None and row(conn, "k0") is None


def test_second_region_blocked_again_after_solve_stays_blocked_alone(solving, conn) -> None:
    activate(conn, "kaunas")
    fetcher = ReblockFetcher({"fake"}, reblock=("search-kaunas",))
    result = go(solving, [blocked_two_regions()], fetcher, notifier=RecordingNotifier())
    assert [(s.region, s.status) for s in result.sources] == [
        ("palanga", "ok"), ("kaunas", "blocked"),
    ]  # fmt: skip
    assert result.status == "partial"
    assert region_rows(conn) == [("palanga", "ok"), ("kaunas", "blocked")]
    assert row(conn, "p1") is not None and row(conn, "k1") is None


def test_solve_timeout_leaves_every_region_blocked(solving, conn, monkeypatch) -> None:
    activate(conn, "kaunas")
    ticks = iter(range(0, 10**6, 10_000))
    monkeypatch.setattr(registry, "_clock", lambda: next(ticks))
    result = go(
        solving, [blocked_two_regions()], SolveFetcher({"fake"}, action=None),
        notifier=RecordingNotifier(),
    )  # fmt: skip
    assert [s.status for s in result.sources] == ["blocked", "blocked"]
    assert region_rows(conn) == [("palanga", "blocked"), ("kaunas", "blocked")]
    assert registry.pending() == []
    assert row(conn, "p1") is None


# ---- region of a listing seen by two overlapping searches ------------------------------------


def test_listing_seen_by_an_overlapping_region_search_keeps_its_region(settings, conn) -> None:
    src = PerRegionSource(
        pages={
            "https://fake.lt/search-klaipeda": (
                [raw("x", coords=KLAIPEDA, address="Klaipėda")],
                None,
            ),
            "https://fake.lt/search-palanga": (
                [raw("x", coords=KLAIPEDA, address="Klaipėdos pl.")],
                None,
            ),
        }
    )
    activate(conn, "klaipeda")
    go(settings, [src], regions=["klaipeda"])
    assert row(conn, "x")["region"] == "klaipeda"
    go(settings, [src], regions=["palanga"])  # the Palanga search also lists it (border overlap)
    kept = row(conn, "x")
    assert kept["region"] == "klaipeda" and kept["in_polygon"] == 1


# ---- plan_jobs and one-off (manual) scopes ---------------------------------------------------


def test_plan_jobs_pairs_sources_with_covered_regions_in_order() -> None:
    a = PerRegionSource("a")
    a.regions = frozenset({"palanga", "kaunas"})
    b = PerRegionSource("b")
    b.regions = frozenset({"kaunas"})
    national = AgnosticSource("n")
    jobs = plan_jobs([a, b, national], ["kaunas", "palanga"])
    assert [(s.name, r) for s, r in jobs] == [
        ("a", "kaunas"), ("a", "palanga"), ("b", "kaunas"), ("n", None),
    ]  # fmt: skip
    assert plan_jobs([b], ["palanga"]) == []  # nothing covers the region
    assert plan_jobs([], ["palanga"]) == []
    assert plan_jobs([national], ["kaunas"]) == []  # national source does not cover kaunas


def test_unchosen_sources_get_no_row_and_their_listings_are_untouched(settings, conn) -> None:
    keep = PerRegionSource("keep", pages={"https://fake.lt/search-palanga": ([raw("k1")], None)})
    other = PerRegionSource("other", pages={"https://fake.lt/search-palanga": ([raw("o1")], None)})
    go(settings, [keep, other])
    other.pages["https://fake.lt/search-palanga"] = ([raw("o2")], None)  # o1 vanished from the site
    for _ in range(3):  # only `keep` is chosen: `other` is not in the list, so it is not judged
        go(settings, [keep])
    rows = repo.list_runs(conn, 1)[0]["sources"]
    assert [r["source"] for r in rows] == ["keep"]  # no run_sources row for the unchosen source
    survivor = row(conn, "o1", "other")
    assert survivor["removed_at"] is None and survivor["missed_runs"] == 0


def test_one_off_scrape_of_an_inactive_region_judges_only_that_region(settings, conn) -> None:
    activate(conn, "kaunas")
    src = PerRegionSource(
        pages={
            "https://fake.lt/search-palanga": ([raw("p1")], None),
            "https://fake.lt/search-kaunas": ([raw("k1", coords=KAUNAS, address="Kaunas")], None),
        }
    )
    go(settings, [src])
    assert repo.set_region_active(conn, "kaunas", False)  # the user switches the daily scrape off
    # Kaunas disappears from the site; a one-off Kaunas scrape must count its miss, Palanga's
    # listing (not scraped now) must stay untouched.
    src.pages["https://fake.lt/search-kaunas"] = (
        [raw("k2", coords=KAUNAS, address="Kaunas")],
        None,
    )
    for _ in range(2):
        go(settings, [src], regions=["kaunas"])
    assert row(conn, "k1")["removed_at"] is not None
    assert row(conn, "p1")["removed_at"] is None and row(conn, "p1")["missed_runs"] == 0


def test_one_off_scrape_of_an_inactive_region_does_not_alert_for_it(settings, conn) -> None:
    activate(conn, "kaunas")
    repo.set_region_active(conn, "kaunas", False)
    src = PerRegionSource(
        pages={
            "https://fake.lt/search-kaunas": ([raw("k1", coords=KAUNAS, address="Kaunas")], None)
        }
    )
    result = go(settings, [src], regions=["kaunas"])
    assert row(conn, "k1") is not None  # stored and shown on the map
    assert result.new_in_polygon == []  # alerts follow the ACTIVE regions only
