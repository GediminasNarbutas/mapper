"""Cross-site dedupe: address normalization, the pair rule, grouping, DB persistence."""

import random
import time

import pytest

from app.core.dedupe import (
    group_listings,
    haversine_m,
    is_duplicate,
    link_strength,
    locality,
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


def test_same_address_within_500m_merges_despite_sloppy_coordinate() -> None:
    assert is_duplicate(*pair(lat=LAT + 400 * METRE))


def test_same_street_and_number_in_two_towns_does_not_merge() -> None:
    # Vaivorykštės 12 exists in Palanga and Šventoji: trustworthy positions km apart veto.
    assert not is_duplicate(*pair(lat=LAT + 501 * METRE))
    assert not is_duplicate(*pair(lat=LAT + 8000 * METRE))


def test_far_but_untrusted_position_does_not_veto_same_address() -> None:
    assert is_duplicate(*pair(lat=LAT + 8000 * METRE, geo_precision="approx"))


def test_different_localities_do_not_merge_without_coordinates() -> None:
    a = listing(1, "a", lat=None, lon=None, geo_precision=None, address="Vytauto g. 5, Palanga")
    b = listing(2, "b", lat=None, lon=None, geo_precision=None, address="Vytauto g. 5, Šventoji")
    assert not is_duplicate(a, b)
    same = listing(2, "b", lat=None, lon=None, geo_precision=None, address="Vytauto g. 5, Palanga")
    assert is_duplicate(a, same)
    # Locality missing on one side: nothing to compare, the address decides.
    bare = listing(2, "b", lat=None, lon=None, geo_precision=None, address="Vytauto g. 5")
    assert is_duplicate(a, bare)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Vytauto g. 5, Palanga", "palanga"),
        ("Vytauto g. 5, Palangos m.", "palanga"),
        ("Vytauto g. 5, Šventoji", "sventoji"),
        ("Šventoji, Palangos miestas", "sventoji"),  # the settlement beats the municipality
        ("Kunigiškės, Palanga", "kunigiskes"),
        ("Monciškės", "monciskes"),
        ("Nemirseta, Palanga", "nemirseta"),
        ("Būtingė, Palangos sav.", "butinge"),
        ("Vanagupė", "vanagupe"),
        ("Šventosios g. 5, Palanga", "palanga"),  # a street named after a settlement
        ("Vytauto g. 5", None),
        (None, None),
    ],
)
def test_locality(raw, expected) -> None:
    assert locality(raw) == expected


# ---- link strength ------------------------------------------------------------------------


def test_close_trusted_positions_are_a_strong_link() -> None:
    assert link_strength(*pair(address=None, lat=LAT + 10 * METRE)) == "strong"


def test_same_address_with_matching_size_is_strong() -> None:
    assert link_strength(*pair(lat=None, lon=None, geo_precision=None)) == "strong"


def test_same_address_without_size_is_weak() -> None:
    assert link_strength(listing(1, "a", area_m2=None), listing(2, "b")) == "weak"


def test_street_only_fallback_is_weak() -> None:
    assert link_strength(listing(1, "a", **STREET), listing(2, "b", **STREET)) == "weak"


def test_no_link() -> None:
    assert link_strength(*pair(price=500_000)) is None


# ---- address parsing forms ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Vytauto g. nr. 5, Palanga", ("vytauto g", "5")),
        ("Vytauto g. Nr 5, Palanga", ("vytauto g", "5")),
        ("Vytauto g. 12 A, Palanga", ("vytauto g", "12a")),
        ("Vytauto g. 12a, Palanga", ("vytauto g", "12a")),
        ("Vytauto g. 12 k. 3, Palanga", ("vytauto g", "12k3")),
        ("Vytauto g. 12 k3, Palanga", ("vytauto g", "12k3")),
        ("Vytauto g. 12k3, Palanga", ("vytauto g", "12k3")),
        ("Vytauto g. 12 k. 3-5, Palanga", ("vytauto g", "12k3")),  # flat dropped
        ("Palangos m., Vytauto 5", ("vytauto", "5")),
        ("Šventoji, Vytauto g. 5", ("vytauto g", "5")),
    ],
)
def test_address_forms(raw, expected) -> None:
    assert street_and_number(raw) == expected


