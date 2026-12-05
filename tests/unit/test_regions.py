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
        ("Namas Klaipėdos rajone", None),
        ("Klaipėdos rajone, Gargždai", None),
        ("Klaipėdos raj.", None),
        ("Klaipėdos r. sav.", None),
        ("Šiaulių r.", None),
        ("Panevėžio rajonas", None),
        # Kaunas and Vilnius include their district municipality (B1)
        ("Kauno r., Garliava", "kaunas"),
        ("Kauno rajone, Garliava", "kaunas"),
        ("Dvaro g., Garliava, Kauno r. sav.", "kaunas"),
        ("Kauno rajono sav.", "kaunas"),
        ("Kauno raj.", "kaunas"),
        ("Kauno rj.", "kaunas"),  # another common abbreviation
        ("Klaipėdos rj.", None),
        ("Nemenčinė, Vilniaus r.", "vilnius"),
        ("Vilniaus rajonas", "vilnius"),
        ("Kauno g., Vilnius", "vilnius"),  # a street named after Kaunas, in Vilnius
        ("Vilniaus g., Kaunas", "kaunas"),
        ("Vilniaus g., Palanga", "palanga"),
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


def test_only_kaunas_and_vilnius_have_a_district() -> None:
    districts = {k: r.district_town for k, r in regions.REGIONS.items() if r.district_town}
    assert districts == {"vilnius": "Vilniaus r.", "kaunas": "Kauno r."}


@pytest.mark.parametrize("key", ["kaunas", "vilnius"])
def test_district_seed_is_simplified_and_covers_city_and_district(key: str) -> None:
    ring = validate_polygon(regions.default_polygon(key))
    assert len(ring) - 1 <= 60  # distinct vertices
    towns = {  # a point in the city centre and a few district towns
        "kaunas": [(23.9036, 54.8985), (23.87, 54.82), (23.58, 55.04), (24.07, 54.96)],
        "vilnius": [(25.2797, 54.6872), (25.35, 54.84), (25.6, 54.55)],
    }[key]
    for lon, lat in towns:
        assert point_in_polygon(lon, lat, ring), (key, lon, lat)
    lat_min, lat_max, lon_min, lon_max = regions.geocode_box(key)  # the box follows the seed
    assert all(lat_min < lat < lat_max and lon_min < lon < lon_max for lon, lat in towns)


def test_district_seed_does_not_swallow_other_regions() -> None:
    kaunas = validate_polygon(regions.default_polygon("kaunas"))
    vilnius = validate_polygon(regions.default_polygon("vilnius"))
    assert not point_in_polygon(21.1443, 55.7033, kaunas)  # Klaipeda
    assert not point_in_polygon(
        regions.REGIONS["kaunas"].lon, regions.REGIONS["kaunas"].lat, vilnius
    )
    assert not point_in_polygon(
        regions.REGIONS["vilnius"].lon, regions.REGIONS["vilnius"].lat, kaunas
    )
