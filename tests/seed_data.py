"""Synthetic listings shared by the API unit tests and the browser tests.

Not scraped data: invented values that cover every branch the UI cares about, including
hostile text (an XSS payload as title/address, a javascript: URL).
"""

import base64
import sqlite3
from pathlib import Path

from app.db import repo

XSS_TITLE = "<img src=x onerror=alert(1)>"
XSS_ADDRESS = "<script>alert(2)</script> Evil g. 1"
OLD = "2020-01-01T00:00:00Z"
# 1x1 transparent PNG, used as the fake thumbnail.
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def _values(source_id: str, **over: object) -> dict:
    base = {
        "source": "domoplius",
        "source_id": source_id,
        "url": f"https://domoplius.lt/skelbimai/{source_id}.html",
        "title": f"Listing {source_id}",
        "type": "apartment",
        "price": 100000,
        "area_m2": 50.0,
        "plot_ares": None,
        "rooms": 2,
        "address": "Palanga",
        "lat": 55.92,
        "lon": 21.06,
        "geo_precision": "exact",
        "thumbnail_path": None,
        "in_polygon": 1,
    }
    return {**base, **over}


def write_thumbnail(data_dir: Path, relative: str = "domoplius/apt.png") -> None:
    path = data_dir / "thumbnails" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(TINY_PNG)


def seed_listings(conn: sqlite3.Connection) -> dict[str, int]:
    """Insert the fixture set and return {name: listing id}. All rows are old (first_seen 2020)
    except 'fresh', so 'new since' tests have something to find."""
    ids: dict[str, int] = {}

    def add(name: str, **over: object) -> None:
        ids[name] = repo.insert_listing(conn, _values(name, **over))
        with conn:
            conn.execute("UPDATE listings SET first_seen = ? WHERE id = ?", (OLD, ids[name]))

    add("apt", price=150000, area_m2=55.0, rooms=3, thumbnail_path="domoplius/apt.png")
    # insert_listing wrote the 150000 row; add an OLDER 160000 row (lower id) so the history
    # reads 160000 -> 150000, i.e. a price drop.
    with conn:
        conn.execute(
            "INSERT INTO price_history (id, listing_id, price, seen_at) VALUES (?, ?, 160000, ?)",
            (0, ids["apt"], OLD),
        )
    add(
        "house",
        type="house",
        price=320000,
        area_m2=140.0,
        plot_ares=10.0,
        rooms=5,
        lat=55.94,
        lon=21.07,
        geo_precision="approx",
    )
    add(
        "land",
        type="land",
        price=80000,
        area_m2=None,
        plot_ares=12.0,
        rooms=None,
        lat=55.96,
        lon=21.08,
        geo_precision="geocoded",
    )
    add(
        "xss",
        title=XSS_TITLE,
        address=XSS_ADDRESS,
        url="javascript:alert(1)",
        price=99000,
        lat=55.93,
        lon=21.05,
    )
    add(
        "offsite",
        type="house",
        price=210000,
        url="https://evil.example/skelbimai/offsite.html",
        lat=55.91,
        lon=21.09,
    )
    add("removed", price=70000, lat=55.90, lon=21.04)
    with conn:
        conn.execute(
            "UPDATE listings SET removed_at = '2021-01-01T00:00:00Z' WHERE id = ?",
            (ids["removed"],),
        )
    add("outside", price=60000, lat=54.5, lon=25.0, in_polygon=0)
    add("nocoords", price=55000, lat=None, lon=None, in_polygon=None, geo_precision=None)
    # Added "now", so it is the only listing newer than any plausible last-visit timestamp.
    ids["fresh"] = repo.insert_listing(conn, _values("fresh", price=120000, lat=55.95, lon=21.06))
    return ids
