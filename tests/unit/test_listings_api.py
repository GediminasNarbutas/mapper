import pytest
from fastapi.testclient import TestClient

from app.api.listings import safe_url, thumbnail_url
from app.db import repo
from app.db.connection import connect
from app.settings import Settings
from tests.seed_data import XSS_TITLE, seed_listings, write_thumbnail

# Names of the seed rows that are inside the area and not removed.
VISIBLE = {"apt", "house", "land", "xss", "offsite", "fresh"}


@pytest.fixture
def ids(client: TestClient, settings: Settings) -> dict[str, int]:
    """Seed through a second connection (WAL allows it) while the app is running."""
    conn = connect(settings.db_path)
    try:
        seeded = seed_listings(conn)
    finally:
        conn.close()
    write_thumbnail(settings.data_dir)
    return seeded


def get(client: TestClient, auth: tuple[str, str], **params: object) -> list[dict]:
    response = client.get("/api/listings", params=params, auth=auth)
    assert response.status_code == 200, response.text
    return response.json()


def names(rows: list[dict], ids: dict[str, int]) -> set[str]:
    by_id = {v: k for k, v in ids.items()}
    return {by_id[r["id"]] for r in rows}


def test_default_shows_only_in_polygon_and_not_removed(client, auth, ids) -> None:
    assert names(get(client, auth), ids) == VISIBLE


def test_response_shape(client, auth, ids) -> None:
    row = next(r for r in get(client, auth) if r["id"] == ids["apt"])
    assert set(row) == {
        "id", "source", "title", "type", "price", "previous_price", "price_dropped", "area_m2",
        "plot_ares", "rooms", "address", "lat", "lon", "geo_precision", "thumbnail_url", "url",
        "first_seen", "last_seen", "removed_at", "group_id",
    }  # fmt: skip


def test_price_range(client, auth, ids) -> None:
    rows = get(client, auth, price_min=100000, price_max=150000)
    assert names(rows, ids) == {"apt", "fresh"}


def test_type_is_repeatable(client, auth, ids) -> None:
    assert names(get(client, auth, type="land"), ids) == {"land"}
    assert names(get(client, auth, type=["land", "house"]), ids) == {"land", "house", "offsite"}


def test_area_and_plot_ranges(client, auth, ids) -> None:
    assert names(get(client, auth, area_min=100), ids) == {"house"}
    assert names(get(client, auth, area_max=54), ids) == {"xss", "offsite", "fresh"}
    assert names(get(client, auth, plot_min=11), ids) == {"land"}
    assert names(get(client, auth, plot_max=10), ids) == {"house"}


def test_source_filter(client, auth, ids) -> None:
    assert names(get(client, auth, source="domoplius"), ids) == VISIBLE
    assert get(client, auth, source="nothing") == []


def test_removed_hidden_unless_asked(client, auth, ids) -> None:
    assert names(get(client, auth, status="removed"), ids) == {"removed"}
    assert names(get(client, auth, include_removed="true"), ids) == VISIBLE | {"removed"}


def test_status_new_uses_since(client, auth, ids) -> None:
    rows = get(client, auth, status="new", since="2024-01-01T00:00:00.000Z")
    assert names(rows, ids) == {"fresh"}
    # since is also a plain filter
    assert names(get(client, auth, since="2019-01-01T00:00:00Z"), ids) == VISIBLE


def test_status_price_dropped_and_previous_price(client, auth, ids) -> None:
    rows = get(client, auth, status="price_dropped")
    assert names(rows, ids) == {"apt"}
    assert rows[0]["previous_price"] == 160000 and rows[0]["price_dropped"] is True
    plain = next(r for r in get(client, auth) if r["id"] == ids["house"])
    assert plain["previous_price"] is None and plain["price_dropped"] is False


def test_price_increase_is_not_a_drop(client, auth, ids, settings) -> None:
    conn = connect(settings.db_path)
    try:
        row = dict(repo.get_listing(conn, "domoplius", "house"))
        repo.update_listing(conn, ids["house"], {**row, "price": 400000}, new_price=400000)
    finally:
        conn.close()
    house = next(r for r in get(client, auth) if r["id"] == ids["house"])
    assert house["previous_price"] == 320000 and house["price_dropped"] is False
    assert ids["house"] not in {r["id"] for r in get(client, auth, status="price_dropped")}


@pytest.mark.parametrize(
    "params",
    [
        {"price_min": -1},
        {"price_min": "abc"},
        {"price_min": 10, "price_max": 5},
        {"area_min": "nan"},
        {"area_max": "inf"},
        {"type": "castle"},
        {"status": "weird"},
        {"status": "new"},  # needs since
        {"since": "yesterday"},
        {"limit": 0},
        {"limit": 10**6},
    ],
)
def test_bad_input_is_422(client, auth, ids, params) -> None:
    assert client.get("/api/listings", params=params, auth=auth).status_code == 422


def test_sql_injection_attempt_is_just_a_value(client, auth, ids) -> None:
    assert get(client, auth, source="x' OR '1'='1") == []


