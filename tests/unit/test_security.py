import base64

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.security import CSP, SECURITY_HEADERS, is_lan_address
from app.settings import Settings


def test_health_is_open(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_no_credentials_is_401(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Basic")


def test_wrong_credentials_is_401(client: TestClient) -> None:
    assert client.get("/", auth=("tester", "wrong-password-1")).status_code == 401
    assert client.get("/", auth=("nobody", "test-password-123")).status_code == 401


def test_malformed_authorization_is_401(client: TestClient) -> None:
    assert client.get("/", headers={"Authorization": "Basic !!!notbase64"}).status_code == 401
    assert client.get("/", headers={"Authorization": "Bearer abc"}).status_code == 401
    nocolon = base64.b64encode(b"tester").decode()
    assert client.get("/", headers={"Authorization": f"Basic {nocolon}"}).status_code == 401


def test_correct_credentials_serve_index(client: TestClient, auth: tuple[str, str]) -> None:
    r = client.get("/", auth=auth)
    assert r.status_code == 200
    assert "Mapper" in r.text


def test_unknown_path_requires_auth(client: TestClient) -> None:
    # Auth must run before routing, so probing paths reveals nothing.
    assert client.get("/nope").status_code == 401


@pytest.mark.parametrize(
    ("host", "allowed"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("10.1.2.3", True),
        ("172.17.0.1", True),
        ("192.168.1.50", True),
        ("169.254.1.1", True),
        ("::ffff:192.168.1.5", True),
        ("10.255.255.255", True),
        ("172.16.0.1", True),
        ("172.31.255.255", True),
        ("127.5.5.5", True),
        ("fd12:3456::1", True),
        ("fe80::1", True),
        ("172.15.0.1", False),
        ("172.32.0.1", False),
        ("100.64.0.1", False),  # carrier-grade NAT is not our LAN
        ("198.18.0.1", False),  # benchmarking range: ip.is_private says True, we say no
        ("192.0.2.1", False),  # documentation range, same
        ("::", False),
        ("fec0::1", False),  # deprecated site-local
        ("8.8.8.8", False),
        ("2001:4860:4860::8888", False),
        ("::ffff:8.8.8.8", False),
        ("testclient", False),
        ("", False),
        (None, False),
    ],
)
def test_is_lan_address(host: str | None, allowed: bool) -> None:
    assert is_lan_address(host) is allowed


def test_public_client_ip_is_403(settings: Settings, auth: tuple[str, str]) -> None:
    with TestClient(create_app(settings), client=("8.8.8.8", 1234)) as c:
        assert c.get("/health").status_code == 403
        assert c.get("/", auth=auth).status_code == 403


def test_private_client_ip_is_allowed(settings: Settings) -> None:
    with TestClient(create_app(settings), client=("192.168.1.20", 1234)) as c:
        assert c.get("/health").status_code == 200


def test_security_headers_on_success_and_errors(client: TestClient, auth: tuple[str, str]) -> None:
    for r in (client.get("/health"), client.get("/"), client.get("/", auth=auth)):
        for name, value in SECURITY_HEADERS.items():
            assert r.headers[name] == value
    assert "default-src 'self'" in CSP
    assert client.get("/health").headers["referrer-policy"] == "no-referrer"


def test_cross_origin_post_is_403(client: TestClient, auth: tuple[str, str]) -> None:
    r = client.post("/", auth=auth, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_cross_origin_referer_is_403(client: TestClient, auth: tuple[str, str]) -> None:
    r = client.post("/", auth=auth, headers={"Referer": "http://evil.example/page"})
    assert r.status_code == 403


def test_post_without_origin_or_referer_is_403(client: TestClient, auth: tuple[str, str]) -> None:
    assert client.post("/", auth=auth).status_code == 403


def test_same_origin_post_passes_the_check(client: TestClient, auth: tuple[str, str]) -> None:
    # "/" has no POST handler, so reaching 405 proves the origin check let it through.
    r = client.post("/", auth=auth, headers={"Origin": "http://testserver"})
    assert r.status_code == 405


def test_get_needs_no_origin(client: TestClient, auth: tuple[str, str]) -> None:
    assert client.get("/", auth=auth).status_code == 200


def test_unhandled_error_still_has_security_headers(settings, auth) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app(settings)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("secret detail must not leak")

    with TestClient(app, client=("127.0.0.1", 50000), raise_server_exceptions=False) as c:
        r = c.get("/boom", auth=auth)
    assert r.status_code == 500
    assert "secret detail" not in r.text
    assert r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "SAMEORIGIN"


def test_oversized_body_is_413(client: TestClient, auth: tuple[str, str]) -> None:
    r = client.post(
        "/api/area/revert/1",
        content=b"x" * (64 * 1024 + 1),
        auth=auth,
        headers={"Origin": "http://testserver"},
    )
    assert r.status_code == 413


def test_chunked_body_without_length_is_411(client: TestClient, auth: tuple[str, str]) -> None:
    def chunks():
        yield b"{}"

    r = client.post(
        "/api/area/revert/1", content=chunks(), auth=auth, headers={"Origin": "http://testserver"}
    )
    assert r.status_code == 411


# ---- Host allow-list and failed-login lockout (M5) -----------------------------------------


@pytest.mark.parametrize(
    "host", ["evil.example", "evil.example:8080", "", "127.0.0.1.evil.example"]
)
def test_unknown_host_header_is_400(client: TestClient, auth: tuple[str, str], host: str) -> None:
    assert client.get("/health", headers={"Host": host}).status_code == 400
    assert client.get("/", auth=auth, headers={"Host": host}).status_code == 400


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:8081", "LOCALHOST:8080", "testserver"])
def test_listed_host_names_pass_with_or_without_port(client: TestClient, host: str) -> None:
    assert client.get("/health", headers={"Host": host}).status_code == 200


def test_allowed_hosts_setting_parsing() -> None:
    from app.settings import load_settings

    base = {"APP_USER": "u", "APP_PASSWORD": "x" * 12}
    assert load_settings(base).allowed_hosts == ("127.0.0.1", "localhost")
    lan = load_settings(
        {**base, "LAN_BIND_IP": "192.168.1.10", "PUBLIC_BASE_URL": "http://nas.lan:8080"}
    )
    assert lan.allowed_hosts == ("127.0.0.1", "localhost", "192.168.1.10", "nas.lan")
    custom = load_settings({**base, "ALLOWED_HOSTS": "Mapper.lan, [::1]", "LAN_BIND_IP": "0.0.0.0"})  # noqa: S104
    # loopback names are always allowed: the container healthcheck sends Host: 127.0.0.1
    assert custom.allowed_hosts == ("mapper.lan", "::1", "127.0.0.1", "localhost")
    assert load_settings({**base, "APP_PORT": "8081"}).public_base_url == "http://127.0.0.1:8081"


def test_five_wrong_passwords_lock_the_ip_out_then_it_recovers(client: TestClient, auth) -> None:
    now = [1000.0]
    client.app.state.auth_throttle._clock = lambda: now[0]
    for _ in range(5):
        assert client.get("/", auth=("tester", "wrong-password-1")).status_code == 401
    locked = client.get("/", auth=auth)  # even the right password is refused during the lockout
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) > 0
    assert client.get("/health").status_code == 200  # /health stays reachable for the healthcheck
    now[0] += 301
    assert client.get("/", auth=auth).status_code == 200


def test_requests_without_credentials_do_not_count_as_failures(client: TestClient, auth) -> None:
    for _ in range(10):  # a browser's first attempt before the login prompt
        assert client.get("/").status_code == 401
    assert client.get("/", auth=auth).status_code == 200


def test_success_resets_the_failure_count(client: TestClient, auth) -> None:
    for _ in range(4):
        client.get("/", auth=("tester", "wrong-password-1"))
    assert client.get("/", auth=auth).status_code == 200
    for _ in range(4):
        client.get("/", auth=("tester", "wrong-password-1"))
    assert client.get("/", auth=auth).status_code == 200


def test_throttle_memory_is_bounded() -> None:
    from app.security import AUTH_MAX_TRACKED_IPS, AuthThrottle

    throttle = AuthThrottle(clock=lambda: 0.0)
    for i in range(AUTH_MAX_TRACKED_IPS + 50):
        throttle.record_failure(f"10.0.{i // 256}.{i % 256}")
    assert len(throttle._failures) <= AUTH_MAX_TRACKED_IPS


def test_healthcheck_host_passes_when_allowed_hosts_is_set() -> None:
    from app.security import host_allowed
    from app.settings import load_settings

    base = {"APP_USER": "u", "APP_PASSWORD": "x" * 12, "ALLOWED_HOSTS": "mapper.lan"}
    settings = load_settings(base)
    assert host_allowed("127.0.0.1:8080", settings)
    assert host_allowed("localhost", settings)
    assert host_allowed("mapper.lan:8080", settings)
    assert not host_allowed("evil.example", settings)


@pytest.mark.parametrize(
    "host",
    ["evil.example@127.0.0.1", "127.0.0.1@evil.example", "user:pw@localhost", "local host",
     "localhost/", "localhost:80:80", "localhost:http", "[::1", "127.0.0.1\\x"],
)  # fmt: skip
def test_host_header_with_odd_syntax_is_rejected(client: TestClient, host: str) -> None:
    assert client.get("/health", headers={"Host": host}).status_code == 400


def test_ipv6_literal_host_is_still_accepted() -> None:
    from app.security import host_allowed
    from app.settings import load_settings

    settings = load_settings({"APP_USER": "u", "APP_PASSWORD": "x" * 12, "ALLOWED_HOSTS": "::1"})
    assert host_allowed("[::1]:8080", settings)
    assert host_allowed("[::1]", settings)


def test_http_client_loggers_cannot_log_the_webhook_url(settings) -> None:
    import logging

    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.INFO)  # as a dev might have configured it
    create_app(settings)
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING
