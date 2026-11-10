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
