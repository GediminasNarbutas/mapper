import json
import math
from pathlib import Path

import pytest

from app.core.geo import InvalidPolygon, bbox, point_in_polygon, validate_polygon

SEED = json.loads(Path("seed/default_area.geojson").read_text(encoding="utf-8"))


def poly(*points: list) -> dict:
    return {"type": "Polygon", "coordinates": [list(points)]}


TRIANGLE = poly([21.0, 55.9], [21.1, 55.9], [21.05, 56.0], [21.0, 55.9])


def test_seed_is_valid() -> None:
    ring = validate_polygon(SEED)
    assert len(ring) == 11 and ring[0] == ring[-1]


def test_open_ring_is_closed_automatically() -> None:
    ring = validate_polygon(poly([21.0, 55.9], [21.1, 55.9], [21.05, 56.0]))
    assert ring[0] == ring[-1] and len(ring) == 4


@pytest.mark.parametrize(
    ("geojson", "message"),
    [
        ("nope", "geometry object"),
        ({"type": "Point", "coordinates": [21, 55.9]}, "Polygon"),
        ({"type": "MultiPolygon", "coordinates": []}, "Polygon"),
        ({"type": "Polygon"}, "coordinates"),
        ({"type": "Polygon", "coordinates": []}, "coordinates"),
        (poly([21.0, 55.9], [21.1, 55.9], [21.0, 55.9]), "at least 3"),
        (poly([21.0, 55.9], [21.0, 55.9], [21.1, 55.9], [21.0, 55.9]), "at least 3"),
        (poly([21.0, 55.9], [21.1, 55.9], [math.nan, 56.0]), "finite"),
        (poly([21.0, 55.9], [21.1, 55.9], [math.inf, 56.0]), "finite"),
        (poly([21.0, 55.9], [21.1, 55.9], ["a", 56.0]), "numbers"),
        (poly([21.0, 55.9], [21.1, 55.9], [True, 56.0]), "numbers"),
        (poly([21.0, 55.9], [21.1, 55.9], [21.0]), "pair"),
        (poly([21.0, 55.9], [21.1, 55.9], [30.0, 56.0]), "outside Lithuania"),
        (poly([21.0, 55.9], [21.1, 55.9], [21.0, 50.0]), "outside Lithuania"),
    ],
)
def test_invalid_polygons_are_rejected(geojson: object, message: str) -> None:
    with pytest.raises(InvalidPolygon, match=message):
        validate_polygon(geojson)


def test_holes_are_rejected() -> None:
    hole = [[21.02, 55.91], [21.04, 55.91], [21.03, 55.93], [21.02, 55.91]]
    geojson = {"type": "Polygon", "coordinates": [TRIANGLE["coordinates"][0], hole]}
    with pytest.raises(InvalidPolygon, match="holes"):
        validate_polygon(geojson)


def circle(n: int) -> dict:
    angles = [2 * math.pi * i / n for i in range(n)]
    return poly(*[[21.0 + 0.01 * math.cos(a), 55.9 + 0.01 * math.sin(a)] for a in angles])


def test_vertex_limit() -> None:
    assert len(validate_polygon(circle(200))) == 201
    with pytest.raises(InvalidPolygon, match="Too many"):
        validate_polygon(circle(201))


@pytest.mark.parametrize(
    ("lon", "lat", "expected"),
    [
        (21.068, 55.918, True),  # Palanga centre
        (21.08, 56.03, True),  # Sventoji
        (21.24, 55.89, False),  # Kretinga
        (21.0, 55.9, False),  # west of the strip (in the sea)
        (21.07, 55.80, False),  # south of the strip
        (21.07, 56.10, False),  # north of the strip
        (21.0919, 55.9, True),  # just inside the east edge
        (21.0921, 55.9, False),  # just outside the east edge
    ],
)
def test_point_in_seed_polygon(lon: float, lat: float, expected: bool) -> None:
    assert point_in_polygon(lon, lat, validate_polygon(SEED)) is expected


def test_bbox() -> None:
    assert bbox(validate_polygon(SEED)) == (21.030, 55.855, 21.115, 56.052)
