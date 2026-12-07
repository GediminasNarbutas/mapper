import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.regions import default_polygon
from app.main import create_app
from app.settings import Settings

SEED = json.loads(Path("seed/default_area.geojson").read_text(encoding="utf-8"))
# TestClient sends "Host: testserver", so a browser-like Origin must match that.
SAME_ORIGIN = {"Origin": "http://testserver"}

EDITED = {
    "type": "Polygon",
    "coordinates": [[[21.0, 55.9], [21.1, 55.9], [21.05, 56.0], [21.0, 55.9]]],
}


def test_seed_is_loaded_on_first_start(fresh_client: TestClient, auth: tuple[str, str]) -> None:
    client = fresh_client  # a new install starts on Kaunas, so the first area is its seed
    body = client.get("/api/area", auth=auth).json()
    assert body["geojson"] == default_polygon("kaunas")
    assert len(client.get("/api/area/history", auth=auth).json()) == 1


def test_seed_is_not_reloaded_on_restart(settings: Settings, auth: tuple[str, str]) -> None:
    for _ in range(2):
        with TestClient(create_app(settings), client=("127.0.0.1", 1)) as c:
            assert len(c.get("/api/area/history", auth=auth).json()) == 1


def test_put_valid_creates_new_default(client: TestClient, auth: tuple[str, str]) -> None:
    first_id = client.get("/api/area", auth=auth).json()["id"]
    response = client.put("/api/area", json=EDITED, auth=auth, headers=SAME_ORIGIN)
    assert response.status_code == 200
    assert response.json()["id"] != first_id
    assert client.get("/api/area", auth=auth).json()["geojson"] == EDITED
    history = client.get("/api/area/history", auth=auth).json()
    assert [h["is_default"] for h in history] == [True, False]
    assert history[0]["vertex_count"] == 3 and history[1]["vertex_count"] == 10


def test_put_open_ring_is_stored_closed(client: TestClient, auth: tuple[str, str]) -> None:
    open_ring = {"type": "Polygon", "coordinates": [EDITED["coordinates"][0][:-1]]}
    saved = client.put("/api/area", json=open_ring, auth=auth, headers=SAME_ORIGIN).json()
    assert saved["geojson"] == EDITED


def test_put_invalid_is_rejected_and_default_unchanged(
    client: TestClient, auth: tuple[str, str]
) -> None:
    before = client.get("/api/area", auth=auth).json()
    bad = {"type": "Polygon", "coordinates": [[[21.0, 55.9], [40.0, 55.9], [21.05, 56.0]]]}
    response = client.put("/api/area", json=bad, auth=auth, headers=SAME_ORIGIN)
    assert response.status_code == 422
    assert "outside Lithuania" in response.json()["detail"]
    assert client.get("/api/area", auth=auth).json() == before
    assert len(client.get("/api/area/history", auth=auth).json()) == 1


def test_put_garbage_body_is_rejected(client: TestClient, auth: tuple[str, str]) -> None:
    response = client.put("/api/area", json=[1, 2], auth=auth, headers=SAME_ORIGIN)
    assert response.status_code == 422
    response = client.put("/api/area", content=b"{not json", auth=auth, headers=SAME_ORIGIN)
    assert response.status_code == 422


def test_revert_makes_old_version_default(client: TestClient, auth: tuple[str, str]) -> None:
    seed_id = client.get("/api/area", auth=auth).json()["id"]
    client.put("/api/area", json=EDITED, auth=auth, headers=SAME_ORIGIN)
    response = client.post(f"/api/area/revert/{seed_id}", auth=auth, headers=SAME_ORIGIN)
    assert response.status_code == 200
    assert response.json()["geojson"] == SEED
    assert client.get("/api/area", auth=auth).json()["geojson"] == SEED
    history = client.get("/api/area/history", auth=auth).json()
    assert len(history) == 3  # revert appends a copy; history is never rewritten
    assert sum(h["is_default"] for h in history) == 1


def test_revert_unknown_id_is_404(client: TestClient, auth: tuple[str, str]) -> None:
    response = client.post("/api/area/revert/9999", auth=auth, headers=SAME_ORIGIN)
    assert response.status_code == 404


def test_put_requires_same_origin(client: TestClient, auth: tuple[str, str]) -> None:
    assert client.put("/api/area", json=EDITED, auth=auth).status_code == 403
    evil = {"Origin": "http://evil.example"}
    assert client.put("/api/area", json=EDITED, auth=auth, headers=evil).status_code == 403
    assert client.put("/api/area", json=EDITED, auth=auth, headers=SAME_ORIGIN).status_code == 200


def test_area_and_static_require_auth(client: TestClient) -> None:
    assert client.get("/api/area").status_code == 401
    assert client.get("/static/js/area.js").status_code == 401


