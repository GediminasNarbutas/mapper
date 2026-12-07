"""'Ignore price alerts': repo rules, API, status filters and the runner's notification skip.
The effective flag is group-wide: the listing or any active member of its group has it set."""

import pytest
from fastapi.testclient import TestClient

from app.db import repo
from app.db.connection import connect
from app.settings import Settings
from tests.seed_data import seed_listings

SAME_ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def ids(client: TestClient, settings: Settings) -> dict[str, int]:
    conn = connect(settings.db_path)
    try:
        return seed_listings(conn)
    finally:
        conn.close()


@pytest.fixture
def db(settings: Settings, client: TestClient):
    conn = connect(settings.db_path)
    yield conn
    conn.close()


def put(client, auth, listing_id, body, headers=SAME_ORIGIN):
    return client.put(
        f"/api/listings/{listing_id}/price-alerts", json=body, auth=auth, headers=headers
    )


def flags(client, auth, **params) -> dict[int, bool]:
    rows = client.get("/api/listings", params={"group_by": "false", **params}, auth=auth).json()
    return {r["id"]: r["price_alerts_ignored"] for r in rows}


def group(db, *listing_ids: int, group_id: int = 99) -> None:
    with db:
        for i in listing_ids:
            db.execute("UPDATE listings SET group_id = ? WHERE id = ?", (group_id, i))


def test_set_and_clear_single_listing(client, auth, ids) -> None:
    assert put(client, auth, ids["apt"], {"ignored": True}).json() == {
        "id": ids["apt"],
        "price_alerts_ignored": True,
    }
    state = flags(client, auth)
    assert state[ids["apt"]] is True and state[ids["house"]] is False
    assert put(client, auth, ids["apt"], {"ignored": False}).status_code == 200
    assert flags(client, auth)[ids["apt"]] is False


def test_set_applies_to_all_group_members_and_clear_removes_it_everywhere(
    client, auth, ids, db
) -> None:
    group(db, ids["apt"], ids["house"], ids["land"])
    put(client, auth, ids["house"], {"ignored": True})
    state = flags(client, auth)
    assert state[ids["apt"]] and state[ids["house"]] and state[ids["land"]]
    assert state[ids["xss"]] is False
    # Unmuting from a different member clears all of them.
    put(client, auth, ids["apt"], {"ignored": False})
    state = flags(client, auth)
    assert not any(state[i] for i in (ids["apt"], ids["house"], ids["land"]))
    stamped = db.execute(
        "SELECT COUNT(*) FROM listings WHERE price_alerts_ignored_at IS NOT NULL"
    ).fetchone()[0]
    assert stamped == 0


def test_member_joining_later_inherits_the_flag(client, auth, ids, db) -> None:
    group(db, ids["apt"], ids["house"])
    put(client, auth, ids["apt"], {"ignored": True})
    group(db, ids["land"])  # joins the group after the flag was set
    assert flags(client, auth)[ids["land"]] is True
    assert repo.is_price_alerts_ignored(db, ids["land"]) is True
    # Survives group id churn: the whole group is renumbered, flags stay on the rows.
    group(db, ids["apt"], ids["house"], ids["land"], group_id=123)
    assert flags(client, auth)[ids["land"]] is True


def test_removed_member_leaves_the_group_but_flag_stays_on_the_rest(client, auth, ids, db) -> None:
    group(db, ids["apt"], ids["house"])
    put(client, auth, ids["apt"], {"ignored": True})
    with db:  # apt disappears: it leaves the group (as recompute_groups does)
        db.execute(
            "UPDATE listings SET removed_at = 'x', group_id = NULL WHERE id = ?", (ids["apt"],)
        )
    assert flags(client, auth)[ids["house"]] is True  # stamped when muted, stays muted