def test_forms_normalize_to_the_same_street_and_number() -> None:
    forms = [
        "Vytauto g. 12 k. 3",
        "Vytauto g. nr. 12k3",
        "Vytauto gatvė 12 K3",
        "Vytauto g. 12 k 3",
    ]
    assert len({street_and_number(f) for f in forms}) == 1


def test_locality_only_part_with_number_is_still_not_a_street() -> None:
    assert street_and_number("Šventoji, Palanga 5") is None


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


ADDRESSES = ["Vytauto g. 5, Palanga", "Vytauto g. 6", "Kitoji g., Palanga", None]


def test_grouping_is_independent_of_input_order() -> None:
    rng = random.Random(7)  # noqa: S311 - synthetic data
    rows = [
        listing(
            i, f"s{i % 4}", price=rng.choice([100_000, 104_000, 108_000, 150_000]),
            area_m2=rng.choice([50.0, 51.0, 52.0, 80.0]),
            address=rng.choice(ADDRESSES),
            lat=LAT + rng.randint(0, 3) * 20 * METRE,
        )
        for i in range(1, 60)
    ]  # fmt: skip
    expected = group_listings(rows)
    assert expected  # the data does produce groups
    for seed in range(5):
        shuffled = rows[:]
        random.Random(seed).shuffle(shuffled)  # noqa: S311
        assert group_listings(shuffled) == expected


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


# ---- manual overrides ---------------------------------------------------------------------


def test_manual_same_forces_merge_despite_vetoes() -> None:
    # Different type, far prices, same source: no automatic rule would link these.
    rows = [
        listing(1, "a"),
        listing(2, "a", type="house", price=900_000, address="Kitur g. 1, Kaunas"),
    ]
    assert group_listings(rows) == {}
    assert group_listings(rows, same=[(1, 2)]) == {1: 1, 2: 1}


def test_manual_same_works_for_listings_without_price_or_type() -> None:
    rows = [listing(1, "a"), listing(2, "b", price=None, type=None)]
    assert group_listings(rows, same=[(1, 2)]) == {1: 1, 2: 1}


def test_manual_pairs_with_unknown_ids_are_ignored() -> None:
    rows = [listing(1, "a"), listing(2, "b", price=900_000)]
    assert group_listings(rows, same=[(1, 99)], different=[(2, 77)]) == {}


def test_manual_group_absorbs_automatic_matches() -> None:
    # 3 matches 1 automatically; 2 is linked by hand to 1: all three end up together.
    rows = [listing(1, "a"), listing(2, "a", price=900_000), listing(3, "b")]
    assert group_listings(rows, same=[(1, 2)]) == {1: 1, 2: 1, 3: 1}


def test_different_blocks_automatic_merge() -> None:
    rows = [listing(1, "a"), listing(2, "b")]
    assert group_listings(rows) == {1: 1, 2: 1}
    assert group_listings(rows, different=[(1, 2)]) == {}


def test_different_blocks_transitive_rejoin() -> None:
    # 1~2 and 2~3 automatically; 1 and 3 are declared different, so 3 cannot join 1's group.
    rows = [listing(1, "a"), listing(2, "b"), listing(3, "c")]
    assert group_listings(rows) == {1: 1, 2: 1, 3: 1}
    assert group_listings(rows, different=[(1, 3)]) == {1: 1, 2: 1}  # 1~2 first; 3 stays out


def test_manual_same_wins_over_different() -> None:
    rows = [listing(1, "a"), listing(2, "b")]
    assert group_listings(rows, same=[(1, 2)], different=[(1, 2)]) == {1: 1, 2: 1}


