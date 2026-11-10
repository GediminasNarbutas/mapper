"""Network and request security, applied to every response by one middleware.

Order of checks (cheapest/most restrictive first):
1. client IP must be loopback / private / link-local            -> 403
2. HTTP Basic auth, except GET /health                          -> 401
3. same-origin check on state-changing methods (CSRF defense)   -> 403
Security headers are added to every response, including the errors above.

This is done in a middleware rather than a FastAPI dependency so that it also covers
mounted static files and any route added later: nothing can forget to opt in.
"""

import base64
import binascii
import ipaddress
import logging
import secrets
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from app.settings import Settings

# Exactly as specified in .claude/rules/security.md.
CSP = (
    "default-src 'self'; img-src 'self' https://*.tile.openstreetmap.org data:; "
    "connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "SAMEORIGIN",
}
MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# A 200-vertex polygon is under 10 KB; nothing this app accepts is anywhere near 64 KB.
MAX_BODY_BYTES = 64 * 1024

logger = logging.getLogger(__name__)


def is_lan_address(host: str | None) -> bool:
    """True for loopback, RFC1918 private and link-local addresses. Anything else (or a
    non-IP host string) is rejected."""
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    # An IPv4-mapped IPv6 address (::ffff:1.2.3.4) must be judged by its IPv4 part.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or ip.is_link_local


def credentials_ok(authorization: str | None, settings: Settings) -> bool:
    if not authorization:
        return False
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        user, sep, password = base64.b64decode(token.strip(), validate=True).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return False
    if not sep:
        return False
    # Evaluate both comparisons (no short-circuit) so timing doesn't reveal which was wrong.
    user_ok = secrets.compare_digest(user.encode(), settings.app_user.encode())
    pass_ok = secrets.compare_digest(password.encode(), settings.app_password.encode())
    return user_ok and pass_ok


def is_same_origin(request: Request) -> bool:
    """Origin (or, failing that, Referer) must point at the Host the request was sent to.
    Browsers always send Origin on cross-site POSTs, so a request with neither header is
    not a browser form/fetch and is rejected too."""
    source = request.headers.get("origin") or request.headers.get("referer")
    host = request.headers.get("host")
    if not source or not host:
        return False
    return urlsplit(source).netloc == host


def body_size_error(request: Request) -> JSONResponse | None:
    """Reject request bodies larger than MAX_BODY_BYTES before anything reads them.
    Requires Content-Length: our own frontend always sends it (fetch with a string body),
    and refusing chunked uploads means a client can't stream an unbounded body past us."""
    length = request.headers.get("content-length")
    if length is None:
        if request.headers.get("transfer-encoding"):
            return JSONResponse({"detail": "Content-Length required"}, status_code=411)
        return None  # no body at all
    if not length.isdigit() or int(length) > MAX_BODY_BYTES:
        return JSONResponse({"detail": "Request body too large"}, status_code=413)
    return None


def install_security(app: FastAPI, settings: Settings) -> None:
    @app.middleware("http")
    async def security_middleware(request: Request, call_next) -> Response:
        client_host = request.client.host if request.client else None
        response: Response
        if not is_lan_address(client_host):
            response = JSONResponse({"detail": "Forbidden"}, status_code=403)
        elif not (request.method == "GET" and request.url.path == "/health") and not (
            credentials_ok(request.headers.get("authorization"), settings)
        ):
            response = JSONResponse(
                {"detail": "Unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="mapper"'},
            )
        elif request.method in MUTATING_METHODS and not is_same_origin(request):
            response = JSONResponse({"detail": "Cross-origin request rejected"}, status_code=403)
        elif request.method in MUTATING_METHODS and (size_error := body_size_error(request)):
            response = size_error
        else:
            try:
                response = await call_next(request)
            except Exception:
                # Without this, Starlette's outer error handler builds the 500 and it would
                # leave without the security headers below. Log, never echo, the error.
                logger.exception("event=unhandled_error path=%s", request.url.path)
                response = JSONResponse({"detail": "Internal Server Error"}, status_code=500)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response
