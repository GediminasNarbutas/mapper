"""Manual listing location: POST /api/geocode (preview) and PUT/DELETE /api/listings/{id}/location.
A manual position applies to the whole duplicate group, survives scrape runs (regroup, update),
is inherited by members that join later and can be reset to the scraped one. Nominatim is
always stubbed."""

import pytest
from fastapi.testclient import TestClient

from app.db import repo
from app.db.connection import connect
from app.scraping import geocode
from app.settings import Settings
from tests.seed_data import _values

SAME_ORIGIN = {"Origin": "http://testserver"}
EVIL_ORIGIN = {"Origin": "http://evil.example"}
SCRAPED = (55.92, 21.06)  # where the scraper put every listing (inside the Palanga seed area)
MOVED = (55.93, 21.07)  # also inside
OUTSIDE = (55.95, 21.50)  # Lithuania, but outside the Palanga polygon
OTHER = {"source": "aruodas", "url": "https://www.aruodas.lt/c"}


@pytest.fixture
def db(settings: Settings, client: TestClient):
    conn = connect(settings.db_path)
    yield conn
    conn.close()


def add(db, name: str, **over) -> int:
    return repo.insert_listing(db, _values(name, **{"region": "palanga", **over}))


@pytest.fixture
def ids(db) -> dict[str, int]:
    """a + b: an automatic duplicate pair (two sites, same flat, same spot). solo: alone.
    kaunas: another region."""
    found = {
        "a": add(db, "a", price=200_000),
        "b": add(db, "b", price=201_000, **OTHER),
        "solo": add(db, "solo", price=900_000, type="house", lat=55.94, lon=21.05),
        "kaunas": add(db, "k", region="kaunas", lat=54.9, lon=23.9, in_polygon=None),
    }
    repo.recompute_groups(db)
    return found


def put(client, auth, listing_id, lat, lon, headers=SAME_ORIGIN, **extra):
    return client.put(
        f"/api/listings/{listing_id}/location",
        json={"lat": lat, "lon": lon, **extra},
        auth=auth,
        headers=headers,
    )


def delete(client, auth, listing_id, headers=SAME_ORIGIN):
    return client.delete(f"/api/listings/{listing_id}/location", auth=auth, headers=headers)


def row(db, listing_id: int):
    return db.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()


def position(db, listing_id: int) -> tuple[float, float]:
    r = row(db, listing_id)
    return (r["lat"], r["lon"])


# ---- PUT: set ----------------------------------------------------------------------------


def test_put_moves_the_listing_and_its_whole_group(client, auth, ids, db) -> None:
    response = put(client, auth, ids["a"], *MOVED, address="Vytauto g. 5, Palanga")
    assert response.status_code == 200
    body = response.json()
    assert body["ids"] == sorted([ids["a"], ids["b"]])
    assert body["in_area"] is True
    for name in ("a", "b"):
        r = row(db, ids[name])
        assert (r["lat"], r["lon"]) == MOVED
        assert r["geo_precision"] == "exact"
        assert r["location_manual_at"] is not None
        assert r["manual_address"] == "Vytauto g. 5, Palanga"
        assert (r["scraped_lat"], r["scraped_lon"]) == SCRAPED
        assert r["scraped_geo_precision"] == "exact"
    assert position(db, ids["solo"]) == (55.94, 21.05)  # untouched


def test_put_without_address_stores_none(client, auth, ids, db) -> None:
    assert put(client, auth, ids["solo"], *MOVED).status_code == 200
    assert row(db, ids["solo"])["manual_address"] is None


def test_second_put_keeps_the_original_scraped_snapshot(client, auth, ids, db) -> None:
    put(client, auth, ids["a"], *MOVED)
    put(client, auth, ids["a"], 55.91, 21.05)
    r = row(db, ids["a"])
    assert (r["lat"], r["lon"]) == (55.91, 21.05)
    assert (r["scraped_lat"], r["scraped_lon"]) == SCRAPED


