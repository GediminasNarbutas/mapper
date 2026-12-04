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
   Vetoes that apply to every path: two trustworthy positions more than 500 m apart (the same
   street and number exists in Palanga and Šventoji), and two different known localities
   (Palanga, Šventoji, Kunigiškės, ...) in the addresses.
   - street-only fallback (most real listings publish no house number): the same street on both
     sides, a house number on neither, and then a tighter match, price AND size within +-3 %.
     If both positions are real (not 'approx') they must also be under 1 km apart, so the same
     street name in two towns does not merge. Looser agreement would merge the many similar
     flats of one street; a rare false merge is mild because the popup still lists every ad.

Link strength (link_strength): "strong" = trustworthy positions under 50 m, or the same street
and number with sizes within tolerance. "weak" = street-only fallback, or the same address
with a missing size. The runner only silences a new listing's notification on a strong link.

Not handled on purpose: flat numbers (sites rarely publish them), so two similar flats in one
building from different sites can merge; price and size must still agree to within 10 % / 5 %.
"""

import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any

MAX_DISTANCE_M = 50.0
SAME_ADDRESS_MAX_DISTANCE_M = 500.0  # trustworthy positions further apart veto any merge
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
# Name, then a house number like 12, 12a or 12k3 (korpusas; a flat suffix such as "-5" or "/5"
# is cut off).
_HOUSE_NUMBER = re.compile(
    r"^(?P<street>.*?)\s*(?P<number>\d+[a-z]?(?:k\d+)?)(?:\s*[-/]\s*\d+\w*)?$"
)
_NR = re.compile(r"\bnr\b")
_KORPUSAS = re.compile(r"(\d+[a-z]?)\s*(?:korp|k)\s*(\d+)")  # "12 k. 3", "12 k3" -> "12k3"
_NUMBER_LETTER = re.compile(
    r"(\d+)\s+([a-fh-ln-z])(?!\w)"
)  # "12 A" -> "12a"; not g/m (street words)
# Settlements of Palanga municipality, folded, by every form the sites use.
_LOCALITIES = {
    "palanga": "palanga", "palangos": "palanga", "sventoji": "sventoji",
    "sventosios": "sventoji", "kunigiskes": "kunigiskes", "monciskes": "monciskes",
    "nemirseta": "nemirseta", "nemirsetos": "nemirseta", "butinge": "butinge",
    "butinges": "butinge", "vanagupe": "vanagupe", "vanagupes": "vanagupe",
}  # fmt: skip
_MUNICIPALITY = "palanga"  # the umbrella: any settlement named alongside it is the real one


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
        text = _NR.sub(" ", re.sub(r"[^\w/-]+", " ", part))
        text = _NUMBER_LETTER.sub(r"\1\2", _KORPUSAS.sub(r"\1k\2", text))
        words = [_STREET_WORDS.get(w, w) for w in text.split()]
        if words:
            parts.append(" ".join(words))
    return ", ".join(parts)


def _is_locality_name(street: str) -> bool:
    return all(w in _LOCALITIES or w in ("m", "sav") for w in street.split())


@lru_cache(maxsize=20_000)
def locality(address: str | None) -> str | None:
    """The settlement an address names (palanga, sventoji, kunigiskes, monciskes, nemirseta,
    butinge, vanagupe), or None. A settlement beats 'Palanga' ('Šventoji, Palangos miestas' is
    Šventoji). Parts with a street word are skipped: 'Šventosios g. 5' is a street."""
    found: set[str] = set()
    for part in normalize_address(address).split(", "):
        words = part.split()
        if set(words) & _STREET_MARKERS:
            continue
        found.update(_LOCALITIES[w] for w in words if w in _LOCALITIES)
    found_specific = found - {_MUNICIPALITY}
    if found_specific:
        return min(found_specific)
    return _MUNICIPALITY if found else None


@lru_cache(maxsize=20_000)  # grouping parses each address thousands of times
def street_and_number(address: str | None) -> tuple[str, str | None] | None:
    """(street, house number) from the address part that names a street, e.g.
    'Vaivorykštės g. 12A, Palanga' -> ('vaivorykstes g', '12a'). The number is None when the
    street has none. None when nothing looks like a street. A part counts as a street if it
    has a street-type word (g., al., pr. ...) or is the first part ('Vaivorykstes 12, Palanga');
    a bare name with a number later in the address ('Palangos m., Vytauto 5') is a street unless it
    is a settlement name ('Palanga 5')."""
    for index, part in enumerate(normalize_address(address).split(", ")):
        has_marker = bool(set(part.split()) & _STREET_MARKERS)
        match = _HOUSE_NUMBER.match(part)
        street = match["street"].strip() if match else ""
        # After the first part a bare name counts only with a house number and when it is not
        # itself a settlement: 'Palangos m., Vytauto 5' yes, 'Kunigiškės, Palanga 5' no.
        if not has_marker and index > 0 and not (street and not _is_locality_name(street)):
            continue
        if match and street:
            return street, match["number"]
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


def _scraped_view(row: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The row as the scraper saw it, for a listing the owner moved by hand (rows carrying
    scraped_lat/scraped_lon); None for every other row, and when the scraped position was not
    trustworthy (approx, or geocoded without a house number): such a position carries no distance
    veto, so using it would let a vague guess outvote the owner's own point."""
    if "scraped_lat" not in row.keys() or row["scraped_lat"] is None:  # noqa: SIM118 - sqlite Row
        return None
    view = {
        **dict(row),
        "lat": row["scraped_lat"],
        "lon": row["scraped_lon"],
        "geo_precision": row["scraped_geo_precision"],
    }
    address = street_and_number(row["address"])
    if not _trusted_position(view, address is not None and address[1] is not None):
        return None
    return view


