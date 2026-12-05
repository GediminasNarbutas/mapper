"""Link check, database side: candidate selection, the gone/alive actions, API fields."""

from datetime import UTC, datetime, timedelta

from app.db import repo
from tests.seed_data import _values  # a complete listing row; only the ids differ


def add(conn, source_id: str, **over) -> int:
    return repo.insert_listing(conn, _values(source_id, **over))


def set_checked(conn, listing_id: int, when: str | None) -> None:
    with conn:
        conn.execute("UPDATE listings SET link_checked_at = ? WHERE id = ?", (when, listing_id))


def days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def ids_of(rows) -> list[int]:
    return [r["id"] for r in rows]


# ---- candidates ----------------------------------------------------------------------------


def test_active_unseen_lists_active_rows_not_in_the_seen_set(conn) -> None:
    a, b, c = add(conn, "a"), add(conn, "b"), add(conn, "c")
    other_region = add(conn, "d", region="kaunas")
    repo.mark_link_gone(conn, c, "HTTP 404")  # already removed: not a candidate

    assert set(repo.active_unseen(conn, "domoplius", {"a"}, "palanga")) == {b}
    assert a not in repo.active_unseen(conn, "domoplius", {"a"}, "palanga")
    # region None (region-agnostic crawl) judges every region
    assert set(repo.active_unseen(conn, "domoplius", {"a"}, None)) == {b, other_region}


def test_rotation_takes_never_checked_first_then_oldest_and_skips_fresh_checks(conn) -> None:
    never = add(conn, "never")
    old = add(conn, "old")
    older = add(conn, "older")
    fresh = add(conn, "fresh")
    set_checked(conn, old, days_ago(10))
    set_checked(conn, older, days_ago(30))
    set_checked(conn, fresh, days_ago(2))

    rows = repo.link_check_rotation(conn, "domoplius", {"palanga"}, exclude=set(), limit=10)
    assert ids_of(rows) == [never, older, old]  # fresh (checked 2 days ago) waits


def test_rotation_respects_limit_exclusions_regions_and_removed(conn) -> None:
    a, b, c = add(conn, "a"), add(conn, "b"), add(conn, "c")
    kaunas = add(conn, "k", region="kaunas")
    gone = add(conn, "g")
    repo.mark_link_gone(conn, gone, "HTTP 404")
    add(conn, "x", source="skelbiu")  # another source

    rows = repo.link_check_rotation(conn, "domoplius", {"palanga"}, exclude={a}, limit=1)
    assert ids_of(rows) == [b]
    assert kaunas not in ids_of(
        repo.link_check_rotation(conn, "domoplius", {"palanga"}, exclude=set(), limit=10)
    )
    both = repo.link_check_rotation(conn, "domoplius", {"palanga", "kaunas"}, set(), 10)
    assert set(ids_of(both)) == {a, b, c, kaunas}
    assert repo.link_check_rotation(conn, "domoplius", {"palanga"}, set(), 0) == []
    assert repo.link_check_rotation(conn, "domoplius", set(), set(), 10) == []


def test_rotation_with_regions_none_covers_all_rows_of_the_source(conn) -> None:
    a = add(conn, "a")
    nowhere = add(conn, "n", region=None)
    rows = repo.link_check_rotation(conn, "domoplius", None, set(), 10)
    assert set(ids_of(rows)) == {a, nowhere}


def test_get_link_targets_returns_url_and_ids_in_the_given_order(conn) -> None:
    a, b = add(conn, "a"), add(conn, "b")
    rows = repo.get_link_targets(conn, [b, a])
    assert [(r["id"], r["source_id"], r["url"], r["region"]) for r in rows] == [
        (b, "b", "https://domoplius.lt/skelbimai/b.html", "palanga"),
        (a, "a", "https://domoplius.lt/skelbimai/a.html", "palanga"),
    ]
    assert repo.get_link_targets(conn, []) == []


# ---- actions -------------------------------------------------------------------------------


def row_of(conn, listing_id: int):
    return conn.execute(
        "SELECT removed_at, price_alerts_ignored_at, gone_reason, link_checked_at"
        " FROM listings WHERE id = ?",
        (listing_id,),
    ).fetchone()


def test_gone_sets_ignore_removed_reason_and_checked(conn) -> None:
    a = add(conn, "a")
    repo.mark_link_gone(conn, a, "HTTP 404")
    r = row_of(conn, a)
    assert r["removed_at"] and r["price_alerts_ignored_at"] and r["link_checked_at"]
    assert r["gone_reason"] == "HTTP 404"


def test_gone_keeps_an_existing_ignore_stamp(conn) -> None:
    a = add(conn, "a")
    with conn:
        conn.execute("UPDATE listings SET price_alerts_ignored_at = '2020-01-01T00:00:00Z'")
    repo.mark_link_gone(conn, a, "HTTP 410")
    assert row_of(conn, a)["price_alerts_ignored_at"] == "2020-01-01T00:00:00Z"