def test_api_reports_manual_location(client, auth, ids) -> None:
    put(client, auth, ids["a"], *MOVED, address="Vytauto g. 5")
    rows = client.get("/api/listings", params={"group_by": "false"}, auth=auth).json()
    by_id = {r["id"]: r for r in rows}
    assert by_id[ids["a"]]["geo_precision"] == "manual"
    assert by_id[ids["a"]]["location_manual"] is True
    assert by_id[ids["a"]]["manual_address"] == "Vytauto g. 5"
    assert by_id[ids["solo"]]["location_manual"] is False
    assert by_id[ids["solo"]]["geo_precision"] == "exact"
    detail = client.get(f"/api/listings/{ids['a']}", auth=auth).json()
    assert {g["location_manual"] for g in detail["group"]} == {True}


def test_point_outside_the_area_is_saved_but_hidden(client, auth, ids, db) -> None:
    body = put(client, auth, ids["solo"], *OUTSIDE).json()
    assert body["in_area"] is False
    assert row(db, ids["solo"])["in_polygon"] == 0
    shown = {r["id"] for r in client.get("/api/listings", auth=auth).json()}
    assert ids["solo"] not in shown


def test_moving_back_inside_makes_it_visible_again(client, auth, ids) -> None:
    put(client, auth, ids["solo"], *OUTSIDE)
    put(client, auth, ids["solo"], *MOVED)
    shown = {r["id"] for r in client.get("/api/listings", auth=auth).json()}
    assert ids["solo"] in shown


def test_group_stays_together_after_the_move(client, auth, ids, db) -> None:
    put(client, auth, ids["a"], *MOVED)
    groups = {row(db, ids[n])["group_id"] for n in ("a", "b")}
    assert len(groups) == 1 and None not in groups
    repo.recompute_groups(db)  # what the next run does
    assert {row(db, ids[n])["group_id"] for n in ("a", "b")} == groups


def test_put_unknown_listing_is_404(client, auth, ids) -> None:
    assert put(client, auth, 999_999, *MOVED).status_code == 404


def test_put_listing_without_region_is_409(client, auth, ids, db) -> None:
    unplaced = add(db, "u", region=None, lat=None, lon=None, geo_precision=None, in_polygon=None)
    assert put(client, auth, unplaced, *MOVED).status_code == 409


def test_put_removed_listing_is_409(client, auth, ids, db) -> None:
    with db:
        db.execute(
            "UPDATE listings SET removed_at = '2021-01-01T00:00:00Z' WHERE id = ?", (ids["solo"],)
        )
    assert put(client, auth, ids["solo"], *MOVED).status_code == 409


@pytest.mark.parametrize(
    "payload",
    [
        {"lat": 10.0, "lon": 21.0},  # not Lithuania
        {"lat": 55.9, "lon": 40.0},
        {"lat": "55.9", "lon": 21.0},  # text is not a number
        {"lat": True, "lon": 21.0},
        {"lat": 55.9},
        {"lat": 55.9, "lon": 21.0, "extra": 1},
        {"lat": 55.9, "lon": 21.0, "address": "x" * 201},
        {"lat": 55.9, "lon": 21.0, "address": "bad\x00text"},
        {"lat": 55.9, "lon": 21.0, "address": 5},
    ],
)
def test_put_validation(client, auth, ids, payload) -> None:
    response = client.put(
        f"/api/listings/{ids['solo']}/location", json=payload, auth=auth, headers=SAME_ORIGIN
    )
    assert response.status_code == 422


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_put_rejects_non_finite_numbers(client, auth, ids, literal) -> None:
    response = client.put(
        f"/api/listings/{ids['solo']}/location",
        content=f'{{"lat": {literal}, "lon": 21.0}}',
        headers={**SAME_ORIGIN, "Content-Type": "application/json"},
        auth=auth,
    )
    assert response.status_code == 422