def test_static_assets_are_served(client: TestClient, auth: tuple[str, str]) -> None:
    response = client.get("/static/vendor/leaflet-1.9.4/leaflet.js", auth=auth)
    assert response.status_code == 200
    assert client.get("/", auth=auth).status_code == 200


def test_edited_polygon_survives_restart(settings: Settings, auth: tuple[str, str]) -> None:
    with TestClient(create_app(settings), client=("127.0.0.1", 1)) as c:
        c.put("/api/area", json=EDITED, auth=auth, headers=SAME_ORIGIN)
    with TestClient(create_app(settings), client=("127.0.0.1", 1)) as c:
        assert c.get("/api/area", auth=auth).json()["geojson"] == EDITED


def test_huge_integer_coordinate_is_422_not_500(client: TestClient, auth: tuple[str, str]) -> None:
    body = '{"type":"Polygon","coordinates":[[[' + "9" * 400 + ",55.9],[21.1,55.9],[21.1,56.0]]]}"
    r = client.put(
        "/api/area",
        content=body,
        auth=auth,
        headers={**SAME_ORIGIN, "Content-Type": "application/json"},
    )
    assert r.status_code == 422


def test_revert_id_beyond_sqlite_range_is_rejected(
    client: TestClient, auth: tuple[str, str]
) -> None:
    r = client.post("/api/area/revert/99999999999999999999", auth=auth, headers=SAME_ORIGIN)
    assert r.status_code == 422


def test_concurrent_saves_leave_exactly_one_default(
    client: TestClient, auth: tuple[str, str]
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    def save(i: int) -> int:
        ring = [[21.05, 55.90], [21.08 + i * 1e-4, 55.90], [21.08, 55.95], [21.05, 55.90]]
        geo = {"type": "Polygon", "coordinates": [ring]}
        return client.put("/api/area", json=geo, auth=auth, headers=SAME_ORIGIN).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert set(pool.map(save, range(16))) == {200}
    history = client.get("/api/area/history", auth=auth).json()
    assert sum(1 for h in history if h["is_default"]) == 1


# ---- "Reset area to default": the region's bundled polygon becomes a new version ----------------


def test_reset_replaces_an_edited_area_with_the_seed_as_a_new_version(
    client: TestClient, auth: tuple[str, str]
) -> None:
    client.put("/api/area", json=EDITED, auth=auth, headers=SAME_ORIGIN)
    response = client.post("/api/area/reset", auth=auth, headers=SAME_ORIGIN)
    assert response.status_code == 200
    assert response.json()["geojson"] == SEED
    assert client.get("/api/area", auth=auth).json()["geojson"] == SEED
    history = client.get("/api/area/history", auth=auth).json()
    assert len(history) == 3  # seed, edit, reset: history is never rewritten
    assert [h["is_default"] for h in history] == [True, False, False]


def test_reset_is_per_region_and_leaves_other_regions_alone(
    client: TestClient, auth: tuple[str, str]
) -> None:
    client.put("/api/area?region=kaunas", json=EDITED, auth=auth, headers=SAME_ORIGIN)
    client.put("/api/area?region=vilnius", json=EDITED, auth=auth, headers=SAME_ORIGIN)
    reset = client.post("/api/area/reset?region=kaunas", auth=auth, headers=SAME_ORIGIN)
    assert reset.status_code == 200
    kaunas = default_polygon("kaunas")
    assert reset.json()["geojson"] == kaunas
    assert len(kaunas["coordinates"][0]) - 1 <= 60  # the district-sized seed, not the old city one
    assert client.get("/api/area?region=vilnius", auth=auth).json()["geojson"] == EDITED
    assert len(client.get("/api/area/history?region=kaunas", auth=auth).json()) == 3


def test_reset_of_a_region_never_opened_keeps_the_seed_as_version_one(
    client: TestClient, auth: tuple[str, str]
) -> None:
    client.post("/api/area/reset?region=siauliai", auth=auth, headers=SAME_ORIGIN)
    history = client.get("/api/area/history?region=siauliai", auth=auth).json()
    assert len(history) == 2 and history[0]["is_default"] and not history[1]["is_default"]


def test_reset_needs_auth_same_origin_and_a_known_region(
    client: TestClient, auth: tuple[str, str]
) -> None:
    assert client.post("/api/area/reset").status_code == 401
    assert client.post("/api/area/reset", auth=auth).status_code == 403  # no Origin header
    evil = {"Origin": "http://evil.example"}
    assert client.post("/api/area/reset", auth=auth, headers=evil).status_code == 403
    unknown = client.post("/api/area/reset?region=mars", auth=auth, headers=SAME_ORIGIN)
    assert unknown.status_code == 422
    assert len(client.get("/api/area/history", auth=auth).json()) == 1  # nothing was saved
