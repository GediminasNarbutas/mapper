"""CAPTCHA solve state machine, the HTTP API, and WebSocket authentication + VNC proxying."""

import asyncio
import base64
import dataclasses
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api import captcha as captcha_api
from app.api.captcha import TokenStore
from app.main import create_app
from app.scraping.captcha import SolveRegistry, registry
from app.settings import Settings

SITE = "domoplius"
ORIGIN = {"origin": "http://testserver"}


@pytest.fixture(autouse=True)
def clean_registry() -> Iterator[None]:
    registry.clear()
    captcha_api._viewers.clear()
    yield
    registry.clear()


# ---- registry state machine (injected clock) -------------------------------------------------


def test_registry_done_resolves_waiter() -> None:
    reg = SolveRegistry(clock=lambda: 100.0)
    solve = reg.begin("a", "https://a.lt/x?y=1", 60)
    assert solve.host == "a.lt" and [s.site for s in reg.pending()] == ["a"]
    threading.Timer(0.05, reg.done, args=("a",)).start()
    assert reg.wait(solve) == "done"
    assert reg.pending() == [] and reg.get_pending("a") is None


def test_registry_cancel() -> None:
    reg = SolveRegistry()
    solve = reg.begin("a", "https://a.lt", 60)
    assert reg.cancel("a") and not reg.cancel("a")  # second call: nothing pending any more
    assert reg.wait(solve) == "cancelled"


def test_registry_timeout_uses_the_clock() -> None:
    now = [0.0]
    reg = SolveRegistry(clock=lambda: now[0])
    solve = reg.begin("a", "https://a.lt", 30)
    assert reg.seconds_left(solve) == 30
    now[0] = 31.0
    assert reg.wait(solve) == "timeout"
    assert reg.done("a") is False  # too late


def test_registry_finish_removes_the_solve() -> None:
    reg = SolveRegistry()
    solve = reg.begin("a", "https://a.lt", 60)
    reg.finish(solve)
    assert reg.get_pending("a") is None and reg.pending() == []


def test_token_store_single_use_expiry_and_site_binding() -> None:
    now = [0.0]
    store = TokenStore(clock=lambda: now[0])
    token = store.issue("a")
    assert store.consume("a", token)
    assert not store.consume("a", token)  # reuse
    wrong_site = store.issue("a")
    assert not store.consume("b", wrong_site)
    assert not store.consume("a", wrong_site)  # burned by the failed attempt
    old = store.issue("a")
    now[0] = 61.0
    assert not store.consume("a", old)
    assert not store.consume("a", "garbage")


# ---- HTTP API ----------------------------------------------------------------------------------


def test_api_lists_resolves_and_needs_auth(client: TestClient, auth) -> None:
    assert client.get("/api/captcha").status_code == 401
    assert client.get("/api/captcha", auth=auth).json() == []
    registry.begin(SITE, "https://domoplius.lt/search?secret=1", 600)
    (item,) = client.get("/api/captcha", auth=auth).json()
    assert item["site"] == SITE and item["host"] == "domoplius.lt"
    assert item["mode"] == "host" and 595 <= item["seconds_left"] <= 600
    assert "secret" not in str(item)

    # state-changing routes: same-origin required, then 404 for an unknown site
    assert client.post(f"/api/captcha/{SITE}/done", auth=auth).status_code == 403
    assert client.post("/api/captcha/other/done", auth=auth, headers=ORIGIN).status_code == 404
    assert client.post(f"/api/captcha/{SITE}/done", auth=auth, headers=ORIGIN).status_code == 200
    assert client.get("/api/captcha", auth=auth).json() == []
    assert client.post(f"/api/captcha/{SITE}/done", auth=auth, headers=ORIGIN).status_code == 404


def test_api_cancel_and_page(client: TestClient, auth) -> None:
    registry.begin(SITE, "https://domoplius.lt", 600)
    assert client.post(f"/api/captcha/{SITE}/cancel", auth=auth, headers=ORIGIN).status_code == 200
    assert registry.get_pending(SITE) is None
    page = client.get(f"/captcha/{SITE}", auth=auth)
    assert page.status_code == 200 and "captcha.js" in page.text
    # the page shell is public (no secrets in it); its data calls are not
    assert client.get(f"/captcha/{SITE}").status_code == 200


