"""Network and request security, applied to every response by one middleware.

Order of checks (cheapest/most restrictive first):
1. client IP must be loopback / private / link-local            -> 403
2. Host header must be in ALLOWED_HOSTS (DNS rebinding)         -> 400
3. per-IP lockout after repeated failed logins                  -> 429
4. HTTP Basic auth, except GET /health and the solve-link exemptions below  -> 401
5. same-origin check on state-changing methods (CSRF defense)   -> 403
Security headers are added to every response, including the errors above.

Solve-link exemption (the only way in without the password): a phone opening the Discord link
`/captcha/<site>#t=<token>` cannot be asked to log in. So the solve page shell and its static
assets are public (they hold no secrets: just code), and the page's own API calls (details,
viewer token + VNC password, done, cancel) are allowed when they carry the header
`X-Solve-Token` matching the link token of the solve pending for that site. The token travels in
the URL fragment, which browsers never send, so it is in no access log; see `solve_link_site`.
A wrong token counts as a failed login. Everything else still needs the password.

This is done in a middleware rather than a FastAPI dependency so that it also covers
mounted static files and any route added later: nothing can forget to opt in.
"""

import base64
import binascii
import ipaddress
import logging
import re
import secrets
import time
from collections import deque
from collections.abc import Callable
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from app.scraping.captcha import registry
from app.settings import Settings

