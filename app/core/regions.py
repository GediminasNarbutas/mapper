"""Region registry: the towns the app can monitor, stdlib only.

A region is a main city area (Palanga municipality, Neringa, Vilnius, ...). Each has its own
search polygon history, listings and (when active) daily scrape. This module holds the constants
plus the helpers that decide which region a listing belongs to: by the places an address names,
else by the nearest region centre. Kaunas and Vilnius also own their district municipality
("Garliava, Kauno r." is Kaunas): `Region.district_town` and the seed polygons cover it.
"""

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SEED_DIR = Path(__file__).parents[2] / "seed"
DEFAULT_REGION = "kaunas"  # what a fresh install starts on; see migration 010
NEAREST_CENTER_MAX_KM = 25.0
BOX_MARGIN_DEG = 0.08  # slack around a region's polygon for geocoder hits


@dataclass(frozen=True)
class Region:
    key: str  # DB value, URL value: lowercase ascii
    name: str  # display name with Lithuanian diacritics
    aliases: tuple[str, ...]  # ascii spellings accepted as input
    town: str  # name geocoders know; appended to scraped street addresses
    lat: float
    lon: float
    zoom: int
    seed_file: Path
    stems: tuple[str, ...]  # folded word prefixes naming this region (see region_of_text)
    # Only Kaunas and Vilnius: the surrounding district municipality (Kauno r. sav.) belongs to
    # the region. `district_stems` are folded name prefixes ("kaun" matches "Kauno r."); and
    # `district_town` is the label appended to district addresses in place of `town`.
    district_stems: tuple[str, ...] = ()
    district_town: str | None = None


REGIONS: dict[str, Region] = {
    r.key: r
    for r in (
        Region(
            "palanga", "Palanga", ("palanga",), "Palanga", 55.9175, 21.0686, 12,
            SEED_DIR / "default_area.geojson",
            ("palang", "sventoj", "sventos", "kunigisk", "moncisk", "nemirset", "buting",
             "vanagup"),
        ),
        Region(
            "neringa", "Neringa", ("nida", "neringa"), "Neringa", 55.42, 21.06, 10,
            SEED_DIR / "regions" / "neringa.geojson",
            ("nering", "nida", "nidos", "nidoj", "juodkrant", "preil", "pervalk"),
        ),
        Region(
            "vilnius", "Vilnius", ("vilnius",), "Vilnius", 54.6872, 25.2797, 12,
            SEED_DIR / "regions" / "vilnius.geojson",
            ("vilni", "pilait", "pasilaic", "karolinisk", "fabijonisk", "zirmun", "antakaln",
             "naujinink", "lazdyn", "justinisk", "virsulisk", "santarisk", "verkiai", "seskin"),
            ("vilni",), "Vilniaus r.",
        ),
        Region(
            "kaunas", "Kaunas", ("kaunas",), "Kaunas", 54.8985, 23.9036, 12,
            SEED_DIR / "regions" / "kaunas.geojson",
            ("kaunas", "kauno", "kaune", "zaliakaln", "vilijampol", "petrasiun", "silainia",
             "aleksot", "panemun"),
            ("kaun",), "Kauno r.",
        ),
        Region(
            "klaipeda", "Klaipėda", ("klaipeda",), "Klaipėda", 55.7033, 21.1443, 12,
            SEED_DIR / "regions" / "klaipeda.geojson",
            ("klaiped", "smilty", "melnrag", "girulia"),
        ),
        Region(
            "siauliai", "Šiauliai", ("siauliai",), "Šiauliai", 55.9349, 23.3137, 12,
            SEED_DIR / "regions" / "siauliai.geojson",
            ("siauli", "lieporiai"),
        ),
        Region(
            "panevezys", "Panevėžys", ("panevezys",), "Panevėžys", 55.7348, 24.3575, 12,
            SEED_DIR / "regions" / "panevezys.geojson",
            ("panevez",),
        ),
    )
}  # fmt: skip
REGION_KEYS = tuple(REGIONS)

# A place name followed by one of these is a street or a district, not the town itself:
# "Klaipėdos pl." (a street in Palanga), "Klaipėdos r." (Klaipėda district). The exception is the
# district of a region that has one (see `Region.district_stems`): "Kauno r." is Kaunas.
_DISTRICT_NEXT = {"r", "rj", "raj", "rajonas", "rajono", "rajone"}
_NOT_TOWN_NEXT = _DISTRICT_NEXT | {
    "g", "pl", "pr", "al", "gatve", "plentas", "prospektas", "aleja", "skg", "kel", "tak",
    "sav", "savivaldybe", "savivaldybes", "apskr", "apskritis", "apskrities",
    "seniunija", "seniunijos", "seniunijoje", "sen",
}  # fmt: skip