def test_detail_has_effective_flag(client, auth, ids, db) -> None:
    group(db, ids["apt"], ids["house"])
    put(client, auth, ids["apt"], {"ignored": True})
    body = client.get(f"/api/listings/{ids['house']}", auth=auth).json()
    assert body["price_alerts_ignored"] is True
    assert {g["price_alerts_ignored"] for g in body["group"]} == {True}


def test_status_filters(client, auth, ids, db) -> None:
    put(client, auth, ids["apt"], {"ignored": True})
    ignored = {r["id"] for r in client.get("/api/listings?status=ignored", auth=auth).json()}
    assert ignored == {ids["apt"]}
    rest = {r["id"] for r in client.get("/api/listings?status=not_ignored", auth=auth).json()}
    everything = {r["id"] for r in client.get("/api/listings", auth=auth).json()}
    assert rest == everything - {ids["apt"]}
    # removed listings stay hidden for these statuses unless include_removed
    put(client, auth, ids["removed"], {"ignored": True})
    plain = client.get("/api/listings?status=ignored", auth=auth).json()
    assert ids["removed"] not in {r["id"] for r in plain}
    url = "/api/listings?status=ignored&include_removed=true"
    with_removed = client.get(url, auth=auth).json()
    assert {r["id"] for r in with_removed} == {ids["apt"], ids["removed"]}


def test_status_filter_is_group_aware_with_group_by(client, auth, ids, db) -> None:
    group(db, ids["apt"], ids["house"])
    put(client, auth, ids["house"], {"ignored": True})
    rows = client.get("/api/listings?status=ignored", auth=auth).json()
    assert len(rows) == 1 and rows[0]["group_size"] == 2 and rows[0]["price_alerts_ignored"]


@pytest.mark.parametrize(
    "body",
    [{}, {"ignored": "yes"}, {"ignored": 1}, {"ignored": None}, {"ignored": True, "x": 1}, []],
)
def test_bad_body_is_422(client, auth, ids, body) -> None:
    assert put(client, auth, ids["apt"], body).status_code == 422
    assert flags(client, auth)[ids["apt"]] is False


def test_garbage_body_is_422(client, auth, ids) -> None:
    response = client.put(
        f"/api/listings/{ids['apt']}/price-alerts",
        content=b"not json",
        headers={**SAME_ORIGIN, "Content-Type": "application/json"},
        auth=auth,
    )
    assert response.status_code == 422


@pytest.mark.parametrize("listing_id", [0, -1, 2**63, "abc"])
def test_bad_id_is_422(client, auth, ids, listing_id) -> None:
    assert put(client, auth, listing_id, {"ignored": True}).status_code == 422


def test_unknown_id_is_404(client, auth, ids) -> None:
    assert put(client, auth, 987654, {"ignored": True}).status_code == 404


def test_cross_origin_and_missing_origin_are_403(client, auth, ids) -> None:
    body = {"ignored": True}
    assert put(client, auth, ids["apt"], body, headers={}).status_code == 403
    evil = {"Origin": "http://evil.example"}
    assert put(client, auth, ids["apt"], body, headers=evil).status_code == 403
    assert flags(client, auth)[ids["apt"]] is False


def test_unauthenticated_is_401(client, ids) -> None:
    response = client.put(
        f"/api/listings/{ids['apt']}/price-alerts", json={"ignored": True}, headers=SAME_ORIGIN
    )
    assert response.status_code == 401


def test_oversized_body_is_rejected(client, auth, ids) -> None:
    response = put(client, auth, ids["apt"], {"ignored": True, "pad": "x" * 70_000})
    assert response.status_code == 413


# ---- bulk: PUT /api/listings/price-alerts -------------------------------------------------


def put_many(client, auth, body, headers=SAME_ORIGIN):
    return client.put("/api/listings/price-alerts", json=body, auth=auth, headers=headers)