_STRENGTH_RANK = {None: 0, "weak": 1, "strong": 2}


def link_strength(a: Mapping[str, Any], b: Mapping[str, Any]) -> str | None:
    """link_strength_at_positions, also tried with the SCRAPED position of a hand-moved side.
    Typical case: a site's address geocodes to a wrong spot, the owner fixes the pin, and another
    site's ad of the same property geocodes to the same wrong spot. The distance veto then only
    holds when the effective AND the scraped positions are both too far away. Returns the
    strongest result."""
    best = _link_strength_at_positions(a, b)
    if best == "strong":
        return best
    views_a = [a, *filter(None, [_scraped_view(a)])]
    views_b = [b, *filter(None, [_scraped_view(b)])]
    if len(views_a) == 1 and len(views_b) == 1:
        return best
    for view_a in views_a:
        for view_b in views_b:
            found = _link_strength_at_positions(view_a, view_b)
            if _STRENGTH_RANK[found] > _STRENGTH_RANK[best]:
                best = found
    return best


def _link_strength_at_positions(a: Mapping[str, Any], b: Mapping[str, Any]) -> str | None:
    """How firmly `a` and `b` (dict-like rows with source, type, price, area_m2, plot_ares,
    address, lat, lon, geo_precision) are the same property on two sites: "strong", "weak" or
    None (not duplicates). See the module docstring."""
    if a["source"] == b["source"] or not a["type"] or a["type"] != b["type"]:
        return None
    if not a["price"] or not b["price"]:
        return None
    if not _within(a["price"], b["price"], PRICE_TOLERANCE):
        return None

    size_a, size_b = _size(a), _size(b)
    # Cheap numeric rejects first: this runs for many pairs, address parsing only for survivors.
    if size_a is not None and size_b is not None and not _within(size_a, size_b, SIZE_TOLERANCE):
        return None

    addr_a = street_and_number(a["address"])
    addr_b = street_and_number(b["address"])
    number_a = addr_a[1] if addr_a else None
    number_b = addr_b[1] if addr_b else None
    same_address = number_a is not None and addr_a == addr_b  # same street AND same number

    locality_a, locality_b = locality(a["address"]), locality(b["address"])
    if locality_a and locality_b and locality_a != locality_b:
        return None
    trusted = _trusted_position(a, number_a is not None) and _trusted_position(
        b, number_b is not None
    )
    distance = haversine_m(a["lat"], a["lon"], b["lat"], b["lon"]) if trusted else None
    if distance is not None and distance > SAME_ADDRESS_MAX_DISTANCE_M:
        return None

    if size_a is None or size_b is None:
        if same_address and _within(a["price"], b["price"], PRICE_TOLERANCE_NO_SIZE):
            return "weak"
        return None

    if same_address:
        return "strong"
    if number_a is None and number_b is None and addr_a is not None and addr_a == addr_b:
        return "weak" if _street_only_match(a, b, size_a, size_b) else None
    different_buildings = (
        addr_a is not None
        and addr_b is not None
        and addr_a[0] == addr_b[0]
        and number_a is not None
        and number_b is not None
        and number_a != number_b
    )
    if different_buildings:
        return None
    if distance is not None and distance < MAX_DISTANCE_M:
        return "strong"
    return None