def test_manual_overrides_are_deterministic() -> None:
    rows = [listing(i, s) for i, s in [(1, "a"), (2, "b"), (3, "c"), (4, "d"), (5, "e")]]
    same, different = [(1, 5)], [(2, 4)]
    expected = group_listings(rows, same=same, different=different)
    for seed in range(5):
        shuffled = rows[:]
        random.Random(seed).shuffle(shuffled)  # noqa: S311
        assert group_listings(shuffled, same=same[::-1], different=different) == expected


# ---- hand-placed positions: the scraped spot still counts -----------------------------------

FAR = 2000 * METRE  # the owner moved the pin ~2 km


def manual(id_: int = 1, source: str = "a", **over):
    """A listing the owner moved: effective position far away, scraped snapshot at LAT/LON."""
    moved = {
        "lat": LAT + FAR, "scraped_lat": LAT, "scraped_lon": LON, "scraped_geo_precision": "exact",
        "location_manual_at": "2026-01-01T00:00:00Z",
    }  # fmt: skip
    return listing(id_, source, **{**moved, **over})


def test_moved_listing_still_matches_an_ad_at_its_scraped_spot() -> None:
    # The site's address geocodes wrongly; another site's ad lands on the same wrong spot.
    assert link_strength(listing(1, "a", lat=LAT + FAR), listing(2, "b")) is None  # plain: vetoed
    assert link_strength(manual(1, "a"), listing(2, "b")) == "strong"
    assert link_strength(listing(2, "b"), manual(1, "a")) == "strong"  # symmetric


def test_moved_listing_still_matches_an_ad_at_its_effective_spot() -> None:
    near_fix = listing(2, "b", lat=LAT + FAR)
    assert link_strength(manual(1, "a"), near_fix) == "strong"


def test_veto_applies_only_when_both_positions_are_far() -> None:
    elsewhere = listing(2, "b", lat=LAT + 6 * FAR)  # > 500 m from the fix AND from the old spot
    assert link_strength(manual(1, "a"), elsewhere) is None


def test_scraped_snapshot_does_not_override_other_rules() -> None:
    other_type = listing(2, "b", type="house")
    assert link_strength(manual(1, "a"), other_type) is None
    dearer = listing(2, "b", price=200_000)
    assert link_strength(manual(1, "a"), dearer) is None


def test_group_listings_uses_the_scraped_spot_of_a_moved_listing() -> None:
    rows = [manual(1, "a"), listing(2, "b")]
    assert group_listings(rows) == {1: 1, 2: 1}


def test_rows_without_snapshot_keys_or_with_null_snapshot_behave_as_before() -> None:
    plain = listing(1, "a", lat=LAT + FAR, scraped_lat=None, scraped_lon=None)
    assert link_strength(plain, listing(2, "b")) is None


def test_untrusted_scraped_position_never_outvotes_the_owners_point() -> None:
    # Hand-placed ~14 km north; the scraper only knew the settlement centre (approx). A trusted
    # ad at the old spot with the same numbered address must stay vetoed by the owner's point.
    far = 14_000 * METRE
    moved = manual(1, "a", lat=LAT + far, scraped_geo_precision="approx")
    assert link_strength(moved, listing(2, "b")) is None
    assert group_listings([moved, listing(2, "b")]) == {}


def test_street_only_geocode_snapshot_does_not_bypass_the_street_limit() -> None:
    street = {"address": "Vytauto g., Palanga", "geo_precision": "geocoded"}  # no house number
    moved = manual(1, "a", **street, scraped_geo_precision="geocoded", lat=LAT + 6 * FAR)
    # At the (untrusted, street-only) scraped spot: only that snapshot could link them.
    other = listing(2, "b", **street)
    assert link_strength(moved, other) is None


def test_numbered_address_snapshot_is_trusted() -> None:
    moved = manual(1, "a", scraped_geo_precision="geocoded")  # "...g. 12": a numbered address
    assert link_strength(moved, listing(2, "b")) == "strong"
