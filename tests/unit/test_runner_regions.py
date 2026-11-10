"""Runner with several regions: which jobs run, region assignment, scoped removal, dedupe."""

from app.core.notify import Notifier, region_tag
from app.db import repo
from app.scraping.base import ListingType
from tests.unit.test_runner import FakeSource, go, raw, row

KAUNAS = (54.90, 23.90)  # inside the Kaunas seed polygon
KLAIPEDA = (55.70, 21.15)  # inside the Klaipeda seed polygon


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