def is_duplicate(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """True when `a` and `b` are the same property on two sites (any link strength)."""
    return link_strength(a, b) is not None


# ---- grouping ----------------------------------------------------------------------------


def group_listings(
    listings: Iterable[Mapping[str, Any]],
    same: Iterable[tuple[int, int]] = (),
    different: Iterable[tuple[int, int]] = (),
) -> dict[int, int]:
    """{listing id: group id} for every listing that has at least one duplicate; listings
    without one are absent. group id = the smallest member id, so it stays the same while the
    oldest member lives and a newcomer joins.

    Manual decisions (pairs of listing ids, order inside a pair does not matter):
    - `same` pairs are merged FIRST, with no type / price / same-site check: the owner knows
      better. They win over `different` and over the one-listing-per-site rule.
    - `different` pairs block an automatic merge of any two groups when one member of each is
      declared different, so a split listing cannot come back through a third listing.
    Pairs naming a listing that is not in `listings` (removed, other region) are ignored.

    Per type, listings are sorted by price and each one is only compared with those up to 10 %
    dearer (nobody further can match), so thousands of listings stay fast instead of comparing
    every pair."""
    rows = list(listings)
    # (row, source, price, size): numbers pulled out once so the hot loop below can reject
    # most pairs with plain arithmetic before calling is_duplicate.
    by_type: dict[str, list[tuple[Mapping[str, Any], str, float, float | None]]] = {}
    sources: dict[int, str] = {}
    for row in rows:
        sources[row["id"]] = row["source"]
        if row["type"] and row["price"]:
            by_type.setdefault(row["type"], []).append(
                (row, row["source"], row["price"], _size(row))
            )

    pairs: list[tuple[int, int]] = []
    for entries in by_type.values():
        entries.sort(key=lambda e: e[2])
        for i, (a, source_a, price_a, size_a) in enumerate(entries):
            limit = price_a * (1 + PRICE_TOLERANCE)
            for j in range(i + 1, len(entries)):
                b, source_b, price_b, size_b = entries[j]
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

    def add(x: int) -> None:
        if x not in parent:
            parent[x] = x
            members[x] = {x}
            member_sources[x] = {sources[x]}

    def union(root_a: int, root_b: int) -> None:
        parent[root_b] = root_a
        members[root_a] |= members.pop(root_b)
        member_sources[root_a] |= member_sources.pop(root_b)

    # Manual merges first: they are facts the automatic rules must build on, not compete with.
    for first, second in sorted((min(p), max(p)) for p in same):
        if first in sources and second in sources:
            add(first)
            add(second)
            root_a, root_b = find(first), find(second)
            if root_a != root_b:
                union(root_a, root_b)

    vetoed: dict[int, set[int]] = {}
    for first, second in different:
        vetoed.setdefault(first, set()).add(second)
        vetoed.setdefault(second, set()).add(first)

    def blocked(root_a: int, root_b: int) -> bool:
        """True when a member of one group is declared different from a member of the other."""
        small, large = sorted((members[root_a], members[root_b]), key=len)
        return any(other in large for x in small for other in vetoed.get(x, ()))

    for first, second in pairs:
        add(first)
        add(second)
        root_a, root_b = find(first), find(second)
        # Never let a chain A~B~C put two listings of one site in a group.
        if root_a == root_b or member_sources[root_a] & member_sources[root_b]:
            continue
        if blocked(root_a, root_b):
            continue
        union(root_a, root_b)

    return {x: min(members[find(x)]) for x in parent if len(members[find(x)]) > 1}
