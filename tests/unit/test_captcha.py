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
    assert client.get(f"/captcha/{SITE}").status_code == 401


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