def test_put_accepts_integer_coordinates_in_json(client, auth, ids) -> None:
    # JSON has one number type: 56 is as good as 56.0 (and is inside the Lithuania box).
    assert put(client, auth, ids["solo"], 56, 21).status_code == 200


def test_location_routes_need_auth_and_same_origin(client, ids, auth, db) -> None:
    assert (
        client.put(
            f"/api/listings/{ids['a']}/location", json={"lat": 55.9, "lon": 21.0}
        ).status_code
        == 401
    )
    assert client.delete(f"/api/listings/{ids['a']}/location").status_code == 401
    assert put(client, auth, ids["a"], *MOVED, headers=EVIL_ORIGIN).status_code == 403
    assert delete(client, auth, ids["a"], headers=EVIL_ORIGIN).status_code == 403
    assert position(db, ids["a"]) == SCRAPED


# ---- DELETE: reset -----------------------------------------------------------------------


def test_delete_restores_the_scraped_position_for_the_group(client, auth, ids, db) -> None:
    put(client, auth, ids["a"], *MOVED, address="Vytauto g. 5")
    with db:
        db.execute("UPDATE listings SET detail_fetched_at = '2026-01-01T00:00:00Z'")
    response = delete(client, auth, ids["b"])  # any member resets the whole group
    assert response.status_code == 200
    assert response.json()["ids"] == sorted([ids["a"], ids["b"]])
    for name in ("a", "b"):
        r = row(db, ids[name])
        assert (r["lat"], r["lon"], r["geo_precision"]) == (*SCRAPED, "exact")
        assert r["location_manual_at"] is None and r["manual_address"] is None
        assert r["scraped_lat"] is None and r["scraped_geo_precision"] is None
        assert r["detail_fetched_at"] is None  # the next run may fetch the detail page again
        assert r["in_polygon"] == 1


def test_delete_restores_an_approximate_precision_and_in_polygon(client, auth, ids, db) -> None:
    with db:
        db.execute(
            "UPDATE listings SET geo_precision = 'approx', lat = 55.9175, lon = 21.0686"
            " WHERE id = ?",
            (ids["solo"],),
        )
    put(client, auth, ids["solo"], *OUTSIDE)
    delete(client, auth, ids["solo"])
    r = row(db, ids["solo"])
    assert (r["lat"], r["lon"], r["geo_precision"]) == (55.9175, 21.0686, "approx")
    assert r["in_polygon"] == 1


def test_delete_when_not_manual_is_409_and_unknown_is_404(client, auth, ids) -> None:
    assert delete(client, auth, ids["solo"]).status_code == 409
    assert delete(client, auth, 999_999).status_code == 404


# ---- scrapes never overwrite, newcomers inherit ------------------------------------------


def scraped_values(name: str, **over) -> dict:
    return _values(name, **{"region": "palanga", **over})


def test_update_listing_never_overwrites_a_manual_position(client, auth, ids, db) -> None:
    put(client, auth, ids["solo"], *MOVED)
    values = scraped_values(
        "solo",
        price=900_000,
        type="house",
        lat=55.99,
        lon=21.01,
        geo_precision="geocoded",
        in_polygon=0,
    )
    repo.update_listing(db, ids["solo"], values, None)
    r = row(db, ids["solo"])
    assert (r["lat"], r["lon"], r["geo_precision"]) == (*MOVED, "exact")


def test_update_listing_still_updates_an_unmoved_one(client, auth, ids, db) -> None:
    repo.update_listing(db, ids["solo"], scraped_values("solo", lat=55.99, lon=21.01), None)
    assert position(db, ids["solo"]) == (55.99, 21.01)


def join_group_of(db, newcomer: int, member: int) -> None:
    """What recompute_groups does when the rules link a new listing to an existing group."""
    with db:
        db.execute(
            "UPDATE listings SET group_id = ? WHERE id = ?", (row(db, member)["group_id"], newcomer)
        )


