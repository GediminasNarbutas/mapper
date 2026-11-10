"""Cross-site dedupe: address normalization, the pair rule, grouping, DB persistence."""

import random
import time

import pytest

from app.core.dedupe import (
    group_listings,
    haversine_m,
    is_duplicate,
    normalize_address,
    street_and_number,
)
from app.db import repo
from app.db.connection import connect, migrate

LAT, LON = 55.92, 21.06
# One degree of latitude is ~111.2 km, so this many degrees is about one metre north.
METRE = 1 / 111_195


def listing(id_: int = 1, source: str = "a", **over):
    base = {
        "id": id_, "source": source, "type": "apartment", "price": 100_000, "area_m2": 50.0,
        "plot_ares": None, "address": "Vaivorykštės g. 12, Palanga", "lat": LAT, "lon": LON,
        "geo_precision": "exact",
    }  # fmt: skip
    return {**base, **over}


def pair(**over_b):
    return listing(1, "a"), listing(2, "b", **over_b)


# ---- addresses ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Vaivorykštės gatvė 12, Palanga", "vaivorykstes g 12, palanga"),
        ("VAIVORYKŠTĖS G. 12,  Palanga", "vaivorykstes g 12, palanga"),
        ("Šventoji, Palangos miestas", "sventoji, palangos m"),
        ("  ", ""),
        (None, ""),
    ],
)
def test_normalize_address(raw, expected) -> None:
    assert normalize_address(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Vaivorykštės g. 12, Palanga", ("vaivorykstes g", "12")),
        ("Vaivorykštės gatvė 12A, Palanga", ("vaivorykstes g", "12a")),
        ("Vaivorykštės g. 12-5, Kunigiškės", ("vaivorykstes g", "12")),  # flat number dropped
        ("Vaivorykštės g., Palanga", ("vaivorykstes g", None)),  # street without number
        ("Vaivorykštės 12, Palanga", ("vaivorykstes", "12")),  # no street word, first part
        ("Palanga, Klaipėdos g. 3", ("klaipedos g", "3")),
        ("Palanga 5", ("palanga", "5")),  # first part: accepted, harmless (needs price+size too)
        ("Kunigiškės, Palanga", None),
        (None, None),
    ],
)
def test_street_and_number(raw, expected) -> None:
    assert street_and_number(raw) == expected


def test_later_part_without_street_word_is_not_a_street() -> None:
    assert street_and_number("Kunigiškės, Palanga 5") is None


def test_haversine() -> None:
    assert haversine_m(LAT, LON, LAT, LON) == 0
    assert haversine_m(LAT, LON, LAT + 100 * METRE, LON) == pytest.approx(100, abs=0.5)


# ---- rule matrix --------------------------------------------------------------------------


def test_same_property_is_duplicate() -> None:
    assert is_duplicate(*pair())


def test_same_source_never_merges() -> None:
    assert not is_duplicate(listing(1, "a"), listing(2, "a"))


def test_type_mismatch() -> None:
    assert not is_duplicate(*pair(type="house"))


@pytest.mark.parametrize(("price", "expected"), [(110_000, True), (110_001, False), (90_910, True)])
def test_price_edges(price, expected) -> None:
    # +-10 % of the smaller price: 100000 vs 110000 passes, 110001 does not.
    assert is_duplicate(*pair(price=price)) is expected


def test_missing_price_never_merges() -> None:
    assert not is_duplicate(*pair(price=None))


@pytest.mark.parametrize(("area", "expected"), [(52.5, True), (52.6, False), (47.7, True)])
def test_area_edges(area, expected) -> None:
    assert is_duplicate(*pair(area_m2=area)) is expected


def test_land_compares_plot_not_area() -> None:
    a = listing(1, "a", type="land", area_m2=None, plot_ares=10.0)
    assert is_duplicate(a, listing(2, "b", type="land", area_m2=None, plot_ares=10.4))
    assert not is_duplicate(a, listing(2, "b", type="land", area_m2=None, plot_ares=11.0))


@pytest.mark.parametrize(("meters", "expected"), [(49, True), (51, False)])
def test_distance_edges(meters, expected) -> None:
    # Different house numbers would veto; leave addresses without numbers.
    a = listing(1, "a", address=None)
    b = listing(2, "b", address=None, lat=LAT + meters * METRE)
    assert is_duplicate(a, b) is expected


def test_approx_position_never_merges_by_distance() -> None:
    a = listing(1, "a", address=None, geo_precision="approx")
    b = listing(2, "b", address=None, geo_precision="approx")  # the very same point
    assert not is_duplicate(a, b)
    assert not is_duplicate(a, listing(2, "b", address=None))  # approx vs exact: still no


STREET = {"address": "Vaivorykštės g., Palanga", "geo_precision": "geocoded"}


def test_street_only_geocode_is_not_used_for_distance() -> None:
    # Same street centroid but no house number: a different street 10 m away would not merge,
    # and the same street needs the tight street-only match (see below).
    a = listing(1, "a", **STREET)
    b = listing(2, "b", **{**STREET, "address": "Kitoji g., Palanga"}, lat=LAT + 10 * METRE)
    assert not is_duplicate(a, b)


def test_street_only_needs_tight_price_and_size() -> None:
    a = listing(1, "a", **STREET)
    assert is_duplicate(a, listing(2, "b", price=103_000, area_m2=51.5, **STREET))
    assert not is_duplicate(a, listing(2, "b", price=103_100, **STREET))  # price > 3 %
    assert not is_duplicate(a, listing(2, "b", area_m2=51.6, **STREET))  # size > 3 %


def test_street_only_same_name_in_two_towns_does_not_merge() -> None:
    a = listing(1, "a", **STREET)
    far = listing(2, "b", **STREET, lat=LAT + 5000 * METRE)
    assert not is_duplicate(a, far)
    # An approximate position cannot be compared, so the street name decides.
    assert is_duplicate(
        a, listing(2, "b", **{**STREET, "geo_precision": "approx"}, lat=LAT + 5000 * METRE)
    )


def test_geocoded_with_house_number_is_used() -> None:
    a = listing(1, "a", geo_precision="geocoded")
    b = listing(
        2, "b", address="Vaivorykstes gatve 12", geo_precision="geocoded", lat=LAT + 10 * METRE
    )
    assert is_duplicate(a, b)


def test_same_address_merges_without_coordinates() -> None:
    a = listing(1, "a", lat=None, lon=None, geo_precision=None)
    b = listing(2, "b", address="vaivorykstes gatve 12", lat=None, lon=None, geo_precision=None)
    assert is_duplicate(a, b)


def test_different_house_numbers_veto_close_positions() -> None:
    assert not is_duplicate(*pair(address="Vaivorykštės g. 14, Palanga", lat=LAT + 10 * METRE))


def test_same_address_but_far_positions_still_merge() -> None:
    # Same street + number outranks a sloppy coordinate; price and size already agree.
    assert is_duplicate(*pair(lat=LAT + 500 * METRE))


def test_missing_size_requires_same_address_and_tight_price() -> None:
    a = listing(1, "a", area_m2=None)
    assert is_duplicate(a, listing(2, "b", price=105_000))
    assert not is_duplicate(a, listing(2, "b", price=105_001))  # needs +-5 % here
    assert not is_duplicate(a, listing(2, "b", address="Kitoji g. 1, Palanga"))
    assert not is_duplicate(a, listing(2, "b", address=None))  # nearby alone is not enough


# ---- grouping -----------------------------------------------------------------------------


def test_transitive_grouping() -> None:
    # a~b (prices 100k/108k), b~c (108k/116k), a!~c (16 % apart); all at one spot.
    rows = [
        listing(1, "a", price=100_000),
        listing(2, "b", price=108_000),
        listing(3, "c", price=116_000),
    ]
    assert not is_duplicate(rows[0], rows[2])
    assert group_listings(rows) == {1: 1, 2: 1, 3: 1}


def test_group_id_is_smallest_and_stable_when_member_joins() -> None:
    rows = [listing(5, "a"), listing(9, "b")]
    assert group_listings(rows) == {5: 5, 9: 5}
    rows.append(listing(12, "c"))
    assert group_listings(rows) == {5: 5, 9: 5, 12: 5}


def test_singletons_absent() -> None:
    assert group_listings([listing(1, "a"), listing(2, "b", price=500_000)]) == {}


def test_chain_never_puts_two_listings_of_one_source_together() -> None:
    # a1~b and b~a2 (a1, a2 both from source a), but a1 and a2 must not share a group.
    rows = [
        listing(1, "a", price=100_000),
        listing(2, "b", price=105_000),
        listing(3, "a", price=110_000),
    ]
    groups = group_listings(rows)
    assert groups[1] == groups[2] == 1
    assert 3 not in groups


def test_prices_near_the_ten_percent_edge_are_compared() -> None:
    # Prices just under/over a bucket edge but within 10 % must still be compared.
    rows = [listing(1, "a", price=99_999), listing(2, "b", price=109_998)]
    assert group_listings(rows) == {1: 1, 2: 1}


def test_performance_5000_listings() -> None:
    rng = random.Random(1)  # noqa: S311 - synthetic data
    rows = [
        listing(
            i, f"s{i % 7}", price=rng.randint(40_000, 600_000), area_m2=rng.uniform(20, 200),
            lat=LAT + rng.uniform(0, 0.1), lon=LON + rng.uniform(0, 0.1),
            address=f"Gatve {rng.randint(1, 400)} g. {rng.randint(1, 60)}",
        )
        for i in range(1, 5001)
    ]  # fmt: skip
    start = time.perf_counter()
    group_listings(rows)
    assert time.perf_counter() - start < 2.0


# ---- database -----------------------------------------------------------------------------


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    migrate(c)
    yield c
    c.close()


def add(conn, source_id: str, source: str, **over) -> int:
    values = {
        "source": source, "source_id": source_id, "url": f"https://{source}.lt/{source_id}",
        "title": "t", "type": "apartment", "price": 100_000, "area_m2": 50.0, "plot_ares": None,
        "rooms": 2, "address": "Vaivorykštės g. 12, Palanga", "lat": LAT, "lon": LON,
        "geo_precision": "exact", "thumbnail_path": None, "in_polygon": 1,
    }  # fmt: skip
    return repo.insert_listing(conn, {**values, **over})


def group_ids(conn) -> dict[int, int | None]:
    return {r["id"]: r["group_id"] for r in conn.execute("SELECT id, group_id FROM listings")}


def test_recompute_groups_writes_and_is_idempotent(conn) -> None:
    a, b = add(conn, "1", "a"), add(conn, "2", "b")
    solo = add(conn, "3", "c", price=900_000)
    assert repo.recompute_groups(conn) == 2
    assert group_ids(conn) == {a: a, b: a, solo: None}
    assert repo.recompute_groups(conn) == 0


def test_removed_listings_are_excluded_and_leave_their_group(conn) -> None:
    a, b, c = add(conn, "1", "a"), add(conn, "2", "b"), add(conn, "3", "c")
    repo.recompute_groups(conn)
    assert group_ids(conn) == {a: a, b: a, c: a}
    with conn:
        conn.execute("UPDATE listings SET removed_at = '2021-01-01T00:00:00Z' WHERE id = ?", (a,))
    repo.recompute_groups(conn)
    # The oldest member is gone: the group id moves to the next oldest, a is ungrouped.
    assert group_ids(conn) == {a: None, b: b, c: b}
