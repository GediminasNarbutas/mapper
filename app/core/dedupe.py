"""Cross-site duplicate detection: is this listing the same property as that one?

The rule (from .claude/rules/scraping.md), with every decision spelled out:

1. Different sources only. Two ads on the SAME site are the owner's / agents' own separate ads
   (e.g. two flats in one house), never merged. The same holds transitively: a group never
   holds two listings of one source, even if A~B and B~C would chain two of them together.
2. Same listing type (apartment / house / land).
3. Both prices present and within +-10 % (relative to the smaller price, inclusive).
4. Size within +-5 %: area_m2 for apartments and houses, plot_ares for land.
   If either side has no size, the size test cannot pass, so the stricter path applies instead:
   the same street AND house number, and prices within +-5 %.
5. Same place, by either of:
   - distance < 50 m between two *trustworthy* positions. Trustworthy means geo_precision
     'exact', or 'geocoded' from an address that has a house number. 'approx' (a settlement
     centroid: every approximate listing in Palanga sits on the same point) and street-only
     geocodes (a street's centroid) are NEVER used for distance, they would merge unrelated
     listings. Missing coordinates are never trustworthy.
   - the same street and house number in the normalized address (works without coordinates).
   Two addresses on the same street with DIFFERENT house numbers are different buildings and
   veto the distance rule even if the positions are close.
   - street-only fallback (most real listings publish no house number): the same street on both
     sides, a house number on neither, and then a tighter match, price AND size within +-3 %.
     If both positions are real (not 'approx') they must also be under 1 km apart, so the same
     street name in two towns does not merge. Looser agreement would merge the many similar
     flats of one street; a rare false merge is mild because the popup still lists every ad.

Not handled on purpose: flat numbers (sites rarely publish them), so two similar flats in one
building from different sites can merge; price and size must still agree to within 10 % / 5 %.
"""

import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from functools import lru_cache
from itertools import islice
from typing import Any

MAX_DISTANCE_M = 50.0
PRICE_TOLERANCE = 0.10
PRICE_TOLERANCE_NO_SIZE = 0.05
SIZE_TOLERANCE = 0.05
STREET_ONLY_TOLERANCE = 0.03  # price and size, when neither address has a house number
STREET_ONLY_MAX_DISTANCE_M = 1000.0
EARTH_RADIUS_M = 6_371_000.0

# Street-type words and their short forms. "gatve" is what remains of "gatvė" after folding.
_STREET_WORDS = {
    "gatve": "g", "gatves": "g", "aleja": "al", "alejos": "al", "prospektas": "pr",
    "prospekto": "pr", "takas": "tak", "tako": "tak", "skersgatvis": "skg",
    "kelias": "kel", "kelio": "kel", "plentas": "pl", "miestas": "m",
}  # fmt: skip
_STREET_MARKERS = {"g", "al", "pr", "tak", "skg", "kel", "pl"}
# Name, then a house number like 12 or 12a (a flat suffix such as "-5" or "/5" is cut off).
_HOUSE_NUMBER = re.compile(r"^(?P<street>.*?)\s*(?P<number>\d+[a-z]?)(?:\s*[-/]\s*\d+\w*)?$")