def test_gone_keeps_an_earlier_removed_at(conn) -> None:
    a = add(conn, "a")
    with conn:
        conn.execute("UPDATE listings SET removed_at = '2021-01-01T00:00:00Z'")
    repo.mark_link_gone(conn, a, "marker: parduota")
    r = row_of(conn, a)
    assert r["removed_at"] == "2021-01-01T00:00:00Z" and r["gone_reason"] == "marker: parduota"


def test_alive_only_stamps_link_checked_at(conn) -> None:
    a = add(conn, "a")
    repo.mark_link_alive(conn, a)
    r = row_of(conn, a)
    assert r["link_checked_at"]
    assert r["removed_at"] is None and r["price_alerts_ignored_at"] is None
    assert r["gone_reason"] is None


def reappear(conn, listing_id: int, source_id: str) -> None:
    values = {**_values(source_id), "detail_fetched_at": None, "region": "palanga"}
    repo.update_listing(conn, listing_id, values, None)


def test_reappearing_withdraws_the_verdict_and_the_ignore_the_check_set(conn) -> None:
    a = add(conn, "a")
    repo.mark_link_gone(conn, a, "HTTP 404")
    assert row_of(conn, a)["price_alerts_ignored_at"] is not None
    reappear(conn, a, "a")
    r = row_of(conn, a)
    assert r["removed_at"] is None and r["gone_reason"] is None
    assert r["price_alerts_ignored_at"] is None  # the check's own ignore is withdrawn
    assert conn.execute("SELECT link_gone_ignored FROM listings").fetchone()[0] == 0
    assert r["link_checked_at"] is not None


def test_reappearing_keeps_an_ignore_the_user_set_before(conn) -> None:
    a = add(conn, "a")
    with conn:
        conn.execute("UPDATE listings SET price_alerts_ignored_at = '2020-01-01T00:00:00Z'")
    repo.mark_link_gone(conn, a, "HTTP 404")  # stamp existed: not the check's
    reappear(conn, a, "a")
    r = row_of(conn, a)
    assert r["price_alerts_ignored_at"] == "2020-01-01T00:00:00Z" and r["gone_reason"] is None


def test_a_user_mute_after_the_check_takes_over_the_ignore(conn) -> None:
    a = add(conn, "a")
    repo.mark_link_gone(conn, a, "HTTP 404")
    repo.set_price_alerts_ignored(conn, a, True)  # the user chooses to keep it muted
    reappear(conn, a, "a")
    assert row_of(conn, a)["price_alerts_ignored_at"] is not None


def test_active_unseen_puts_rows_with_fewest_misses_first(conn) -> None:
    fresh_miss, near_removal, newest = add(conn, "a"), add(conn, "b"), add(conn, "c")
    with conn:
        conn.execute(
            "UPDATE listings SET missed_runs = 1, last_seen = '2026-01-01T00:00:00Z' WHERE id = ?",
            (near_removal,),
        )
        conn.execute(
            "UPDATE listings SET last_seen = '2025-01-01T00:00:00Z' WHERE id = ?", (fresh_miss,)
        )
    assert repo.active_unseen(conn, "domoplius", set(), "palanga") == [
        newest,
        fresh_miss,
        near_removal,
    ]


def test_an_ignored_removed_listing_does_not_ignore_its_group(conn) -> None:
    """The group rule only counts ACTIVE members, so a gone listing mutes nobody else."""
    a, b = add(conn, "a"), add(conn, "b")
    with conn:
        conn.execute("UPDATE listings SET group_id = 7 WHERE id IN (?, ?)", (a, b))
    repo.mark_link_gone(conn, a, "HTTP 404")
    assert repo.is_price_alerts_ignored(conn, b) is False


def test_run_source_stores_and_lists_links_gone(conn) -> None:
    run_id = repo.create_run(conn, "manual")
    rs = repo.create_run_source(conn, run_id, "domoplius", "palanga")
    repo.finish_run_source(
        conn, rs, status="ok", found=1, new_count=0, updated=0, price_changed=0, removed=0,
        error=None, links_gone=3,
    )  # fmt: skip
    assert repo.list_runs(conn, 1)[0]["sources"][0]["links_gone"] == 3
    # the default keeps older callers working
    repo.finish_run_source(
        conn, rs, status="ok", found=1, new_count=0, updated=0, price_changed=0, removed=0,
        error=None,
    )  # fmt: skip
    assert repo.list_runs(conn, 1)[0]["sources"][0]["links_gone"] == 0


