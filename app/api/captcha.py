"""Manual CAPTCHA solving: pending-solve API, the solve page, and the WebSocket -> VNC proxy.

The WebSocket is the sensitive part. Starlette runs the HTTP security middleware only for HTTP
requests, so `authorize_websocket` repeats every check itself (client IP, Host allow-list,
Origin, failed-login lockout, credentials). Browsers cannot attach an Authorization header to
`new WebSocket(...)`, so the page first POSTs /api/captcha/<site>/token (a normal route, covered
by the middleware: Basic auth + same-origin) and offers the returned one-time token as a
WebSocket subprotocol (kept out of the URL and thus out of access logs). The same response carries
the per-solve VNC password, which noVNC needs to log in to x11vnc (see scraping/display.py).

Phones cannot log in, so the solve page can also be opened with a secret link
`/captcha/<site>#t=<link_token>` (Discord message, status panel). The token sits in the URL
FRAGMENT on purpose: browsers never send fragments, so it cannot appear in uvicorn's access log,
proxies or Referer headers. The page JS reads location.hash and sends it as `X-Solve-Token` on its
API calls; app/security.py accepts that header in place of Basic auth for exactly this page's
routes (details, token, done, cancel), only while that solve is pending. The WebSocket needs no
link token itself: it is opened with the one-time subprotocol token the token route issues.
"""

import asyncio
import logging
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse
from starlette.websockets import WebSocketDisconnect, WebSocketState

from app.scraping.captcha import registry
from app.security import credentials_ok, host_allowed, is_lan_address
from app.settings import Settings

logger = logging.getLogger(__name__)
router = APIRouter()

STATIC_DIR = Path(__file__).parents[1] / "web" / "static"
TOKEN_TTL_S = 60.0
TOKEN_SUBPROTOCOL_PREFIX = "mapper."  # noqa: S105 - a label, not a secret
MAX_TOKENS = 16  # outstanding tokens; bounds memory if something spams the endpoint
MAX_FRAME_BYTES = (
    64 * 1024
)  # largest client->VNC message we forward (keystrokes, clicks, clipboard)
VNC_READ_CHUNK = 64 * 1024
VIEWERS_PER_SITE = 1
CLOSE_POLICY = 1008
CLOSE_TOO_BIG = 1009
_SITE = re.compile(r"^[a-z0-9_-]{1,40}$")

# Sites with a viewer connected right now (all access is from the event loop thread).
_viewers: dict[str, int] = {}


