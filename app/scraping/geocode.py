"""Location resolution: embedded coordinates -> Nominatim (cached) -> settlement centroid.

geo_precision values: 'exact' (the site gave coordinates), 'geocoded' (Nominatim found the
address), 'approx' (only the settlement is known; marker sits at its centre).
"""

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

import httpx

from app.core.geo import point_in_polygon, validate_polygon
from app.core.regions import (
    REGIONS,
    default_polygon,
    geocode_box,
    in_any_box,
    names_district,
    region_of_text,
)
from app.scraping.base import RawListing

logger = logging.getLogger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "mapper-local/1.0"  # honest, and deliberately without personal contact data
MIN_INTERVAL_S = 1.0  # Nominatim usage policy: max 1 request per second

# Approximate settlement centres (lat, lon), used only when nothing better is known.
# Matched on a lowercase-ASCII word stem so Lithuanian declension ("Palangoje", "Šventojoje",
# "Kunigiškėse") still hits. Villages come before "palang" because village listings also say
# "Palanga" (the municipality), and the village is the more precise answer.
SETTLEMENT_CENTROIDS: tuple[tuple[str, tuple[float, float]], ...] = (
    ("sventoj", (56.0262, 21.0889)),  # Šventoji
    ("kunigisk", (55.9690, 21.0850)),  # Kunigiškės
    ("moncisk", (55.9640, 21.0620)),  # Monciškės
    ("nemirset", (55.9970, 21.0690)),  # Nemirseta
    ("buting", (56.0640, 21.0630)),  # Būtingė
    ("palang", (55.9175, 21.0686)),  # Palanga
    # Curonian Spit settlements (Neringa)
    ("juodkrant", (55.5560, 21.1090)),  # Juodkrantė
    ("preil", (55.3850, 21.0600)),  # Preila
    ("pervalk", (55.3530, 21.0570)),  # Pervalka
    ("nida", (55.3040, 21.0050)),  # Nida
)
# A Nominatim hit must lie in the listing's region (its polygon bounds plus a margin; any region
# when the listing has none yet): otherwise it is a namesake street elsewhere in Lithuania.
_ASCII = str.maketrans("ąčęėįšųūžĄČĘĖĮŠŲŪŽ", "aceeisuuzACEEISUUZ")


def settlement_centroid(*texts: str | None) -> tuple[float, float] | None:
    """Centre of the first known settlement mentioned in the texts, else the centre of the
    region (city) they name. An ADDRESS (the first text) naming the district of Kaunas/Vilnius
    ("Garliava, Kauno r.") gets no centre: the city centre would pass a district ad off as a city
    one. The other texts (titles) are not judged for it: "Namas Kauno r." in a title says little
    about where the house stands."""
    haystack = " ".join(t for t in texts if t).translate(_ASCII).lower()
    for stem, point in SETTLEMENT_CENTROIDS:
        if stem in haystack:
            return point
    named = region_of_text(*texts)
    if named is not None and not names_district(texts[0] if texts else None):
        return REGIONS[named].lat, REGIONS[named].lon
    return None