def test_url_sanitization(client, auth, ids) -> None:
    by_id = {r["id"]: r for r in get(client, auth)}
    assert by_id[ids["apt"]]["url"] == "https://domoplius.lt/skelbimai/apt.html"
    assert by_id[ids["xss"]]["url"] is None  # javascript:
    assert by_id[ids["offsite"]]["url"] is None  # https, wrong host


@pytest.mark.parametrize(
    ("source", "url", "ok"),
    [
        ("domoplius", "https://domoplius.lt/a", True),
        ("domoplius", "https://www.domoplius.lt/a", True),
        ("domoplius", "http://domoplius.lt/a", False),
        ("domoplius", "https://domoplius.lt.evil.com/a", False),
        ("domoplius", "https://evildomoplius.lt/a", False),
        ("domoplius", "https://evil.com/?https://domoplius.lt/", False),
        ("domoplius", "//domoplius.lt/a", False),
        ("domoplius", "data:text/html,x", False),
        ("domoplius", None, False),
        ("unknown-source", "https://domoplius.lt/a", False),
    ],
)
def test_safe_url(source: str, url: str | None, ok: bool) -> None:
    assert safe_url(source, url) == (url if ok else None)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("domoplius/1.webp", "/thumbs/domoplius/1.webp"),
        (None, None),
        ("", None),
        ("../mapper.db", None),
        ("a/../../b", None),
        ("/etc/passwd", None),
        ("a\\b", None),
    ],
)
def test_thumbnail_url(path: str | None, expected: str | None) -> None:
    assert thumbnail_url(path) == expected


def test_thumbnail_url_in_listing(client, auth, ids) -> None:
    by_id = {r["id"]: r for r in get(client, auth)}
    assert by_id[ids["apt"]]["thumbnail_url"] == "/thumbs/domoplius/apt.png"
    assert by_id[ids["house"]]["thumbnail_url"] is None


def test_xss_title_is_returned_verbatim_as_json(client, auth, ids) -> None:
    # The API does not (and must not try to) escape; the frontend renders with textContent.
    by_id = {r["id"]: r for r in get(client, auth)}
    assert by_id[ids["xss"]]["title"] == XSS_TITLE


def test_detail_has_history_and_group(client, auth, ids) -> None:
    body = client.get(f"/api/listings/{ids['apt']}", auth=auth).json()
    assert [h["price"] for h in body["price_history"]] == [160000, 150000]
    assert body["price_dropped"] is True
    assert [g["id"] for g in body["group"]] == [ids["apt"]]  # ungrouped: just itself


def test_detail_group_lists_siblings(client, auth, ids, settings) -> None:
    conn = connect(settings.db_path)
    try:
        with conn:
            conn.execute(
                "UPDATE listings SET group_id = 7 WHERE id IN (?, ?)", (ids["apt"], ids["house"])
            )
    finally:
        conn.close()
    body = client.get(f"/api/listings/{ids['apt']}", auth=auth).json()
    assert {g["id"] for g in body["group"]} == {ids["apt"], ids["house"]}


def test_detail_unknown_is_404_and_bad_id_422(client, auth, ids) -> None:
    assert client.get("/api/listings/999999", auth=auth).status_code == 404
    assert client.get("/api/listings/0", auth=auth).status_code == 422
    assert client.get("/api/listings/abc", auth=auth).status_code == 422
    assert client.get(f"/api/listings/{2**70}", auth=auth).status_code == 422


def test_sources_endpoint(client, auth) -> None:
    body = client.get("/api/sources", auth=auth).json()
    assert {"name": "domoplius", "domain": "domoplius.lt", "enabled": True} in body


def test_listing_routes_need_auth(client, ids) -> None:
    for path in ("/api/listings", f"/api/listings/{ids['apt']}", "/api/sources"):
        assert client.get(path).status_code == 401


def test_thumbs_serves_image_with_auth_only(client, auth, ids) -> None:
    assert client.get("/thumbs/domoplius/apt.png").status_code == 401
    response = client.get("/thumbs/domoplius/apt.png", auth=auth)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(
    "path",
    [
        "/thumbs/../mapper.db",
        "/thumbs/%2e%2e/mapper.db",
        "/thumbs/..%2fmapper.db",
        "/thumbs/domoplius/../../mapper.db",
        "/thumbs/%2e%2e%2f%2e%2e%2fmapper.db",
        "/thumbs//etc/passwd",
        "/thumbs/..\\mapper.db",
    ],
)
def test_thumbs_rejects_path_traversal(client, auth, ids, settings, path: str) -> None:
    assert (settings.data_dir / "mapper.db").is_file()  # the target really exists
    response = client.get(path, auth=auth)
    assert response.status_code in (400, 404)
    assert b"SQLite" not in response.content


def test_missing_thumbnail_is_404(client, auth) -> None:
    assert client.get("/thumbs/domoplius/none.webp", auth=auth).status_code == 404