class TokenStore:
    """Short-lived single-use tokens, one per issue, bound to a site. Clock is injectable."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._tokens: dict[str, tuple[str, float]] = {}  # token -> (site, expires_at)

    def issue(self, site: str) -> str:
        now = self._clock()
        self._tokens = {t: v for t, v in self._tokens.items() if v[1] > now}
        while len(self._tokens) >= MAX_TOKENS:
            del self._tokens[next(iter(self._tokens))]  # drop the oldest
        token = secrets.token_urlsafe(32)
        self._tokens[token] = (site, now + TOKEN_TTL_S)
        return token

    def consume(self, site: str, token: str) -> bool:
        """True once per valid token. The token is deleted whether or not it matches the site,
        so a stolen-site-name guess cannot be retried with the same token."""
        match = None
        for known in self._tokens:
            # Compare against every stored token (no early exit on the first match).
            if secrets.compare_digest(known.encode(), token.encode()):
                match = known
        if match is None:
            return False
        stored_site, expires_at = self._tokens.pop(match)
        return stored_site == site and expires_at > self._clock()


def _same_origin(websocket: WebSocket) -> bool:
    """Origin is mandatory (browsers always send it on WebSocket handshakes) and must be this
    very host: blocks cross-site WebSocket hijacking from any other web page."""
    origin = websocket.headers.get("origin")
    host = websocket.headers.get("host")
    if not origin or not host:
        return False
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and parts.netloc == host


def _offered_token(websocket: WebSocket) -> tuple[str, str] | None:
    """(token, subprotocol-to-echo) from the offered subprotocols, if any carries one."""
    for proto in websocket.scope.get("subprotocols", []):
        if proto.startswith(TOKEN_SUBPROTOCOL_PREFIX):
            return proto[len(TOKEN_SUBPROTOCOL_PREFIX) :], proto
    return None


def authorize_websocket(websocket: WebSocket, site: str) -> tuple[bool, str | None, str]:
    """Run all checks. Returns (allowed, subprotocol to echo, reason-if-denied)."""
    settings: Settings = websocket.app.state.settings
    throttle = websocket.app.state.auth_throttle
    ip = websocket.client.host if websocket.client else ""
    if not is_lan_address(ip):
        return False, None, "client not on LAN"
    if not host_allowed(websocket.headers.get("host"), settings):
        return False, None, "host not allowed"
    if not _same_origin(websocket):
        return False, None, "origin missing or foreign"
    # The page's token is checked first (browsers also attach cached Basic credentials to a
    # same-origin upgrade; whichever way, an offered subprotocol must be echoed or the browser
    # drops the connection).
    offered = _offered_token(websocket)
    subprotocol = offered[1] if offered else None
    authorization = websocket.headers.get("authorization")
    if offered is not None:
        tokens: TokenStore = websocket.app.state.captcha_tokens
        # A valid one-time token was issued behind auth or a link token, so it also works for a
        # locked-out IP (a forgotten stale tab must not block the live one).
        if not _SITE.fullmatch(site) or not tokens.consume(site, offered[0]):
            return False, None, "no valid token"
    elif throttle.retry_after(ip):
        return False, None, "locked out"
    elif authorization:
        if not credentials_ok(authorization, settings):
            throttle.record_failure(ip)
            return False, None, "bad credentials"
        throttle.record_success(ip)
    else:
        return False, None, "no credentials"
    if not settings.in_container:
        return False, None, "no VNC display outside the container"
    if not _SITE.fullmatch(site) or registry.get_pending(site) is None:
        return False, None, "no pending solve"
    if _viewers.get(site, 0) >= VIEWERS_PER_SITE:
        return False, None, "viewer already connected"
    return True, subprotocol, ""  # the caller reserves the viewer slot, with no await in between


async def _pump_ws_to_vnc(websocket: WebSocket, writer: asyncio.StreamWriter) -> None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        data = message.get("bytes")
        if data is None:  # RFB is binary; a text frame means a confused or hostile client
            await websocket.close(code=CLOSE_POLICY)
            return
        if len(data) > MAX_FRAME_BYTES:
            await websocket.close(code=CLOSE_TOO_BIG)
            return
        writer.write(data)
        await writer.drain()


async def _pump_vnc_to_ws(websocket: WebSocket, reader: asyncio.StreamReader) -> None:
    while data := await reader.read(VNC_READ_CHUNK):
        await websocket.send_bytes(data)


async def _until_solve_ends(site: str) -> None:
    while registry.get_pending(site) is not None:
        await asyncio.sleep(0.5)


@router.websocket("/captcha/ws/{site}")
async def captcha_ws(websocket: WebSocket, site: str) -> None:
    allowed, subprotocol, reason = authorize_websocket(websocket, site)
    if not allowed:
        logger.warning("event=captcha_ws_rejected site=%r reason=%s", site[:40], reason)
        await websocket.close(code=CLOSE_POLICY)  # before accept: the handshake gets HTTP 403
        return
    settings: Settings = websocket.app.state.settings
    # Reserve the slot NOW, synchronously after the check in authorize_websocket: awaiting the
    # VNC connection first would let a second upgrade slip through the same check.
    _viewers[site] = _viewers.get(site, 0) + 1
    writer: asyncio.StreamWriter | None = None
    try:
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", settings.vnc_port)
        except OSError:
            logger.warning("event=captcha_ws_no_vnc site=%r", site)
            await websocket.close(code=1011)
            return
        await websocket.accept(subprotocol=subprotocol)
        tasks = [
            asyncio.create_task(_pump_ws_to_vnc(websocket, writer)),
            asyncio.create_task(_pump_vnc_to_ws(websocket, reader)),
            asyncio.create_task(_until_solve_ends(site)),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except WebSocketDisconnect:
        pass
    finally:
        _viewers[site] = _viewers.get(site, 1) - 1
        if writer is not None:
            writer.close()
        if websocket.client_state == WebSocketState.CONNECTED:
            try:
                await websocket.close()
            except RuntimeError:
                pass  # already closed by the peer


# ---- plain HTTP (covered by the security middleware) -----------------------------------------


def _pending_or_404(site: str) -> Any:
    solve = registry.get_pending(site) if _SITE.fullmatch(site) else None
    if solve is None:
        raise HTTPException(status_code=404, detail="No pending solve for this site")
    return solve


@router.get("/captcha/{site}", include_in_schema=False)
def captcha_page(site: str) -> FileResponse:
    # The page is static; it reads the site from its own URL and asks /api/captcha for details.
    return FileResponse(STATIC_DIR / "captcha.html")


def _describe(request: Request, solve: Any, with_link_token: bool = False) -> dict[str, Any]:
    info: dict[str, Any] = {
        "site": solve.site,
        "host": solve.host,
        "seconds_left": round(registry.seconds_left(solve)),
        "mode": "vnc" if request.app.state.settings.in_container else "host",
    }
    if with_link_token:
        info["link_token"] = solve.link_token  # only the password-authenticated list gets this
    return info


@router.get("/api/captcha")
def list_pending(request: Request) -> list[dict[str, Any]]:
    # Basic auth only (the link-token exemption does not cover this route): the UI builds its
    # "Solve CAPTCHA" links with the token from here.
    return [_describe(request, s, with_link_token=True) for s in registry.pending()]


@router.get("/api/captcha/{site}")
def pending_one(site: str, request: Request) -> dict[str, Any]:
    """The solve page's own details call (works with a link token, returns no secrets)."""
    return _describe(request, _pending_or_404(site))


@router.post("/api/captcha/{site}/done")
def solve_done(site: str) -> dict[str, str]:
    _pending_or_404(site)
    registry.done(site)
    return {"status": "done"}


@router.post("/api/captcha/{site}/cancel")
def solve_cancel(site: str) -> dict[str, str]:
    _pending_or_404(site)
    registry.cancel(site)
    return {"status": "cancelled"}


@router.post("/api/captcha/{site}/token")
def issue_token(site: str, request: Request) -> dict[str, Any]:
    solve = _pending_or_404(site)
    body: dict[str, Any] = {
        "token": request.app.state.captcha_tokens.issue(site),
        "expires_in": int(TOKEN_TTL_S),
    }
    # The VNC password goes only to the authenticated page (never into a URL, the list endpoint
    # or the logs); noVNC answers x11vnc's password challenge with it.
    if solve.vnc_password and request.app.state.settings.in_container:
        body["vnc_password"] = solve.vnc_password
    return body