def _fold(text: str) -> str:
    """Lowercase and drop diacritics: sites disagree on writing 'Šventoji' or 'Sventoji'."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def normalize_address(address: str | None) -> str:
    """Comparable form of an address: folded, punctuation gone, street words abbreviated
    ('gatve' -> 'g', 'prospektas' -> 'pr'), whitespace collapsed. Parts stay comma-separated."""
    if not address:
        return ""
    parts = []
    for part in _fold(address).split(","):
        words = re.sub(r"[^\w/-]+", " ", part).split()
        words = [_STREET_WORDS.get(w, w) for w in words]
        if words:
            parts.append(" ".join(words))
    return ", ".join(parts)


@lru_cache(maxsize=20_000)  # grouping parses each address thousands of times
def street_and_number(address: str | None) -> tuple[str, str | None] | None:
    """(street, house number) from the address part that names a street, e.g.
    'Vaivorykštės g. 12A, Palanga' -> ('vaivorykstes g', '12a'). The number is None when the
    street has none. None when nothing looks like a street. A part counts as a street if it
    has a street-type word (g., al., pr. ...) or is the first part ('Vaivorykstes 12, Palanga');
    'Palanga 5' later in the address is not a street."""
    for index, part in enumerate(normalize_address(address).split(", ")):
        has_marker = bool(set(part.split()) & _STREET_MARKERS)
        if not has_marker and index > 0:
            continue
        match = _HOUSE_NUMBER.match(part)
        if match and match["street"].strip():
            return match["street"].strip(), match["number"]
        if has_marker:
            return part, None
    return None


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


def _within(a: float, b: float, tolerance: float) -> bool:
    """|a - b| <= tolerance of the smaller value; symmetric."""
    return abs(a - b) <= tolerance * min(a, b)


def _size(listing: Mapping[str, Any]) -> float | None:
    key = "plot_ares" if listing["type"] == "land" else "area_m2"
    return listing[key] or None  # 0 and None both mean "unknown"


def _trusted_position(listing: Mapping[str, Any], has_number: bool) -> bool:
    if listing["lat"] is None or listing["lon"] is None:
        return False
    precision = listing["geo_precision"]
    return precision == "exact" or (precision == "geocoded" and has_number)


def _street_only_match(
    a: Mapping[str, Any], b: Mapping[str, Any], size_a: float, size_b: float
) -> bool:
    """Same street, no house numbers: only a tight price and size match counts."""
    if not (
        _within(a["price"], b["price"], STREET_ONLY_TOLERANCE)
        and _within(size_a, size_b, STREET_ONLY_TOLERANCE)
    ):
        return False
    real = [
        x for x in (a, b) if x["geo_precision"] in ("exact", "geocoded") and x["lat"] is not None
    ]
    if len(real) == 2:
        return haversine_m(a["lat"], a["lon"], b["lat"], b["lon"]) < STREET_ONLY_MAX_DISTANCE_M
    return True


def is_duplicate(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """True when `a` and `b` (dict-like rows with source, type, price, area_m2, plot_ares,
    address, lat, lon, geo_precision) are the same property on two sites. See module docstring."""
    if a["source"] == b["source"] or not a["type"] or a["type"] != b["type"]:
        return False
    if not a["price"] or not b["price"]:
        return False
    if not _within(a["price"], b["price"], PRICE_TOLERANCE):
        return False

    size_a, size_b = _size(a), _size(b)
    # Cheap numeric rejects first: this runs for many pairs, address parsing only for survivors.
    if size_a is not None and size_b is not None and not _within(size_a, size_b, SIZE_TOLERANCE):
        return False

    addr_a = street_and_number(a["address"])
    addr_b = street_and_number(b["address"])
    number_a = addr_a[1] if addr_a else None
    number_b = addr_b[1] if addr_b else None
    same_address = number_a is not None and addr_a == addr_b  # same street AND same number

    if size_a is None or size_b is None:
        return same_address and _within(a["price"], b["price"], PRICE_TOLERANCE_NO_SIZE)

    if same_address:
        return True
    if number_a is None and number_b is None and addr_a is not None and addr_a == addr_b:
        return _street_only_match(a, b, size_a, size_b)
    different_buildings = (
        addr_a is not None
        and addr_b is not None
        and addr_a[0] == addr_b[0]
        and number_a is not None
        and number_b is not None
        and number_a != number_b
    )
    if different_buildings:
        return False
    if not (
        _trusted_position(a, number_a is not None) and _trusted_position(b, number_b is not None)
    ):
        return False
    return haversine_m(a["lat"], a["lon"], b["lat"], b["lon"]) < MAX_DISTANCE_M


# ---- grouping ----------------------------------------------------------------------------


def group_listings(listings: Iterable[Mapping[str, Any]]) -> dict[int, int]:
    """{listing id: group id} for every listing that has at least one duplicate; listings
    without one are absent. group id = the smallest member id, so it stays the same while the
    oldest member lives and a newcomer joins.

    Per type, listings are sorted by price and each one is only compared with those up to 10 %
    dearer (nobody further can match), so thousands of listings stay fast instead of comparing
    every pair."""
    # (row, source, price, size): numbers pulled out once so the hot loop below can reject
    # most pairs with plain arithmetic before calling is_duplicate.
    by_type: dict[str, list[tuple[Mapping[str, Any], str, float, float | None]]] = {}
    for row in listings:
        if row["type"] and row["price"]:
            by_type.setdefault(row["type"], []).append(
                (row, row["source"], row["price"], _size(row))
            )

    pairs: list[tuple[int, int]] = []
    sources: dict[int, str] = {}
    for entries in by_type.values():
        entries.sort(key=lambda e: e[2])
        for i, (a, source_a, price_a, size_a) in enumerate(entries):
            sources[a["id"]] = source_a
            limit = price_a * (1 + PRICE_TOLERANCE)
            for b, source_b, price_b, size_b in islice(entries, i + 1, None):
                if price_b > limit:
                    break
                if source_a == source_b:
                    continue
                if (
                    size_a is not None
                    and size_b is not None
                    and abs(size_a - size_b) > SIZE_TOLERANCE * min(size_a, size_b)
                ):
                    continue
                if is_duplicate(a, b):
                    pairs.append((min(a["id"], b["id"]), max(a["id"], b["id"])))
    pairs.sort()  # deterministic, independent of DB order

    parent: dict[int, int] = {}
    members: dict[int, set[int]] = {}
    member_sources: dict[int, set[str]] = {}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for first, second in pairs:
        for x in (first, second):
            if x not in parent:
                parent[x] = x
                members[x] = {x}
                member_sources[x] = {sources[x]}
        root_a, root_b = find(first), find(second)
        # Never let a chain A~B~C put two listings of one site in a group.
        if root_a == root_b or member_sources[root_a] & member_sources[root_b]:
            continue
        parent[root_b] = root_a
        members[root_a] |= members.pop(root_b)
        member_sources[root_a] |= member_sources.pop(root_b)

    return {x: min(members[find(x)]) for x in parent if len(members[find(x)]) > 1}
