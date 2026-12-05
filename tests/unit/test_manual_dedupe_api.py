"""Manual duplicates: POST /api/listings/duplicates and /{id}/split. Overrides live in
dedupe_overrides and must survive every later regroup (a scrape run)."""

import pytest
from fastapi.testclient import TestClient

from app.db import repo
from app.db.connection import connect
from app.settings import Settings
from tests.seed_data import _values

SAME_ORIGIN = {"Origin": "http://testserver"}
EVIL_ORIGIN = {"Origin": "http://evil.example"}
REMOVED = "2021-01-01T00:00:00Z"


@pytest.fixture
def db(settings: Settings, client: TestClient):
    conn = connect(settings.db_path)
    yield conn
    conn.close()


def add(db, name: str, **over) -> int:
    return repo.insert_listing(db, _values(name, **{"region": "palanga", **over}))


@pytest.fixture
def ids(db) -> dict[str, int]:
    """a and b are far apart in price/type on one site: never grouped automatically.
    c and d are an automatic duplicate pair (two sites, same flat)."""
    found = {
        "a": add(db, "a", price=100_000),
        "b": add(db, "b", price=900_000, type="house"),
        "c": add(db, "c", price=200_000, source="aruodas", url="https://www.aruodas.lt/c"),
        "d": add(db, "d", price=201_000, source="kampas", url="https://www.kampas.lt/d"),
        "kaunas": add(db, "k", region="kaunas"),
    }
    repo.recompute_groups(db)
    return found


def merge(client, auth, listing_ids, headers=SAME_ORIGIN):
    return client.post(
        "/api/listings/duplicates", json={"ids": listing_ids}, auth=auth, headers=headers
    )


def split(client, auth, listing_id, headers=SAME_ORIGIN):
    return client.post(f"/api/listings/{listing_id}/split", auth=auth, headers=headers)


def groups(db) -> dict[int, int | None]:
    return {r["id"]: r["group_id"] for r in db.execute("SELECT id, group_id FROM listings")}


def test_merge_two_listings_of_the_same_site(client, auth, ids, db) -> None:
    response = merge(client, auth, [ids["b"], ids["a"]])
    assert response.status_code == 200
    assert response.json() == {"group_id": ids["a"], "ids": sorted([ids["a"], ids["b"]])}
    assert groups(db)[ids["a"]] == groups(db)[ids["b"]] == ids["a"]


def test_merge_pulls_in_existing_group_members(client, auth, ids, db) -> None:
    assert groups(db)[ids["c"]] == groups(db)[ids["d"]] == ids["c"]
    response = merge(client, auth, [ids["a"], ids["c"]])
    assert response.json()["ids"] == sorted([ids["a"], ids["c"], ids["d"]])
    assert {groups(db)[i] for i in (ids["a"], ids["c"], ids["d"])} == {ids["a"]}


def test_merge_is_idempotent(client, auth, ids, db) -> None:
    first = merge(client, auth, [ids["a"], ids["b"]]).json()
    assert merge(client, auth, [ids["a"], ids["b"]]).json() == first


def test_merge_survives_recompute_groups(client, auth, ids, db) -> None:
    merge(client, auth, [ids["a"], ids["b"]])
    repo.recompute_groups(db)
    repo.recompute_groups(db, "palanga")
    assert groups(db)[ids["a"]] == groups(db)[ids["b"]] == ids["a"]


def test_merge_group_shows_in_listing_api(client, auth, ids) -> None:
    merge(client, auth, [ids["a"], ids["b"]])
    rows = client.get("/api/listings", params={"group_by": "false"}, auth=auth).json()
    sizes = {r["id"]: r["group_size"] for r in rows}
    assert sizes[ids["a"]] == sizes[ids["b"]] == 2


def test_split_keeps_the_listing_out_after_recompute(client, auth, ids, db) -> None:
    c, d = ids["c"], ids["d"]
    response = split(client, auth, d)
    assert response.status_code == 200
    assert groups(db)[c] is None and groups(db)[d] is None
    repo.recompute_groups(db)  # what the next run does
    assert groups(db)[c] is None and groups(db)[d] is None


def test_split_out_of_a_larger_group_keeps_the_rest_together(client, auth, ids, db) -> None:
    merge(client, auth, [ids["a"], ids["c"]])  # group {a, c, d} with a at the centre
    split(client, auth, ids["a"])
    repo.recompute_groups(db)
    assert groups(db)[ids["a"]] is None
    assert groups(db)[ids["c"]] == groups(db)[ids["d"]] == ids["c"]


def test_split_listing_can_still_be_merged_by_hand_elsewhere(client, auth, ids, db) -> None:
    split(client, auth, ids["d"])
    merge(client, auth, [ids["a"], ids["d"]])
    repo.recompute_groups(db)
    assert groups(db)[ids["d"]] == groups(db)[ids["a"]]
    assert groups(db)[ids["c"]] is None  # still not the same as c