def test_token_endpoint_needs_auth_origin_and_a_pending_solve(client: TestClient, auth) -> None:
    url = f"/api/captcha/{SITE}/token"
    assert client.post(url, headers=ORIGIN).status_code == 401
    assert client.post(url, auth=auth).status_code == 403
    assert client.post(url, auth=auth, headers=ORIGIN).status_code == 404  # nothing pending
    registry.begin(SITE, "https://domoplius.lt", 600)
    body = client.post(url, auth=auth, headers=ORIGIN).json()
    assert len(body["token"]) >= 43 and body["expires_in"] == 60


# ---- WebSocket: authentication and proxying --------------------------------------------------


class EchoServer:
    """Stands in for x11vnc: answers every chunk with the same bytes, upper-cased."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.received = bytearray()
        ready = threading.Event()

        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            while data := await reader.read(65536):
                self.received += data
                writer.write(data.upper())
                await writer.drain()
            writer.close()

        async def main() -> None:
            self.server = await asyncio.start_server(handle, "127.0.0.1", 0)
            self.port = self.server.sockets[0].getsockname()[1]
            ready.set()
            async with self.server:
                await self.server.serve_forever()

        self.thread = threading.Thread(
            target=lambda: self.loop.run_until_complete(main()), daemon=True
        )
        self.thread.start()
        ready.wait(5)


@pytest.fixture
def echo() -> EchoServer:
    return EchoServer()


@pytest.fixture
def ws_client(settings: Settings, echo: EchoServer) -> Iterator[TestClient]:
    container = dataclasses.replace(settings, in_container=True, vnc_port=echo.port)
    with TestClient(create_app(container), client=("127.0.0.1", 50000)) as c:
        yield c


def issue_token(client: TestClient, auth, site: str = SITE) -> str:
    resp = client.post(f"/api/captcha/{site}/token", auth=auth, headers=ORIGIN)
    return resp.json()["token"]


@contextmanager
def connect(client: TestClient, token: str | None = None, headers: dict | None = None):
    session = client.websocket_connect(
        f"/captcha/ws/{SITE}",
        headers=dict(ORIGIN) if headers is None else dict(headers),  # copy: Starlette mutates it
        subprotocols=[f"mapper.{token}"] if token else None,
    )
    with session as ws:
        try:
            yield ws
        finally:
            # Flaky-test fix: on exit the Starlette test session cancels the server handler right
            # after sending its own disconnect. A handler still winding down (closing the VNC
            # socket, gathering its pump tasks) then surfaced as CancelledError in the test. So
            # disconnect first and wait until the handler has released its viewer slot, which is
            # the first thing its cleanup does and leaves nothing else to await.
            ws.close()
            deadline = time.monotonic() + 5
            while captcha_api._viewers.get(SITE, 0) and time.monotonic() < deadline:
                time.sleep(0.01)


def assert_rejected(ctx) -> None:
    with pytest.raises(WebSocketDisconnect) as info, ctx:
        pass
    assert info.value.code == 1008


def start_solve() -> None:
    registry.begin(SITE, "https://domoplius.lt", 600)


def test_ws_valid_token_proxies_bytes_both_ways(ws_client, auth, echo) -> None:
    start_solve()
    token = issue_token(ws_client, auth)
    with connect(ws_client, token) as ws:
        assert ws.accepted_subprotocol == f"mapper.{token}"
        ws.send_bytes(b"RFB 003.008\n")
        assert ws.receive_bytes() == b"RFB 003.008\n"
        ws.send_bytes(b"hello")
        assert ws.receive_bytes() == b"HELLO"
    assert bytes(echo.received) == b"RFB 003.008\nhello"


def test_ws_token_is_single_use(ws_client, auth) -> None:
    start_solve()
    token = issue_token(ws_client, auth)
    with connect(ws_client, token):
        pass
    assert_rejected(connect(ws_client, token))


def test_ws_expired_token(ws_client, auth) -> None:
    start_solve()
    now = [0.0]
    ws_client.app.state.captcha_tokens = TokenStore(clock=lambda: now[0])
    token = issue_token(ws_client, auth)
    now[0] = 61.0
    assert_rejected(connect(ws_client, token))


def test_ws_without_any_credentials(ws_client) -> None:
    start_solve()
    assert_rejected(connect(ws_client))
    assert_rejected(connect(ws_client, "not-a-real-token"))


def test_ws_missing_or_foreign_origin(ws_client, auth) -> None:
    start_solve()
    assert_rejected(connect(ws_client, issue_token(ws_client, auth), headers={}))
    for origin in ("http://evil.example", "null", "http://testserver:9999", "file://testserver"):
        token = issue_token(ws_client, auth)
        assert_rejected(connect(ws_client, token, headers={"origin": origin}))


def test_ws_non_lan_client_is_rejected(settings, echo, auth) -> None:
    container = dataclasses.replace(settings, in_container=True, vnc_port=echo.port)
    with TestClient(create_app(container), client=("8.8.8.8", 50000)) as outsider:
        start_solve()
        url = f"/api/captcha/{SITE}/token"
        assert outsider.post(url, auth=auth, headers=ORIGIN).status_code == 403
        outsider.app.state.captcha_tokens._tokens["t"] = (SITE, 1e12)  # a valid token anyway
        assert_rejected(connect(outsider, "t"))


def test_ws_bad_host_header(ws_client, auth) -> None:
    start_solve()
    token = issue_token(ws_client, auth)
    headers = {"origin": "http://evil.example", "host": "evil.example"}
    assert_rejected(connect(ws_client, token, headers=headers))


def test_ws_without_pending_solve(ws_client) -> None:
    ws_client.app.state.captcha_tokens._tokens["t"] = (SITE, 1e12)  # a token, but no solve
    assert_rejected(connect(ws_client, "t"))


def test_ws_basic_auth_header_accepted_and_wrong_one_rejected(ws_client) -> None:
    start_solve()
    good = base64.b64encode(b"tester:test-password-123").decode()
    bad = base64.b64encode(b"tester:wrong-password-1").decode()
    with connect(ws_client, headers={**ORIGIN, "authorization": f"Basic {good}"}) as ws:
        ws.send_bytes(b"x")
        assert ws.receive_bytes() == b"X"
    assert_rejected(connect(ws_client, headers={**ORIGIN, "authorization": f"Basic {bad}"}))


def test_ws_only_one_viewer_per_site(ws_client, auth) -> None:
    start_solve()
    with connect(ws_client, issue_token(ws_client, auth)) as first:
        first.send_bytes(b"x")
        first.receive_bytes()
        assert_rejected(connect(ws_client, issue_token(ws_client, auth)))


def test_ws_closes_when_the_solve_ends(ws_client, auth) -> None:
    solve = registry.begin(SITE, "https://domoplius.lt", 600)
    with connect(ws_client, issue_token(ws_client, auth)) as ws:
        ws.send_bytes(b"x")
        ws.receive_bytes()
        registry.finish(solve)
        with pytest.raises(WebSocketDisconnect):
            while True:
                ws.receive_bytes()


def test_ws_oversized_frame_closes(ws_client, auth) -> None:
    start_solve()
    with connect(ws_client, issue_token(ws_client, auth)) as ws:
        ws.send_bytes(b"x" * (captcha_api.MAX_FRAME_BYTES + 1))
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_bytes()
    assert info.value.code == 1009


def test_ws_refused_outside_the_container(client: TestClient, auth) -> None:
    start_solve()
    assert_rejected(connect(client, issue_token(client, auth)))


def test_ws_failed_basic_logins_feed_the_lockout(ws_client, auth) -> None:
    start_solve()
    wrong = base64.b64encode(b"tester:nope-nope-nope").decode()
    bad = {**ORIGIN, "authorization": f"Basic {wrong}"}
    for _ in range(5):
        assert_rejected(connect(ws_client, headers=bad))
    assert ws_client.get("/", auth=auth).status_code == 429


# ---- VNC password, viewer slot race, log hygiene (M5 security review) -------------------------


def test_token_response_carries_the_vnc_password_only_there(ws_client, auth) -> None:
    registry.begin(SITE, "https://domoplius.lt", 600, vnc_password="Ab3dEf9h")
    body = ws_client.post(f"/api/captcha/{SITE}/token", auth=auth, headers=ORIGIN).json()
    assert body["vnc_password"] == "Ab3dEf9h"
    assert "Ab3dEf9h" not in ws_client.get("/api/captcha", auth=auth).text
    assert "Ab3dEf9h" not in repr(registry.get_pending(SITE))


def test_token_response_has_no_password_outside_the_container(client: TestClient, auth) -> None:
    registry.begin(SITE, "https://domoplius.lt", 600, vnc_password="Ab3dEf9h")
    body = client.post(f"/api/captcha/{SITE}/token", auth=auth, headers=ORIGIN).json()
    assert "vnc_password" not in body


def test_viewer_slot_is_reserved_before_the_vnc_connection_is_awaited(
    ws_client, auth, monkeypatch
) -> None:
    """Two simultaneous upgrades must not both pass the viewer check while the first one is
    still awaiting its VNC connection."""
    real = asyncio.open_connection

    async def slow_open(*args, **kwargs):
        await asyncio.sleep(0.5)
        return await real(*args, **kwargs)

    monkeypatch.setattr(captcha_api.asyncio, "open_connection", slow_open)
    start_solve()
    tokens = [issue_token(ws_client, auth), issue_token(ws_client, auth)]
    results: list[str] = []

    def attempt(token: str) -> None:
        try:
            with connect(ws_client, token) as ws:
                results.append("accepted")
                time.sleep(1.0)  # keep the first viewer connected
                ws.close()
        except WebSocketDisconnect:
            results.append("rejected")

    threads = [threading.Thread(target=attempt, args=(t,)) for t in tokens]
    threads[0].start()
    time.sleep(0.15)  # the first handshake is now inside slow_open
    threads[1].start()
    for t in threads:
        t.join(10)
    assert sorted(results) == ["accepted", "rejected"]


def test_viewer_slot_is_released_when_the_vnc_connection_fails(settings, auth) -> None:
    dead = dataclasses.replace(settings, in_container=True, vnc_port=1)  # nothing listens there
    with TestClient(create_app(dead), client=("127.0.0.1", 50000)) as c:
        start_solve()
        with pytest.raises(WebSocketDisconnect), connect(c, issue_token(c, auth)):
            pass
        assert captcha_api._viewers.get(SITE, 0) == 0


def test_site_names_are_logged_with_repr(ws_client, caplog) -> None:
    import logging

    caplog.set_level(logging.WARNING)
    with (
        pytest.raises(WebSocketDisconnect),
        ws_client.websocket_connect("/captcha/ws/evil%0Afake-line", headers=dict(ORIGIN)),
    ):
        pass
    messages = [r.getMessage() for r in caplog.records if "captcha_ws_rejected" in r.getMessage()]
    assert messages and all("\n" not in m for m in messages)


def test_wait_returns_promptly_when_the_stop_flag_turns_on() -> None:
    reg = SolveRegistry()
    solve = reg.begin("site", "https://x.lt/", 3600)
    stop = threading.Event()
    threading.Timer(0.1, stop.set).start()
    started = time.monotonic()
    assert reg.wait(solve, should_stop=stop.is_set) == "cancelled"
    assert time.monotonic() - started < 3
    assert reg.pending() == []


# ---- secret solve link (phones: no Basic credentials) ----------------------------------------


def link_headers(token: str) -> dict[str, str]:
    return {**ORIGIN, "x-solve-token": token}


def test_registry_link_token_lifecycle() -> None:
    reg = SolveRegistry()
    solve = reg.begin("a", "https://a.lt", 60)
    other = reg.begin("b", "https://b.lt", 60)
    assert len(solve.link_token) >= 43 and solve.link_token != other.link_token
    assert "link_token" not in repr(solve) and solve.link_token not in repr(solve)
    assert reg.link_token_valid("a", solve.link_token)
    assert not reg.link_token_valid("a", other.link_token)  # another site's token
    assert not reg.link_token_valid("a", "") and not reg.link_token_valid("zzz", solve.link_token)
    reg.done("a")
    assert not reg.link_token_valid("a", solve.link_token)  # dies with the solve
    reg.finish(other)
    assert not reg.link_token_valid("b", other.link_token)
    # a new solve for the same site gets a fresh token; the old one stays dead
    again = reg.begin("a", "https://a.lt", 60)
    assert reg.link_token_valid("a", again.link_token)
    assert not reg.link_token_valid("a", solve.link_token)


def test_registry_link_token_dies_on_timeout_and_cancel() -> None:
    now = [0.0]
    reg = SolveRegistry(clock=lambda: now[0])
    solve = reg.begin("a", "https://a.lt", 30)
    now[0] = 31.0
    reg.wait(solve)
    assert not reg.link_token_valid("a", solve.link_token)
    solve = reg.begin("c", "https://c.lt", 30)
    reg.cancel("c")
    assert not reg.link_token_valid("c", solve.link_token)


def test_list_gives_link_token_only_with_password_and_details_never(client, auth) -> None:
    solve = registry.begin(SITE, "https://domoplius.lt", 600)
    assert client.get("/api/captcha").status_code == 401
    (item,) = client.get("/api/captcha", auth=auth).json()
    assert item["link_token"] == solve.link_token
    # the link token does not open the list (it would hand out other sites' tokens)
    assert (
        client.get("/api/captcha", headers={"x-solve-token": solve.link_token}).status_code == 401
    )
    detail = client.get(f"/api/captcha/{SITE}", headers={"x-solve-token": solve.link_token})
    assert detail.status_code == 200 and "link_token" not in detail.json()


def test_valid_link_token_opens_exactly_the_solve_page_routes(client) -> None:
    solve = registry.begin(SITE, "https://domoplius.lt", 600)
    h = link_headers(solve.link_token)
    assert client.get(f"/api/captcha/{SITE}", headers=h).json()["site"] == SITE
    body = client.post(f"/api/captcha/{SITE}/token", headers=h).json()
    assert len(body["token"]) >= 43
    assert client.post(f"/api/captcha/{SITE}/done", headers=h).json() == {"status": "done"}


def test_link_token_can_cancel(client) -> None:
    solve = registry.begin(SITE, "https://domoplius.lt", 600)
    resp = client.post(f"/api/captcha/{SITE}/cancel", headers=link_headers(solve.link_token))
    assert resp.status_code == 200
    assert registry.get_pending(SITE) is None


def test_link_token_dies_when_the_solve_finishes(client) -> None:
    solve = registry.begin(SITE, "https://domoplius.lt", 600)
    h = link_headers(solve.link_token)
    registry.done(SITE)
    assert client.get(f"/api/captcha/{SITE}", headers=h).status_code == 404
    assert client.post(f"/api/captcha/{SITE}/token", headers=h).status_code == 404


def test_link_token_of_another_site_is_rejected(client) -> None:
    mine = registry.begin(SITE, "https://domoplius.lt", 600)
    other = registry.begin("aruodas", "https://aruodas.lt", 600)
    resp = client.post("/api/captcha/aruodas/done", headers=link_headers(mine.link_token))
    assert resp.status_code == 401 and "www-authenticate" not in resp.headers
    assert registry.get_pending("aruodas") is other


def test_link_token_does_not_open_anything_else(client) -> None:
    solve = registry.begin(SITE, "https://domoplius.lt", 600)
    h = link_headers(solve.link_token)
    for method, path in [
        ("GET", "/"),
        ("GET", "/api/listings"),
        ("GET", "/api/area"),
        ("POST", "/api/runs"),
        ("GET", "/static/js/map.js"),
        ("GET", "/static/index.html"),
        ("DELETE", f"/api/captcha/{SITE}/done"),
        ("GET", f"/api/captcha/{SITE}/token"),  # wrong method for that route
        ("POST", f"/api/captcha/{SITE}"),
        ("GET", f"/api/captcha/{SITE}/extra/x"),
    ]:
        assert client.request(method, path, headers=h).status_code == 401, (method, path)


def test_public_page_and_novnc_assets_only(client) -> None:
    assert client.get(f"/captcha/{SITE}").status_code == 200
    assert client.get("/static/js/captcha.js").status_code == 200
    assert client.get("/static/css/app.css").status_code == 200
    assert client.get("/static/vendor/novnc-1.7.0/core/rfb.js").status_code == 200
    assert client.get("/captcha/bad.site").status_code == 401
    assert client.get("/static/js/status.js").status_code == 401
    assert client.get("/static/vendor/leaflet-1.9.4/leaflet.js").status_code == 401
    assert client.post(f"/captcha/{SITE}", headers=ORIGIN).status_code == 401


def test_link_token_post_still_needs_same_origin(client) -> None:
    solve = registry.begin(SITE, "https://domoplius.lt", 600)
    resp = client.post(f"/api/captcha/{SITE}/done", headers={"x-solve-token": solve.link_token})
    assert resp.status_code == 403
    assert registry.get_pending(SITE) is not None


def test_bad_link_tokens_count_as_failed_logins(client, auth) -> None:
    registry.begin(SITE, "https://domoplius.lt", 600)
    for _ in range(5):
        r = client.get(f"/api/captcha/{SITE}", headers={"x-solve-token": "guess"})
        assert r.status_code == 401
    assert client.get(f"/api/captcha/{SITE}", headers={"x-solve-token": "guess"}).status_code == 429
    assert client.get("/", auth=auth).status_code == 429  # same IP: locked out for everything


def test_stale_token_with_valid_password_is_not_a_failure(client, auth) -> None:
    for _ in range(6):
        client.get(f"/api/captcha/{SITE}", auth=auth, headers={"x-solve-token": "stale"})
    assert client.get("/api/captcha", auth=auth).status_code == 200


def test_websocket_with_link_token_flow(ws_client: TestClient, echo: EchoServer) -> None:
    solve = registry.begin(SITE, "https://domoplius.lt", 600, vnc_password="pw")
    h = link_headers(solve.link_token)
    body = ws_client.post(f"/api/captcha/{SITE}/token", headers=h).json()
    assert body["vnc_password"] == "pw"
    with connect(ws_client, body["token"]) as ws:
        ws.send_bytes(b"abc")
        assert ws.receive_bytes() == b"ABC"
    # the link token itself is not a websocket credential
    assert_rejected(connect(ws_client, solve.link_token))
    # and after the solve ends, no new viewer token can be issued
    registry.done(SITE)
    assert ws_client.post(f"/api/captcha/{SITE}/token", headers=h).status_code == 404


def test_stale_tab_polling_after_the_solve_never_locks_the_ip_out(client, auth) -> None:
    solve = registry.begin(SITE, "https://domoplius.lt", 600)
    h = {"x-solve-token": solve.link_token}
    registry.done(SITE)
    for _ in range(12):  # a forgotten tab polls every 5 s
        assert client.get(f"/api/captcha/{SITE}", headers=h).status_code == 404
    assert client.get("/api/captcha", auth=auth).status_code == 200  # not locked out


def test_wrong_token_while_a_solve_is_pending_still_counts(client) -> None:
    registry.begin(SITE, "https://domoplius.lt", 600)
    codes = [
        client.get(f"/api/captcha/{SITE}", headers={"x-solve-token": "bad"}).status_code
        for _ in range(6)
    ]
    assert codes == [401] * 5 + [429]


def test_websocket_with_a_valid_one_time_token_works_while_locked_out(
    ws_client: TestClient,
) -> None:
    solve = registry.begin(SITE, "https://domoplius.lt", 600)
    token = ws_client.post(
        f"/api/captcha/{SITE}/token", headers=link_headers(solve.link_token)
    ).json()["token"]
    throttle = ws_client.app.state.auth_throttle
    for _ in range(5):
        throttle.record_failure("127.0.0.1")
    assert throttle.retry_after("127.0.0.1")
    with connect(ws_client, token) as ws:
        ws.send_bytes(b"x")
        assert ws.receive_bytes() == b"X"


def test_trailing_newline_does_not_match_the_exemptions() -> None:
    from app.security import _SOLVE_API, SOLVE_PAGE

    assert SOLVE_PAGE.fullmatch(f"/captcha/{SITE}")
    assert SOLVE_PAGE.fullmatch(f"/captcha/{SITE}\n") is None
    assert _SOLVE_API.fullmatch(f"/api/captcha/{SITE}/done")
    assert _SOLVE_API.fullmatch(f"/api/captcha/{SITE}/done\n") is None
    assert _SOLVE_API.fullmatch(f"/api/captcha/{SITE}\n") is None


def test_wrong_password_with_solve_token_is_no_uncounted_oracle(client, auth) -> None:
    h = {"x-solve-token": "whatever"}
    bad = ("admin", "wrong-password")
    codes = [client.get(f"/api/captcha/{SITE}", auth=bad, headers=h).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]


def test_no_pending_404_has_the_same_body_as_the_route(client, auth) -> None:
    shortcut = client.get(f"/api/captcha/{SITE}", headers={"x-solve-token": "stale"})
    real = client.get(f"/api/captcha/{SITE}", auth=auth)
    assert shortcut.status_code == real.status_code == 404
    assert shortcut.json() == real.json()