def test_member_joining_later_inherits_the_manual_position(client, auth, ids, db) -> None:
    put(client, auth, ids["a"], *MOVED, address="Vytauto g. 5")
    newcomer = add(
        db,
        "n",
        price=202_000,
        source="kampas",
        url="https://www.kampas.lt/n",
        lat=55.9175,
        lon=21.0686,
        geo_precision="approx",
    )
    join_group_of(db, newcomer, ids["a"])
    assert repo.spread_manual_locations(db) == 1
    r = row(db, newcomer)
    assert (r["lat"], r["lon"], r["geo_precision"]) == (*MOVED, "exact")
    assert r["location_manual_at"] is not None and r["manual_address"] == "Vytauto g. 5"
    assert (r["scraped_lat"], r["scraped_lon"], r["scraped_geo_precision"]) == (
        55.9175,
        21.0686,
        "approx",
    )
    # Reset restores each member's OWN scraped position, the newcomer's included.
    assert delete(client, auth, newcomer).status_code == 200
    assert position(db, newcomer) == (55.9175, 21.0686)
    assert position(db, ids["a"]) == SCRAPED


def test_inheritance_judges_in_polygon_against_the_region(client, auth, ids, db) -> None:
    put(client, auth, ids["solo"], *OUTSIDE)
    other = add(
        db,
        "o",
        price=905_000,
        type="house",
        source="kampas",
        url="https://www.kampas.lt/o",
        lat=55.94,
        lon=21.05,
    )
    with db:  # simulate the rules having grouped them (same spot before the move)
        gid = row(db, ids["solo"])["group_id"] or ids["solo"]
        db.execute("UPDATE listings SET group_id = ? WHERE id IN (?, ?)", (gid, ids["solo"], other))
    repo.spread_manual_locations(db)
    assert row(db, other)["in_polygon"] == 0


def test_spread_leaves_ungrouped_and_unmoved_groups_alone(client, auth, ids, db) -> None:
    assert repo.spread_manual_locations(db) == 0
    put(client, auth, ids["solo"], *MOVED)
    assert repo.spread_manual_locations(db) == 0
    assert position(db, ids["a"]) == SCRAPED


