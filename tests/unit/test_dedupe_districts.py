"""Kaunas vs "Kauno r." (and Vilnius vs "Vilniaus r."): no city-versus-district veto.

Border suburbs are listed inconsistently across sites, so the same property may be "…, Kaunas" on
one site and "…, Kauno r." on another. Only the 50 m / 500 m position rules and the street
rules separate listings, as everywhere else."""

import pytest

from app.core.dedupe import group_listings, is_duplicate, link_strength, locality

LAT, LON = 54.8985, 23.9036
METRE = 1 / 111_195  # degrees of latitude per metre


def ad(id_: int, source: str, address: str, north_m: float = 0.0, **over):
    base = {
        "id": id_, "source": source, "type": "house", "price": 200_000, "area_m2": 120.0,
        "plot_ares": 8.0, "address": address, "lat": LAT + north_m * METRE, "lon": LON,
        "geo_precision": "exact",
    }  # fmt: skip
    return {**base, **over}


@pytest.mark.parametrize(
    ("city_address", "district_address"),
    [
        ("Žvejų g. 5, Kaunas", "Žvejų g. 5, Kauno r."),
        ("Žvejų g. 5, Kaunas", "Žvejų g. 5, Garliava, Kauno r."),
        ("Vilniaus g. 5, Vilnius", "Vilniaus g. 5, Vilniaus r."),
    ],
)
def test_same_address_city_vs_district_merges(city_address: str, district_address: str) -> None:
    a = ad(1, "aruodas", city_address)
    b = ad(2, "skelbiu", district_address, north_m=20)  # 20 m apart
    assert link_strength(a, b) == "strong"
    assert is_duplicate(a, b)
    groups = group_listings([a, b])
    assert groups[1] == groups[2]


def test_farther_than_500_m_does_not_merge_even_with_the_same_street_name() -> None:
    a = ad(1, "aruodas", "Žvejų g. 5, Kaunas")
    b = ad(2, "skelbiu", "Žvejų g. 5, Kauno r.", north_m=900)  # a namesake street elsewhere
    assert link_strength(a, b) is None
    groups = group_listings([a, b])
    assert groups == {}  # nobody has a duplicate


def test_district_names_are_not_localities() -> None:
    assert locality("Žvejų g. 5, Kauno r.") is None
    assert locality("Dvaro g., Garliava, Kauno r.") is None