# Exactly as specified in .claude/rules/security.md.
CSP = (
    "default-src 'self'; img-src 'self' https://tile.openstreetmap.org data:; "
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

# Failed-login lockout: this many wrong passwords from one IP within the window locks that IP
# out (429, even for the right password) for LOCKOUT_S. Behind Docker NAT every LAN client may
# share one source IP; for a single-household tool that trade-off is fine.
AUTH_MAX_FAILURES = 5
AUTH_WINDOW_S = 300.0
AUTH_LOCKOUT_S = 300.0
AUTH_MAX_TRACKED_IPS = 1024  # bound on memory if someone sprays from many addresses

# Solve-link exemptions. Page shell + only the static files the solve page loads (no secrets).
SOLVE_PAGE = re.compile(r"/captcha/[a-z0-9_-]{1,40}")
SOLVE_STATIC_PREFIXES = (
    "/static/css/",
    "/static/vendor/novnc-1.7.0/",
)
SOLVE_STATIC_FILES = ("/static/js/captcha.js",)
# The solve page's own API: GET details, POST token / done / cancel (all for one site).
_SOLVE_API = re.compile(r"/api/captcha/([a-z0-9_-]{1,40})(?:/(token|done|cancel))?")
SOLVE_TOKEN_HEADER = "x-solve-token"  # noqa: S105 - a header name, not a secret

logger = logging.getLogger(__name__)


def is_solve_page_request(request: Request) -> bool:
    """Public, secret-free solve page shell and its static assets (GET only)."""
    if request.method != "GET":
        return False
    path = request.url.path
    if SOLVE_PAGE.fullmatch(path) or path in SOLVE_STATIC_FILES:
        return True
    return path.startswith(SOLVE_STATIC_PREFIXES) and ".." not in path


def solve_link_site(request: Request) -> str | None:
    """Site named by a solve-page API request (right method and path), else None."""
    match = _SOLVE_API.fullmatch(request.url.path)
    if match is None:
        return None
    wants_post = match.group(2) is not None
    if request.method != ("POST" if wants_post else "GET"):
        return None
    return match.group(1)


class AuthThrottle:
    """In-memory per-IP failed-login counter. Clock is injectable for tests."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}
        self._locked_until: dict[str, float] = {}

    def retry_after(self, ip: str) -> int:
        """Seconds the IP is still locked out (0 = free to try)."""
        until = self._locked_until.get(ip)
        if until is None:
            return 0
        remaining = until - self._clock()
        if remaining <= 0:
            del self._locked_until[ip]
            self._failures.pop(ip, None)
            return 0
        return int(remaining) + 1

    def record_failure(self, ip: str) -> None:
        now = self._clock()
        if ip not in self._failures and len(self._failures) >= AUTH_MAX_TRACKED_IPS:
            self._evict(now)
        attempts = self._failures.setdefault(ip, deque())
        attempts.append(now)
        while attempts and now - attempts[0] > AUTH_WINDOW_S:
            attempts.popleft()
        if len(attempts) >= AUTH_MAX_FAILURES:
            self._locked_until[ip] = now + AUTH_LOCKOUT_S

    def record_success(self, ip: str) -> None:
        self._failures.pop(ip, None)

    def _evict(self, now: float) -> None:
        """Make room: drop IPs whose failures all aged out, else the oldest tracked IP."""
        for ip in [i for i, a in self._failures.items() if now - a[-1] > AUTH_WINDOW_S]:
            self._failures.pop(ip, None)
            self._locked_until.pop(ip, None)
        if len(self._failures) >= AUTH_MAX_TRACKED_IPS:
            oldest = next(iter(self._failures))  # dicts keep insertion order
            self._failures.pop(oldest, None)
            self._locked_until.pop(oldest, None)


# A Host header is a hostname or IPv4 (letters, digits, dot, hyphen) or a bracketed IPv6 literal,
# then an optional :port. Anything else (user@host, spaces, slashes...) is not a Host header and
# urlsplit would parse it differently from other software, so it is refused outright.
_HOST_SYNTAX = re.compile(r"^(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?$")


def host_allowed(host_header: str | None, settings: Settings) -> bool:
    """Host header (port ignored, case-insensitive) must be on the allow-list. An attacker's
    page on evil.example that rebinds its DNS to our LAN IP still sends Host: evil.example."""
    if not host_header or not _HOST_SYNTAX.match(host_header):
        return False
    try:
        name = urlsplit("//" + host_header).hostname  # handles "[::1]:8080" and "host:8080"
    except ValueError:
        return False
    return name is not None and name.lower() in settings.allowed_hosts


# Spelled out instead of ip.is_private: that property follows the IANA special-purpose registry,
# which changes between Python versions and includes ranges that are not a home LAN (benchmarking
# 198.18.0.0/15, documentation nets, 192.0.0.0/29, ...).
LAN_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)


def is_lan_address(host: str | None) -> bool:
    """True for loopback, RFC1918 / unique-local and link-local addresses (LAN_NETWORKS). Anything
    else (or a non-IP host string) is rejected."""
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    # An IPv4-mapped IPv6 address (::ffff:1.2.3.4) must be judged by its IPv4 part.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in network for network in LAN_NETWORKS if network.version == ip.version)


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
    # Shared with the WebSocket handler, which cannot go through the HTTP middleware.
    app.state.auth_throttle = throttle = AuthThrottle()

    @app.middleware("http")
    async def security_middleware(request: Request, call_next) -> Response:
        client_host = request.client.host if request.client else None
        response: Response
        needs_auth = not (
            (request.method == "GET" and request.url.path == "/health")
            or is_solve_page_request(request)
        )
        authorization = request.headers.get("authorization")
        # The header means something only on the solve page's own routes; elsewhere it is ignored.
        solve_site = solve_link_site(request)
        solve_token = request.headers.get(SOLVE_TOKEN_HEADER) if solve_site else None
        link_ok = solve_site is not None and registry.link_token_valid(
            solve_site, solve_token or ""
        )
        if link_ok:
            needs_auth = False  # a valid link token stands in for the password on this route
        ip = client_host or ""
        if not is_lan_address(client_host):
            response = JSONResponse({"detail": "Forbidden"}, status_code=403)
        elif not host_allowed(request.headers.get("host"), settings):
            # Logged so a name missing from ALLOWED_HOSTS is visible in the log, not just in the
            # browser. repr() + truncation: the header is client-controlled text.
            logger.warning(
                "event=host_rejected host=%r ip=%s", (request.headers.get("host") or "")[:100], ip
            )
            response = JSONResponse({"detail": "Host not allowed"}, status_code=400)
        elif needs_auth and (wait := throttle.retry_after(ip)):
            response = JSONResponse(
                {"detail": "Too many failed logins"},
                status_code=429,
                headers={"Retry-After": str(wait)},
            )
        elif needs_auth and not credentials_ok(authorization, settings):
            # A request with no Authorization header is just the browser's first try before it
            # shows the login prompt; only an actual wrong password (or wrong solve token)
            # counts as a failure.
            if (
                solve_token is not None
                and not authorization
                and registry.get_pending(solve_site or "") is None
            ):
                # The solve ended (an old tab still polling): not an attack, so no failure is
                # recorded; otherwise a forgotten tab would lock its own IP out forever.
                # Same body as the route's own 404, so it tells nothing more than the route does.
                response = JSONResponse(
                    {"detail": "No pending solve for this site"}, status_code=404
                )
                for name, value in SECURITY_HEADERS.items():
                    response.headers[name] = value
                return response
            headers = {"WWW-Authenticate": 'Basic realm="mapper"'}
            if authorization or solve_token is not None:
                throttle.record_failure(ip)
                logger.warning("event=login_failed ip=%s path=%s", ip, request.url.path)
            if solve_token is not None:
                headers = {}  # no login prompt popping up over the solve page
            response = JSONResponse({"detail": "Unauthorized"}, status_code=401, headers=headers)
        elif request.method in MUTATING_METHODS and not is_same_origin(request):
            response = JSONResponse({"detail": "Cross-origin request rejected"}, status_code=403)
        elif request.method in MUTATING_METHODS and (size_error := body_size_error(request)):
            response = size_error
        else:
            if needs_auth:  # not for link tokens: only a real login clears the failure count
                throttle.record_success(ip)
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