def test_manual_merge_spreads_the_position(client, auth, ids, db) -> None:
    put(client, auth, ids["solo"], *MOVED)
    response = client.post(
        "/api/listings/duplicates",
        json={"ids": [ids["solo"], ids["a"]]},
        auth=auth,
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 200
    for name in ("a", "b", "solo"):
        assert position(db, ids[name]) == MOVED
        assert row(db, ids[name])["location_manual_at"] is not None


def test_split_clears_the_split_out_listings_manual_location(client, auth, ids, db) -> None:
    put(client, auth, ids["a"], *MOVED)
    assert (
        client.post(f"/api/listings/{ids['b']}/split", auth=auth, headers=SAME_ORIGIN).status_code
        == 200
    )
    b, a = row(db, ids["b"]), row(db, ids["a"])
    assert (b["lat"], b["lon"]) == SCRAPED and b["location_manual_at"] is None
    assert (a["lat"], a["lon"]) == MOVED and a["location_manual_at"] is not None  # a keeps it


# ---- POST /api/geocode -------------------------------------------------------------------


@pytest.fixture
def nominatim(monkeypatch):
    """Stands in for geocode.lookup (the only thing that would reach Nominatim). Records calls."""
    calls: list[tuple[str, str | None]] = []
    answers: dict[str, tuple[float, float] | None] = {}

    def fake(conn, query, region=None, client=None):
        calls.append((query, region))
        return answers.get(query)

    monkeypatch.setattr(geocode, "lookup", fake)
    fake.calls, fake.answers = calls, answers  # type: ignore[attr-defined]
    return fake


def preview(client, auth, address, headers=SAME_ORIGIN, **extra):
    return client.post(
        "/api/geocode", json={"address": address, **extra}, auth=auth, headers=headers
    )


def test_geocode_preview_appends_the_regions_town(client, auth, nominatim) -> None:
    nominatim.answers["Vytauto g. 5, Palanga"] = MOVED
    response = preview(client, auth, "Vytauto g. 5", region="palanga")
    assert response.status_code == 200
    assert response.json() == {"lat": MOVED[0], "lon": MOVED[1], "in_area": True}
    assert nominatim.calls == [("Vytauto g. 5, Palanga", "palanga")]


def test_geocode_preview_keeps_text_that_already_names_a_town(client, auth, nominatim) -> None:
    nominatim.answers["Vytauto g. 5, Šventoji"] = (56.02, 21.09)
    assert preview(client, auth, "Vytauto g. 5, Šventoji", region="palanga").status_code == 200
    assert nominatim.calls == [("Vytauto g. 5, Šventoji", "palanga")]


def test_geocode_preview_defaults_to_the_selected_region(client, auth, nominatim) -> None:
    preview(client, auth, "Vytauto g. 5")
    assert nominatim.calls == [("Vytauto g. 5, Palanga", "palanga")]


def test_geocode_preview_reports_a_point_outside_the_area(client, auth, nominatim) -> None:
    nominatim.answers["Kampas g. 1, Palanga"] = OUTSIDE
    assert preview(client, auth, "Kampas g. 1", region="palanga").json()["in_area"] is False


def test_geocode_preview_not_found_is_404(client, auth, nominatim) -> None:
    assert preview(client, auth, "Nowhere g. 1", region="palanga").status_code == 404


def test_geocode_preview_judges_the_area_of_the_given_region(client, auth, nominatim) -> None:
    nominatim.answers["Laisves al. 1, Kaunas"] = (54.8985, 23.9036)
    body = preview(client, auth, "Laisves al. 1", region="kaunas").json()
    assert body["in_area"] is True


@pytest.mark.parametrize(
    "payload",
    [
        {"address": "ab"},
        {"address": "x" * 201},
        {"address": "line\nbreak"},
        {"address": "   "},
        {"address": 5},
        {"address": "Vytauto g. 5", "region": "atlantis"},
        {"address": "Vytauto g. 5", "extra": 1},
        {},
    ],
)
def test_geocode_preview_validation(client, auth, nominatim, payload) -> None:
    response = client.post("/api/geocode", json=payload, auth=auth, headers=SAME_ORIGIN)
    assert response.status_code == 422
    assert nominatim.calls == []


def test_geocode_preview_needs_auth_and_same_origin(client, auth, nominatim) -> None:
    assert client.post("/api/geocode", json={"address": "Vytauto g. 5"}).status_code == 401
    assert preview(client, auth, "Vytauto g. 5", headers=EVIL_ORIGIN).status_code == 403
    assert nominatim.calls == []


# ---- review follow-ups ---------------------------------------------------------------------


def test_merging_two_hand_placed_groups_puts_everyone_on_the_newest_position(
    client, auth, ids, db
) -> None:
    put(client, auth, ids["a"], *MOVED, address="Old g. 1")  # group {a, b}
    put(client, auth, ids["solo"], 55.91, 21.03, address="New g. 2")  # newer decision
    with db:  # make the stamps differ for certain, whatever the clock resolution
        db.execute(
            "UPDATE listings SET location_manual_at = '2020-01-01T00:00:00Z' WHERE id IN (?, ?)",
            (ids["a"], ids["b"]),
        )
    response = client.post(
        "/api/listings/duplicates",
        json={"ids": [ids["a"], ids["solo"]]},
        auth=auth,
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 200
    for name in ("a", "b", "solo"):
        r = row(db, ids[name])
        assert (r["lat"], r["lon"]) == (55.91, 21.03)
        assert r["manual_address"] == "New g. 2"
    # the first snapshot of the moved manual members is kept
    assert (row(db, ids["a"])["scraped_lat"], row(db, ids["a"])["scraped_lon"]) == SCRAPED


def test_put_pulls_in_a_listing_near_the_new_point_immediately(client, auth, ids, db) -> None:
    near = add(
        db,
        "near",
        price=202_000,
        source="kampas",
        url="https://www.kampas.lt/near",
        lat=MOVED[0] + 0.0003,
        lon=MOVED[1],
    )
    repo.recompute_groups(db)
    assert row(db, near)["group_id"] is None
    put(client, auth, ids["a"], *MOVED)
    r = row(db, near)
    assert r["group_id"] == row(db, ids["a"])["group_id"]
    assert (r["lat"], r["lon"]) == MOVED and r["location_manual_at"] is not None


def test_moved_group_still_attracts_an_ad_at_the_scraped_spot(client, auth, ids, db) -> None:
    # The user's case: the fix is >500 m from where the other site's ad geocodes, which is
    # the very spot the group was scraped at.
    put(client, auth, ids["a"], *MOVED, address="Vytauto g. 5")
    newcomer = add(db, "n", price=202_000, source="kampas", url="https://www.kampas.lt/n")
    repo.recompute_groups(db)
    repo.spread_manual_locations(db)
    r = row(db, newcomer)
    assert r["group_id"] == row(db, ids["a"])["group_id"]
    assert (r["lat"], r["lon"]) == MOVED and r["manual_address"] == "Vytauto g. 5"
    assert (r["scraped_lat"], r["scraped_lon"]) == SCRAPED


def test_update_listing_writes_in_polygon_even_for_a_manual_row(client, auth, ids, db) -> None:
    put(client, auth, ids["solo"], *MOVED)
    values = scraped_values("solo", price=900_000, type="house", lat=55.99, lon=21.01, in_polygon=0)
    repo.update_listing(db, ids["solo"], values, None, was_manual=True)
    r = row(db, ids["solo"])
    assert (r["lat"], r["lon"], r["geo_precision"]) == (*MOVED, "exact")  # still guarded
    assert r["in_polygon"] == 0  # the runner judged the stored point against the (new) region


def test_update_listing_does_not_clobber_a_point_saved_after_the_runners_read(
    client, auth, ids, db
) -> None:
    # The runner read the row as NOT manual, the owner saved a point meanwhile: the runner's
    # verdict (judged on the old point) must not overwrite the new point's in_polygon.
    put(client, auth, ids["solo"], *MOVED)
    values = scraped_values("solo", price=900_000, type="house", lat=55.99, lon=21.01, in_polygon=0)
    repo.update_listing(db, ids["solo"], values, None, was_manual=False)
    r = row(db, ids["solo"])
    assert (r["lat"], r["lon"]) == MOVED and r["in_polygon"] == 1


def test_geocode_preview_retries_once_with_the_district_town(client, auth, nominatim) -> None:
    nominatim.answers["Dvaro g. 5, Kauno r."] = (54.82, 23.87)
    body = preview(client, auth, "Dvaro g. 5", region="kaunas").json()
    assert (body["lat"], body["lon"]) == (54.82, 23.87)
    assert [q for q, _ in nominatim.calls] == ["Dvaro g. 5, Kaunas", "Dvaro g. 5, Kauno r."]


def test_geocode_preview_does_not_retry_when_the_town_query_hits(client, auth, nominatim) -> None:
    nominatim.answers["Dvaro g. 5, Kaunas"] = (54.9, 23.9)
    preview(client, auth, "Dvaro g. 5", region="kaunas")
    assert [q for q, _ in nominatim.calls] == ["Dvaro g. 5, Kaunas"]


def test_geocode_preview_has_no_retry_without_a_district(client, auth, nominatim) -> None:
    assert preview(client, auth, "Dvaro g. 5", region="klaipeda").status_code == 404
    assert [q for q, _ in nominatim.calls] == ["Dvaro g. 5, Klaipėda"]
    nominatim.calls.clear()  # text that names a town itself is never re-asked either
    assert (
        preview(client, auth, "Dvaro g. 5, Garliava, Kauno r.", region="kaunas").status_code == 404
    )
    assert len(nominatim.calls) == 1
