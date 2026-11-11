"""Polygon helpers, stdlib only. Coordinates are GeoJSON order: (lon, lat)."""

import math
from typing import Any

# Rough bounding box of Lithuania. Anything outside is almost certainly a typo or an attack.
LON_MIN, LON_MAX = 20.9, 26.9
LAT_MIN, LAT_MAX = 53.8, 56.5
MIN_VERTICES, MAX_VERTICES = 3, 200

Ring = list[tuple[float, float]]


class InvalidPolygon(ValueError):
    """Raised with a human-readable message that is safe to show to the user."""


def validate_polygon(geojson: Any) -> Ring:
    """Check a GeoJSON Polygon geometry and return its outer ring, explicitly closed.

    An open ring (last point != first) is accepted and closed automatically, because map
    drawing tools often hand over open rings. Self-intersection is not checked.
    The returned ring has the closing point appended, so it has (distinct vertices + 1) points.
    """
    if not isinstance(geojson, dict):
        raise InvalidPolygon("Body must be a GeoJSON geometry object")
    kind = geojson.get("type")
    if kind != "Polygon":
        raise InvalidPolygon(f"Geometry type must be 'Polygon', got {str(kind)[:30]!r}")
    rings = geojson.get("coordinates")
    if not isinstance(rings, list) or not rings:
        raise InvalidPolygon("Polygon needs a 'coordinates' array with one ring")
    if len(rings) > 1:
        raise InvalidPolygon("Polygons with holes are not supported: use a single outer ring")
    raw = rings[0]
    if not isinstance(raw, list):
        raise InvalidPolygon("Ring must be an array of [lon, lat] points")
    if len(raw) > MAX_VERTICES + 1:
        raise InvalidPolygon(f"Too many vertices (max {MAX_VERTICES})")

    ring: Ring = []
    for point in raw:
        if not isinstance(point, list | tuple) or len(point) != 2:
            raise InvalidPolygon("Every point must be a [lon, lat] pair")
        lon, lat = point
        # bool is an int subclass in Python; reject it explicitly.
        if any(isinstance(v, bool) or not isinstance(v, int | float) for v in (lon, lat)):
            raise InvalidPolygon("Coordinates must be numbers")
        try:
            # JSON allows arbitrarily long integers; float() of a 400-digit int overflows.
            lon, lat = float(lon), float(lat)
        except OverflowError:
            raise InvalidPolygon("Coordinates are out of range") from None
        if not (math.isfinite(lon) and math.isfinite(lat)):
            raise InvalidPolygon("Coordinates must be finite numbers (no NaN or Infinity)")
        if not (LON_MIN <= lon <= LON_MAX and LAT_MIN <= lat <= LAT_MAX):
            raise InvalidPolygon(
                f"Point ({lon}, {lat}) is outside Lithuania "
                f"(lon {LON_MIN}-{LON_MAX}, lat {LAT_MIN}-{LAT_MAX})"
            )
        ring.append((float(lon), float(lat)))

    if len(ring) > 1 and ring[0] == ring[-1]:
        vertices = ring[:-1]
    else:
        vertices = ring
    if len(set(vertices)) < MIN_VERTICES:
        raise InvalidPolygon(f"Polygon needs at least {MIN_VERTICES} distinct vertices")
    if len(vertices) > MAX_VERTICES:
        raise InvalidPolygon(f"Too many vertices (max {MAX_VERTICES})")
    return [*vertices, vertices[0]]


def ring_to_geojson(ring: Ring) -> dict[str, Any]:
    """The normalized GeoJSON we store: one closed outer ring of [lon, lat] floats."""
    return {"type": "Polygon", "coordinates": [[list(p) for p in ring]]}


def point_in_polygon(lon: float, lat: float, ring: Ring) -> bool:
    """Ray casting: count how many polygon edges a ray going east from the point crosses.
    Odd = inside. Points exactly on an edge may fall either way."""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def bbox(ring: Ring) -> tuple[float, float, float, float]:
    """(min_lon, min_lat, max_lon, max_lat)."""
    lons = [p[0] for p in ring]
    lats = [p[1] for p in ring]
    return (min(lons), min(lats), max(lons), max(lats))