class Throttle:
    """Keeps calls at least MIN_INTERVAL_S apart. Nominatim's policy is per client, not per
    object, so the app has ONE of these (PROCESS_THROTTLE) shared by the scrape run's geocoder
    and by the API's address lookups."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._last_request: float | None = None
        self._lock = threading.Lock()

    def wait(self) -> None:
        """Block until a request may be sent, and count it as sent."""
        with self._lock:
            if self._last_request is not None:
                wait = MIN_INTERVAL_S - (self._clock() - self._last_request)
                if wait > 0:
                    self._sleep(wait)
            self._last_request = self._clock()


PROCESS_THROTTLE = Throttle()


class Geocoder:
    """Resolves RawListings to coordinates. Holds the HTTP client; requests go through the
    process-wide throttle unless a test passes its own clock/sleep."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        client: httpx.Client | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.conn = conn
        self.client = client or httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=20)
        if clock is None and sleep is None:
            self._throttle = PROCESS_THROTTLE
        else:
            self._throttle = Throttle(clock or time.monotonic, sleep or time.sleep)
        self._rate_limited = False  # set by an HTTP 429: no more Nominatim calls this run

    def resolve(self, listing: RawListing) -> tuple[float, float, str] | None:
        """(lat, lon, precision) or None when nothing is known."""
        if listing.lat is not None and listing.lon is not None:
            return listing.lat, listing.lon, "exact"
        if listing.address:
            hit = self._nominatim(listing.address, listing.region)
            if hit is not None:
                return hit[0], hit[1], "geocoded"
        centroid = settlement_centroid(listing.address, listing.title)
        if centroid is not None:
            return centroid[0], centroid[1], "approx"
        return None

    def _nominatim(self, query: str, region: str | None = None) -> tuple[float, float] | None:
        key = query.strip().lower()
        row = self.conn.execute(
            "SELECT lat, lon FROM geocode_cache WHERE query = ?", (key,)
        ).fetchone()
        if row is not None:  # a cached miss has NULL lat/lon and must not be retried
            return None if row["lat"] is None else (row["lat"], row["lon"])
        if self._rate_limited:
            return None
        try:
            point = self._request(query, region)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                self._rate_limited = True
                logger.warning("nominatim rate limited, using centroids for the rest of the run")
            else:
                logger.warning(
                    "nominatim failed query=%r status=%s", query, exc.response.status_code
                )
            return None
        except httpx.HTTPError as exc:
            # Transient failure: do not cache, so the next run tries again.
            logger.warning("nominatim failed query=%r error=%s", query, type(exc).__name__)
            return None
        except (ValueError, KeyError, TypeError) as exc:
            # Bad JSON or unexpected shape: not a real "no result", so do not cache it either.
            logger.warning("nominatim bad response query=%r error=%s", query, type(exc).__name__)
            return None
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO geocode_cache (query, lat, lon, created_at)"
                " VALUES (?, ?, ?, ?)",
                (
                    key,
                    point[0] if point else None,
                    point[1] if point else None,
                    datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                ),
            )
        return point

    def _request(self, query: str, region: str | None = None) -> tuple[float, float] | None:
        self._throttle.wait()
        response = self.client.get(
            NOMINATIM_URL,
            params={"q": query, "format": "jsonv2", "countrycodes": "lt", "limit": 1},
        )
        response.raise_for_status()
        results = response.json()
        if not results:
            return None
        lat, lon = float(results[0]["lat"]), float(results[0]["lon"])
        if region in REGIONS:
            lat_min, lat_max, lon_min, lon_max = geocode_box(region)
            inside = lat_min <= lat <= lat_max and lon_min <= lon <= lon_max
        else:
            inside = in_any_box(lat, lon)
        if inside and names_district(query):
            # The box of Kaunas/Vilnius reaches neighbouring towns (Jonava, Trakai): a district
            # address must land in the seed polygon (city + district) itself.
            target = region if region in REGIONS else region_of_text(query)
            if target is not None and REGIONS[target].district_town:
                ring = validate_polygon(default_polygon(target))
                inside = point_in_polygon(lon, lat, ring)
        if not inside:
            logger.info("nominatim hit outside region ignored region=%s query=%r", region, query)
            return None
        return lat, lon

    def close(self) -> None:
        self.client.close()


def lookup(
    conn: sqlite3.Connection,
    query: str,
    region: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[float, float] | None:
    """One address lookup for the API (the "Fix location" preview): the same cache, region-box
    check and process-wide rate limit as a scrape run. None = not found or Nominatim unavailable.
    The caller passes its own short-lived `conn`; a `client` made here is closed again."""
    geocoder = Geocoder(conn, client=client)
    try:
        return geocoder._nominatim(query, region)  # noqa: SLF001 - same module
    finally:
        if client is None:
            geocoder.close()