def test_listings_api_exposes_gone_reason_and_link_checked_at(client, auth, settings) -> None:
    from app.db.connection import connect
    from tests.seed_data import seed_listings

    db = connect(settings.db_path)
    ids = seed_listings(db)
    repo.mark_link_gone(db, ids["apt"], "HTTP 404")
    rows = client.get("/api/listings?status=removed", auth=auth).json()
    row = next(r for r in rows if r["id"] == ids["apt"])
    assert row["gone_reason"] == "HTTP 404" and row["link_checked_at"]
    assert row["price_alerts_ignored"] is True and row["removed_at"]
    other = client.get("/api/listings", auth=auth).json()
    assert all(r["gone_reason"] is None for r in other)
    detail = client.get(f"/api/listings/{ids['apt']}", auth=auth).json()
    assert detail["gone_reason"] == "HTTP 404"
    db.close()


def test_add_link_strike_counts_and_keeps_a_gap_between_strikes(conn) -> None:
    a = add(conn, "a")
    assert repo.add_link_strike(conn, a) == 1
    assert repo.add_link_strike(conn, a) == 1  # same day: not a second strike
    set_checked(conn, a, days_ago(2))
    assert repo.add_link_strike(conn, a) == 2
    assert repo.add_link_strike(conn, 9999) == 0  # unknown id


def test_alive_resets_strikes_and_rotation_serves_struck_listings_after_a_day(conn) -> None:
    a, b = add(conn, "a"), add(conn, "b")
    set_checked(conn, a, days_ago(3))
    set_checked(conn, b, days_ago(30))
    with conn:
        conn.execute("UPDATE listings SET link_gone_strikes = 1 WHERE id = ?", (a,))
    rows = repo.link_check_rotation(conn, "domoplius", {"palanga"}, set(), 10)
    assert ids_of(rows) == [a, b]  # struck first although checked more recently
    set_checked(conn, a, days_ago(0))
    assert repo.link_check_rotation(conn, "domoplius", {"palanga"}, set(), 10) == [rows[1]]
    repo.mark_link_alive(conn, a)
    assert (
        conn.execute("SELECT link_gone_strikes FROM listings WHERE id = ?", (a,)).fetchone()[0] == 0
    )


def test_rotation_includes_strike_removed_rows_weekly(conn) -> None:
    normal, removed, single = add(conn, "n"), add(conn, "r"), add(conn, "s")
    with conn:
        conn.execute(
            "UPDATE listings SET link_gone_strikes = 2, gone_reason = 'HTTP 404',"
            " removed_at = '2026-01-01T00:00:00Z' WHERE id = ?",
            (removed,),
        )
    repo.mark_link_gone(conn, single, "HTTP 404")  # single-check removal: never a candidate
    set_checked(conn, normal, days_ago(30))
    set_checked(conn, removed, days_ago(2))
    assert ids_of(repo.link_check_rotation(conn, "domoplius", {"palanga"}, set(), 10)) == [normal]
    set_checked(conn, removed, days_ago(8))
    set_checked(conn, normal, days_ago(9))
    assert ids_of(repo.link_check_rotation(conn, "domoplius", {"palanga"}, set(), 10)) == [
        removed,  # a reserved slot, not a leftover
        normal,
    ]


def test_alive_check_restores_only_a_strike_removed_row(conn) -> None:
    single = add(conn, "s")
    repo.mark_link_gone(conn, single, "HTTP 404")
    repo.mark_link_alive(conn, single)  # one strike never: a single-check removal is not undone
    assert row_of(conn, single)["removed_at"] is not None


def test_strike_removed_rows_get_reserved_slots_when_active_rows_exceed_the_limit(conn) -> None:
    active = [add(conn, f"n{i}") for i in range(12)]  # all never checked: all due
    removed = add(conn, "r")
    with conn:
        conn.execute(
            "UPDATE listings SET link_gone_strikes = 2, gone_reason = 'HTTP 404',"
            " removed_at = '2026-01-01T00:00:00Z' WHERE id = ?",
            (removed,),
        )
    set_checked(conn, removed, days_ago(9))
    rows = repo.link_check_rotation(conn, "domoplius", {"palanga"}, set(), 5)
    assert ids_of(rows) == [removed, *active[:4]]  # max(1, 5 // 5) = 1 reserved slot


def test_the_strike_gap_is_twenty_hours(conn) -> None:
    a = add(conn, "a")
    assert repo.add_link_strike(conn, a) == 1
    set_checked(conn, a, (datetime.now(UTC) - timedelta(hours=19)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert repo.add_link_strike(conn, a) == 1
    set_checked(conn, a, (datetime.now(UTC) - timedelta(hours=21)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert repo.add_link_strike(conn, a) == 2
    b = add(conn, "b")  # struck, checked 21 hours ago: due again, though far from a week
    with conn:
        conn.execute("UPDATE listings SET link_gone_strikes = 1 WHERE id = ?", (b,))
    set_checked(conn, b, (datetime.now(UTC) - timedelta(hours=21)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert b in ids_of(repo.link_check_rotation(conn, "domoplius", {"palanga"}, set(), 10))