def test_bulk_set_and_clear_many_listings_at_once(client, auth, ids) -> None:
    both = [ids["apt"], ids["house"]]
    response = put_many(client, auth, {"ids": both, "ignored": True})
    assert response.json() == {"updated": 2, "price_alerts_ignored": True}
    state = flags(client, auth)
    assert state[ids["apt"]] is True and state[ids["house"]] is True
    assert all(v for k, v in state.items() if k in both)
    assert put_many(client, auth, {"ids": both, "ignored": False}).json()["updated"] == 2
    state = flags(client, auth)
    assert state[ids["apt"]] is False and state[ids["house"]] is False


def test_bulk_applies_to_whole_groups_like_the_single_toggle(client, auth, ids, db) -> None:
    group(db, ids["apt"], ids["house"])
    put_many(client, auth, {"ids": [ids["apt"]], "ignored": True})
    state = flags(client, auth)
    assert state[ids["apt"]] is True and state[ids["house"]] is True
    put_many(client, auth, {"ids": [ids["apt"]], "ignored": False})
    state = flags(client, auth)
    assert state[ids["apt"]] is False and state[ids["house"]] is False


def test_bulk_skips_unknown_ids_and_counts_duplicates_once(client, auth, ids) -> None:
    body = {"ids": [ids["apt"], ids["apt"], 987654], "ignored": True}
    assert put_many(client, auth, body).json()["updated"] == 1
    assert flags(client, auth)[ids["apt"]] is True


def test_bulk_is_all_or_nothing_inside_one_transaction(db, ids, monkeypatch) -> None:
    real = repo._set_price_alerts_ignored_locked
    calls = []

    def boom(conn, listing_id, ignored):
        calls.append(listing_id)
        if len(calls) == 2:
            raise RuntimeError("disk full")
        return real(conn, listing_id, ignored)

    monkeypatch.setattr(repo, "_set_price_alerts_ignored_locked", boom)
    with pytest.raises(RuntimeError):
        repo.set_price_alerts_ignored_many(db, [ids["apt"], ids["house"]], True)
    assert not repo.is_price_alerts_ignored(db, ids["apt"])


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"ids": [], "ignored": True},
        {"ids": [1]},
        {"ids": "1", "ignored": True},
        {"ids": [0], "ignored": True},
        {"ids": [-1], "ignored": True},
        {"ids": [2**63], "ignored": True},
        {"ids": ["1"], "ignored": True},
        {"ids": [True], "ignored": True},
        {"ids": [1.5], "ignored": True},
        {"ids": [1], "ignored": "yes"},
        {"ids": [1], "ignored": 1},
        {"ids": [1], "ignored": True, "x": 1},
        {"ids": list(range(1, 2002)), "ignored": True},
        [],
    ],
)
def test_bulk_bad_body_is_422(client, auth, ids, body) -> None:
    assert put_many(client, auth, body).status_code == 422
    assert not any(flags(client, auth).values())


def test_bulk_accepts_the_maximum_of_2000_ids(client, auth, ids) -> None:
    body = {"ids": [ids["apt"], *range(10_000, 11_999)], "ignored": True}
    assert len(body["ids"]) == 2000
    assert put_many(client, auth, body).json()["updated"] == 1


def test_bulk_cross_origin_unauthenticated_and_oversized(client, auth, ids) -> None:
    body = {"ids": [ids["apt"]], "ignored": True}
    assert put_many(client, auth, body, headers={}).status_code == 403
    assert (
        put_many(client, auth, body, headers={"Origin": "http://evil.example"}).status_code == 403
    )
    assert (
        client.put("/api/listings/price-alerts", json=body, headers=SAME_ORIGIN).status_code == 401
    )
    assert put_many(client, auth, {**body, "pad": "x" * 70_000}).status_code == 413
    assert flags(client, auth)[ids["apt"]] is False


def test_single_toggle_route_still_wins_for_numeric_ids(client, auth, ids) -> None:
    assert put(client, auth, ids["apt"], {"ignored": True}).json()["id"] == ids["apt"]
