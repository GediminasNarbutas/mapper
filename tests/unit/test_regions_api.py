"""Regions API: list, selected/active, per-region areas, listings and runs filtered by region."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.regions import REGION_KEYS, default_polygon
from app.db import repo
from tests.seed_data import _values

SAME_ORIGIN = {"Origin": "http://testserver"}
PALANGA_SEED = json.loads(Path("seed/default_area.geojson").read_text(encoding="utf-8"))
EDITED_KAUNAS = {
    "type": "Polygon",
    "coordinates": [[[23.9, 54.88], [23.95, 54.88], [23.92, 54.92], [23.9, 54.88]]],
}


def regions(client: TestClient, auth) -> dict[str, dict]:
    body = client.get("/api/regions", auth=auth).json()
    assert [r["key"] for r in body] == list(REGION_KEYS)
    return {r["key"]: r for r in body}


def select(client: TestClient, auth, key: str):
    return client.put("/api/regions/selected", json={"region": key}, auth=auth, headers=SAME_ORIGIN)


def test_list_regions_defaults(fresh_client, auth) -> None:
    client = fresh_client
    by_key = regions(client, auth)
    # A new install starts on Kaunas: active, selected, with its seed stored at startup.
    assert by_key["kaunas"]["active"] is True and by_key["kaunas"]["selected"] is True
    assert by_key["kaunas"]["has_area"] is True
    assert by_key["palanga"]["active"] is False and by_key["palanga"]["has_area"] is False
    assert by_key["kaunas"]["name"] == "Kaunas" and by_key["klaipeda"]["name"] == "Klaipėda"
    assert 54.5 < by_key["kaunas"]["lat"] < 55.2 and by_key["kaunas"]["zoom"] >= 9
    assert client.get("/api/regions/selected", auth=auth).json()["region"] == "kaunas"


def test_first_selection_activates_and_returns_default_area(client, auth) -> None:
    body = select(client, auth, "kaunas").json()
    assert body["region"] == "kaunas" and body["newly_activated"] is True and body["active"]
    assert body["area"]["geojson"] == default_polygon("kaunas")
    again = select(client, auth, "kaunas").json()
    assert again["newly_activated"] is False
    by_key = regions(client, auth)
    assert (
        by_key["kaunas"]["active"] and by_key["kaunas"]["has_area"] and by_key["kaunas"]["selected"]
    )
    assert not by_key["palanga"]["selected"]


def test_selected_region_is_remembered_by_the_server(settings, auth) -> None:
    from app.main import create_app

    with TestClient(create_app(settings), client=("127.0.0.1", 1)) as c:
        select(c, auth, "vilnius")
    with TestClient(create_app(settings), client=("127.0.0.1", 1)) as c:
        assert c.get("/api/regions/selected", auth=auth).json()["region"] == "vilnius"


@pytest.mark.parametrize("bad", ["mars", "", "KAUNAS", "../x", 5, None])
def test_selecting_an_unknown_region_is_422(client, auth, bad) -> None:
    assert select(client, auth, bad).status_code == 422


def test_select_rejects_extra_fields(client, auth) -> None:
    r = client.put(
        "/api/regions/selected",
        json={"region": "kaunas", "x": 1},
        auth=auth,
        headers=SAME_ORIGIN,
    )
    assert r.status_code == 422


def test_active_switch_and_last_active_is_409(client, auth) -> None:
    def put(key: str, active):
        return client.put(
            f"/api/regions/{key}/active", json={"active": active}, auth=auth, headers=SAME_ORIGIN
        )

    # Palanga is the only active region: it cannot be switched off.
    assert put("palanga", False).status_code == 409
    assert put("siauliai", True).json() == {"region": "siauliai", "active": True}
    assert regions(client, auth)["siauliai"]["active"] is True
    assert put("palanga", False).status_code == 200  # now another one stays active
    assert regions(client, auth)["palanga"]["active"] is False
    assert put("siauliai", False).status_code == 409
    assert put("nowhere", True).status_code == 404
    assert put("palanga", "yes").status_code == 422


def test_switching_off_then_reselecting_does_not_reactivate(client, auth) -> None:
    select(client, auth, "kaunas")  # activates
    client.put("/api/regions/kaunas/active", json={"active": False}, auth=auth, headers=SAME_ORIGIN)
    body = select(client, auth, "kaunas").json()
    assert body["newly_activated"] is False and body["active"] is False


def test_areas_are_per_region_with_isolated_history_and_default(client, auth) -> None:
    kaunas_seed = client.get("/api/area?region=kaunas", auth=auth).json()
    assert kaunas_seed["geojson"] == default_polygon("kaunas")
    saved = client.put(
        "/api/area?region=kaunas", json=EDITED_KAUNAS, auth=auth, headers=SAME_ORIGIN
    ).json()
    assert saved["geojson"]["coordinates"][0][0] == [23.9, 54.88]

    kaunas_history = client.get("/api/area/history?region=kaunas", auth=auth).json()
    assert [h["is_default"] for h in kaunas_history] == [True, False]  # seed kept as version 1
    # Palanga is untouched: seed only, still the default.
    assert client.get("/api/area?region=palanga", auth=auth).json()["geojson"] == PALANGA_SEED
    assert len(client.get("/api/area/history?region=palanga", auth=auth).json()) == 1

    # Revert inside the region works, reverting a version of another region is a 404.
    old_id = kaunas_history[1]["id"]
    reverted = client.post(
        f"/api/area/revert/{old_id}?region=kaunas", auth=auth, headers=SAME_ORIGIN
    )
    assert reverted.json()["geojson"] == default_polygon("kaunas")
    cross = client.post(f"/api/area/revert/{old_id}?region=vilnius", auth=auth, headers=SAME_ORIGIN)
    assert cross.status_code == 404
    # Exactly one default per region in the DB.
    conn = client.app.state.db
    defaults = conn.execute(
        "SELECT region, COUNT(*) FROM areas WHERE is_default = 1 GROUP BY region ORDER BY region"
    ).fetchall()
    assert [(r[0], r[1]) for r in defaults] == [("kaunas", 1), ("palanga", 1)]


def test_area_defaults_to_the_selected_region(client, auth) -> None:
    select(client, auth, "klaipeda")
    assert client.get("/api/area", auth=auth).json()["geojson"] == default_polygon("klaipeda")
    assert len(client.get("/api/area/history", auth=auth).json()) == 1


def test_area_unknown_region_is_422(client, auth) -> None:
    assert client.get("/api/area?region=mars", auth=auth).status_code == 422
    assert client.get("/api/area/history?region=mars", auth=auth).status_code == 422
    put = client.put("/api/area?region=mars", json=EDITED_KAUNAS, auth=auth, headers=SAME_ORIGIN)
    assert put.status_code == 422


def test_saving_an_area_only_recomputes_that_regions_listings(client, auth) -> None:
    conn = client.app.state.db
    repo.ensure_seed_area(conn, "kaunas")
    inside_kaunas = repo.insert_listing(
        conn, _values("k1", region="kaunas", lat=54.90, lon=23.99, in_polygon=1)
    )
    palanga = repo.insert_listing(conn, _values("p1", lat=55.95, lon=21.06, in_polygon=1))
    client.put("/api/area?region=kaunas", json=EDITED_KAUNAS, auth=auth, headers=SAME_ORIGIN)
    rows = {r["id"]: r["in_polygon"] for r in conn.execute("SELECT id, in_polygon FROM listings")}
    assert rows[inside_kaunas] == 0  # (23.99, 54.90) is outside the small edited triangle
    assert rows[palanga] == 1  # another region's listing is not recomputed


def test_listings_are_filtered_by_region(client, auth) -> None:
    conn = client.app.state.db
    repo.ensure_seed_area(conn, "kaunas")
    repo.insert_listing(conn, _values("pal"))
    repo.insert_listing(
        conn, _values("kau", region="kaunas", lat=54.90, lon=23.92, address="Kaunas")
    )
    repo.insert_listing(conn, _values("none", region=None, lat=54.90, lon=23.92))

    def titles(query: str) -> set[str]:
        rows = client.get(f"/api/listings{query}", auth=auth).json()
        return {r["title"] for r in rows}

    assert titles("") == {"Listing pal"}  # default = selected region = palanga
    assert titles("?region=kaunas") == {"Listing kau"}  # region-less rows never show
    select(client, auth, "kaunas")
    assert titles("") == {"Listing kau"}
    assert titles("?region=palanga") == {"Listing pal"}
    assert client.get("/api/listings?region=mars", auth=auth).status_code == 422
    row = client.get("/api/listings?region=kaunas", auth=auth).json()[0]
    assert row["region"] == "kaunas"


def test_region_listing_count_in_list(client, auth) -> None:
    conn = client.app.state.db
    repo.insert_listing(conn, _values("pal"))
    assert regions(client, auth)["palanga"]["listing_count"] == 1
    assert regions(client, auth)["kaunas"]["listing_count"] == 0


def test_runs_latest_includes_region_and_filters(client, auth) -> None:
    conn = client.app.state.db
    run = repo.create_run(conn, "manual")
    for source, region in (("domoplius", "palanga"), ("domoplius", "kaunas"), ("ntpulsas", None)):
        rs = repo.create_run_source(conn, run, source, region)
        repo.finish_run_source(
            conn, rs, status="ok", found=1, new_count=0, updated=0, price_changed=0, removed=0,
            error=None,
        )  # fmt: skip
    repo.finish_run(conn, run, "ok")
    everything = client.get("/api/runs/latest", auth=auth).json()["sources"]
    assert [(s["source"], s["region"]) for s in everything] == [
        ("domoplius", "palanga"), ("domoplius", "kaunas"), ("ntpulsas", None),
    ]  # fmt: skip
    kaunas = client.get("/api/runs/latest?region=kaunas", auth=auth).json()["sources"]
    assert [(s["source"], s["region"]) for s in kaunas] == [("domoplius", "kaunas")]
    palanga = client.get("/api/runs/latest?region=palanga", auth=auth).json()["sources"]
    assert {s["source"] for s in palanga} == {"domoplius", "ntpulsas"}  # agnostic row shows
    assert client.get("/api/runs/latest?region=siauliai", auth=auth).status_code == 404
    assert client.get("/api/runs/latest?region=mars", auth=auth).status_code == 422


def test_start_run_for_one_region(client, auth, monkeypatch) -> None:
    started: list = []
    monkeypatch.setattr(
        "app.api.runs.runner.start_background",
        lambda settings, trigger, regions=None, sources=None: started.append(regions) or True,
    )
    assert client.post("/api/runs", auth=auth, headers=SAME_ORIGIN).status_code == 202
    assert (
        client.post("/api/runs?region=palanga", auth=auth, headers=SAME_ORIGIN).status_code == 202
    )
    # A region that is not active may be scraped one-off; unknown -> 422.
    assert client.post("/api/runs?region=kaunas", auth=auth, headers=SAME_ORIGIN).status_code == 202
    assert started == [None, ["palanga"], ["kaunas"]]
    assert client.post("/api/runs?region=mars", auth=auth, headers=SAME_ORIGIN).status_code == 422


def test_broken_seed_is_a_500_without_side_effects(client, auth, monkeypatch) -> None:
    def broken(key: str):
        raise ValueError("bad seed")

    monkeypatch.setattr("app.core.regions.default_polygon", broken)
    response = select(client, auth, "kaunas")
    assert response.status_code == 500 and "seed" in response.json()["detail"].lower()
    monkeypatch.undo()
    by_key = regions(client, auth)
    assert not by_key["kaunas"]["active"] and not by_key["kaunas"]["has_area"]
    assert by_key["palanga"]["selected"]  # selection did not move


def test_all_seed_files_are_validated_at_startup(settings, monkeypatch) -> None:
    from app.core import regions as core_regions
    from app.main import create_app

    real = core_regions.default_polygon

    def broken(key: str):
        if key == "vilnius":
            raise FileNotFoundError("vilnius.geojson")
        return real(key)

    monkeypatch.setattr(core_regions, "default_polygon", broken)
    with pytest.raises(RuntimeError, match="vilnius"):
        with TestClient(create_app(settings)):
            pass