def is_region(key: object) -> bool:
    return isinstance(key, str) and key in REGIONS


def fold(text: str) -> str:
    """Lowercase, no diacritics: 'Šiauliai' -> 'siauliai'."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def resolve_alias(text: str) -> str | None:
    """'Klaipėda', 'siauliai', 'nida' -> region key, or None."""
    word = fold(text).strip()
    for region in REGIONS.values():
        if word == region.key or word in region.aliases:
            return region.key
    return None


def region_of_text(*texts: str | None) -> str | None:
    """The region an address/title names, or None. The LAST named place wins (addresses read
    street, settlement, town). Places followed by a street word or 'r.' are skipped, except the
    district of Kaunas and Vilnius ("Garliava, Kauno r." is Kaunas)."""
    tokens = re.findall(r"[a-z0-9]+", fold(" ".join(t for t in texts if t)))
    found: str | None = None
    for i, token in enumerate(tokens):
        follower = tokens[i + 1] if i + 1 < len(tokens) else ""
        if follower in _NOT_TOWN_NEXT:
            if follower in _DISTRICT_NEXT:
                for region in REGIONS.values():
                    if any(token.startswith(stem) for stem in region.district_stems):
                        found = region.key
            continue
        for region in REGIONS.values():
            if any(token.startswith(stem) for stem in region.stems):
                found = region.key
    return found


def names_district(*texts: str | None) -> bool:
    """True when the text names the district of Kaunas or Vilnius ("Garliava, Kauno r."): a
    district-name stem followed by "r./raj./rajonas". Such an address is NOT the city itself."""
    tokens = re.findall(r"[a-z0-9]+", fold(" ".join(t for t in texts if t)))
    stems = tuple(stem for region in REGIONS.values() for stem in region.district_stems)
    return any(
        tokens[i + 1] in _DISTRICT_NEXT and token.startswith(stems)
        for i, token in enumerate(tokens[:-1])
    )


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat, dlon = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + (
        math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def nearest_region(lat: float, lon: float) -> str | None:
    """Region whose centre is closest, if within NEAREST_CENTER_MAX_KM."""
    best = min(REGIONS.values(), key=lambda r: distance_km(lat, lon, r.lat, r.lon))
    if distance_km(lat, lon, best.lat, best.lon) <= NEAREST_CENTER_MAX_KM:
        return best.key
    return None


def assign_region(
    address: str | None, title: str | None, lat: float | None, lon: float | None
) -> str | None:
    """Locality mapping first, then the nearest centre by coordinates, else None."""
    by_text = region_of_text(address, title)
    if by_text is not None:
        return by_text
    if lat is not None and lon is not None:
        return nearest_region(lat, lon)
    return None


def validate_seeds() -> None:
    """Fail fast (startup) when any region's bundled polygon is missing or invalid."""
    from app.core.geo import InvalidPolygon, validate_polygon

    for key in REGIONS:
        try:
            validate_polygon(default_polygon(key))
        except (OSError, ValueError, KeyError, InvalidPolygon) as exc:
            raise RuntimeError(
                f"Seed polygon of region {key!r} ({REGIONS[key].seed_file}) is unusable: {exc}"
            ) from exc


def default_polygon(key: str) -> dict[str, Any]:
    """The region's seed polygon as parsed GeoJSON (a draft the user refines with Edit area)."""
    return json.loads(REGIONS[key].seed_file.read_text(encoding="utf-8"))


def geocode_box(key: str) -> tuple[float, float, float, float]:
    """(lat_min, lat_max, lon_min, lon_max): polygon bounds plus a margin. A geocoder hit outside
    it is a namesake street elsewhere."""
    ring = default_polygon(key)["coordinates"][0]
    lons, lats = [p[0] for p in ring], [p[1] for p in ring]
    return (
        min(lats) - BOX_MARGIN_DEG,
        max(lats) + BOX_MARGIN_DEG,
        min(lons) - BOX_MARGIN_DEG,
        max(lons) + BOX_MARGIN_DEG,
    )


def in_any_box(lat: float, lon: float) -> bool:
    for key in REGIONS:
        lat_min, lat_max, lon_min, lon_max = geocode_box(key)
        if lat_min <= lat <= lat_max and lon_min <= lon <= lon_max:
            return True
    return False