def test_merge_after_split_clears_the_veto(client, auth, ids, db) -> None:
    split(client, auth, ids["d"])
    merge(client, auth, [ids["c"], ids["d"]])
    repo.recompute_groups(db)
    assert groups(db)[ids["c"]] == groups(db)[ids["d"]] == ids["c"]


def test_split_not_grouped_is_409(client, auth, ids) -> None:
    assert split(client, auth, ids["a"]).status_code == 409


def test_split_unknown_is_404(client, auth, ids) -> None:
    assert split(client, auth, 99999).status_code == 404


def test_merge_unknown_id_is_404(client, auth, ids) -> None:
    assert merge(client, auth, [ids["a"], 99999]).status_code == 404


def test_merge_mixed_regions_is_422(client, auth, ids) -> None:
    assert merge(client, auth, [ids["a"], ids["kaunas"]]).status_code == 422


def test_merge_removed_or_unplaced_is_422(client, auth, ids, db) -> None:
    with db:
        db.execute("UPDATE listings SET removed_at = ? WHERE id = ?", (REMOVED, ids["b"]))
    assert merge(client, auth, [ids["a"], ids["b"]]).status_code == 422
    with db:
        db.execute("UPDATE listings SET region = NULL WHERE id IN (?, ?)", (ids["a"], ids["c"]))
    assert merge(client, auth, [ids["a"], ids["c"]]).status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {"ids": [1]},
        {"ids": []},
        {"ids": list(range(1, 52))},
        {"ids": [1, 1]},
        {"ids": [1, "2"]},
        {"ids": [1, True]},
        {"ids": [0, 2]},
        {"ids": [1, 2**63]},
        {"ids": [1, 2], "extra": 1},
        {},
    ],
)
def test_merge_validation_is_422(client, auth, ids, body) -> None:
    response = client.post("/api/listings/duplicates", json=body, auth=auth, headers=SAME_ORIGIN)
    assert response.status_code == 422


def test_split_id_out_of_range_is_422(client, auth, ids) -> None:
    assert split(client, auth, 0).status_code == 422
    assert split(client, auth, 2**63).status_code == 422


def test_requires_auth_and_same_origin(client, auth, ids, db) -> None:
    body = {"ids": [ids["a"], ids["b"]]}
    no_auth = client.post("/api/listings/duplicates", json=body, headers=SAME_ORIGIN)
    assert no_auth.status_code == 401
    assert client.post(f"/api/listings/{ids['d']}/split", headers=SAME_ORIGIN).status_code == 401
    assert merge(client, auth, [ids["a"], ids["b"]], headers={}).status_code == 403
    assert merge(client, auth, [ids["a"], ids["b"]], headers=EVIL_ORIGIN).status_code == 403
    assert split(client, auth, ids["d"], headers=EVIL_ORIGIN).status_code == 403
    assert groups(db)[ids["a"]] is None and groups(db)[ids["d"]] == ids["c"]  # nothing changed


def test_deleting_a_listing_cascades_its_overrides(client, auth, ids, db) -> None:
    merge(client, auth, [ids["a"], ids["b"]])
    with db:
        db.execute("DELETE FROM listings WHERE id = ?", (ids["b"],))
    assert db.execute("SELECT COUNT(*) FROM dedupe_overrides").fetchone()[0] == 0


def overrides(db) -> set[tuple[int, int, str]]:
    return {
        (r["low_id"], r["high_id"], r["verdict"])
        for r in db.execute("SELECT low_id, high_id, verdict FROM dedupe_overrides")
    }


def test_second_split_keeps_the_first_veto(client, auth, ids, db) -> None:
    c, d = ids["c"], ids["d"]
    split(client, auth, d)  # d is declared different from c
    merge(client, auth, [ids["a"], d])  # d joins a by hand
    split(client, auth, d)  # and leaves again
    repo.recompute_groups(db)
    assert groups(db)[c] is None and groups(db)[d] is None  # the veto against c still holds


def test_split_from_automatic_group_writes_no_same_rows(client, auth, ids, db) -> None:
    extra = add(db, "e", price=202_000, source="rinka", url="https://www.rinka.lt/e")
    repo.recompute_groups(db)
    assert groups(db)[extra] == ids["c"]
    split(client, auth, extra)
    assert {v for _, _, v in overrides(db)} == {"different"}
    assert groups(db)[ids["c"]] == groups(db)[ids["d"]] == ids["c"]


def test_merge_response_reports_the_real_group(client, auth, ids) -> None:
    # c and d match automatically; merging a with c also pulls d in, under group id a.
    data = merge(client, auth, [ids["a"], ids["c"]]).json()
    assert data["group_id"] == ids["a"]
    assert data["ids"] == sorted([ids["a"], ids["c"], ids["d"]])
