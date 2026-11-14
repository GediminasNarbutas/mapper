import pytest

from app.core import regions
from app.core.geo import point_in_polygon, validate_polygon


@pytest.mark.parametrize("key", regions.REGION_KEYS)
def test_seed_polygon_valid_and_contains_centre_area(key: str) -> None:
    ring = validate_polygon(regions.default_polygon(key))
    assert len(ring) >= 4
    region = regions.REGIONS[key]
    if key != "neringa":  # the spit is a thin strip; its centre point is in the lagoon
        assert point_in_polygon(region.lon, region.lat, ring)


def test_neringa_polygon_covers_nida_and_juodkrante() -> None:
    ring = validate_polygon(regions.default_polygon("neringa"))
    assert point_in_polygon(21.005, 55.304, ring)  # Nida
    assert point_in_polygon(21.105, 55.55, ring)  # Juodkrante


def test_keys_and_aliases() -> None:
    assert regions.REGION_KEYS == (
        "palanga", "neringa", "vilnius", "kaunas", "klaipeda", "siauliai", "panevezys",
    )  # fmt: skip
    assert regions.resolve_alias("Šiauliai") == "siauliai"
    assert regions.resolve_alias("Klaipeda") == "klaipeda"
    assert regions.resolve_alias("Nida") == "neringa"
    assert regions.resolve_alias("Mars") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Šviesos g., Monciškės, Palanga", "palanga"),
        ("Mokyklos g., Šventoji", "palanga"),
        ("Kunigiškės", "palanga"),
        ("Pušyno g., Nida", "neringa"),
        ("Juodkrantė, Neringa", "neringa"),
        ("Savanorių pr., Žaliakalnis, Kaunas", "kaunas"),
        ("Žirmūnai, Vilnius", "vilnius"),
        ("Turistų g., Klaipėda", "klaipeda"),
        ("Aušros al., Šiauliai", "siauliai"),
        ("Respublikos g., Panevėžys", "panevezys"),
        ("Klaipėdos pl., Palanga", "palanga"),  # a street named after Klaipėda
        ("Svencelė, Klaipėdos r.", None),  # district, not the city
        ("Kauno r., Garliava", None),
        ("Namas Klaipėdos rajone", None),
        ("Kauno rajone, Garliava", None),
        ("Klaipėdos raj.", None),
        ("Vilniaus apskr.", None),
        ("Kauno apskritis", None),
        ("Klaipėdos sav.", None),
        ("Šiaulių seniūnija", None),
        ("Panevėžio sen.", None),
        ("Nida, Neringos sav.", "neringa"),
        (None, None),
    ],
)
def test_locality_mapping(text: str | None, expected: str | None) -> None:
    assert regions.region_of_text(text) == expected


def test_assign_region_by_text_then_coords_then_none() -> None:
    assert regions.assign_region("Kaunas", None, 55.9, 21.0) == "kaunas"  # text beats coords
    assert regions.assign_region(None, None, 54.90, 23.90) == "kaunas"
    assert regions.assign_region(None, None, 56.03, 21.09) == "palanga"  # Šventoji, 12 km
    assert regions.assign_region(None, None, 55.0, 22.5) is None  # > 25 km from every centre
    assert regions.assign_region("???", None, None, None) is None


def test_geocode_box_surrounds_polygon() -> None:
    lat_min, lat_max, lon_min, lon_max = regions.geocode_box("kaunas")
    assert lat_min < 54.835 and lat_max > 54.955 and lon_min < 23.835 and lon_max > 24.03
    assert regions.in_any_box(54.9, 23.9)
    assert not regions.in_any_box(55.0, 22.5)
