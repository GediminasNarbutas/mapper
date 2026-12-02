"""Build version: settings, the authenticated /api/version, the startup log, the build script."""

import logging
from dataclasses import replace
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.settings as settings_module
from app.main import create_app, log_build_version
from app.settings import Settings, load_settings

GOOD = {"APP_USER": "u", "APP_PASSWORD": "x" * 12}
ROOT = Path(__file__).parents[2]


def write_info(path: Path, version: str, commit: str, built_at: str) -> None:
    """The file the Dockerfile bakes into the image."""
    lines = [f"version={version}", f"commit={commit}", f"built_at={built_at}"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_version_defaults_to_dev_outside_the_container() -> None:
    s = load_settings(GOOD)
    assert (s.app_version, s.app_commit, s.app_built_at) == ("dev", "unknown", "unknown")


def test_container_reads_the_baked_build_file(tmp_path: Path, monkeypatch) -> None:
    info = tmp_path / "BUILD_INFO"
    write_info(info, "v1.2-3-gabc", "abc1234def", "2026-12-02T10:00:00Z")
    monkeypatch.setattr(settings_module, "BUILD_INFO_PATH", info)
    s = load_settings({**GOOD, "IN_CONTAINER": "1"})
    assert (s.app_version, s.app_commit, s.app_built_at) == (
        "v1.2-3-gabc",
        "abc1234def",
        "2026-12-02T10:00:00Z",
    )


def test_container_ignores_version_env(tmp_path: Path, monkeypatch) -> None:
    # .env / compose environment must not be able to make a container claim another build.
    info = tmp_path / "BUILD_INFO"
    write_info(info, "real", "real", "real")
    monkeypatch.setattr(settings_module, "BUILD_INFO_PATH", info)
    lie = {"APP_VERSION": "lie", "APP_COMMIT": "lie", "APP_BUILT_AT": "lie"}
    s = load_settings({**GOOD, "IN_CONTAINER": "1", **lie})
    assert s.app_version == "real"
    assert s.app_commit == "real"


def test_container_without_build_file_is_unknown(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(settings_module, "BUILD_INFO_PATH", tmp_path / "missing")
    s = load_settings({**GOOD, "IN_CONTAINER": "1", "APP_VERSION": "lie"})
    assert (s.app_version, s.app_commit, s.app_built_at) == ("unknown",) * 3


def test_container_with_unknown_build_file_is_unknown(tmp_path: Path, monkeypatch) -> None:
    # What the Dockerfile writes when built without the script.
    info = tmp_path / "BUILD_INFO"
    write_info(info, "unknown", "unknown", "unknown")
    monkeypatch.setattr(settings_module, "BUILD_INFO_PATH", info)
    assert load_settings({**GOOD, "IN_CONTAINER": "1"}).app_version == "unknown"


def test_dev_env_override_is_allowed_outside_the_container() -> None:
    s = load_settings(
        {**GOOD, "APP_VERSION": "v1", "APP_COMMIT": "abc", "APP_BUILT_AT": "t", "IN_CONTAINER": ""}
    )
    assert (s.app_version, s.app_commit, s.app_built_at) == ("v1", "abc", "t")
    assert load_settings({**GOOD, "APP_VERSION": " "}).app_version == "dev"


def test_version_endpoint_requires_auth(client: TestClient) -> None:
    assert client.get("/api/version").status_code == 401


def test_version_endpoint_returns_values(settings: Settings, auth: tuple[str, str]) -> None:
    s = replace(
        settings, app_version="v9", app_commit="c0ffee", app_built_at="2026-01-01T00:00:00Z"
    )
    with TestClient(create_app(s), client=("127.0.0.1", 50000)) as c:
        r = c.get("/api/version", auth=auth)
    assert r.status_code == 200
    assert r.json() == {"version": "v9", "commit": "c0ffee", "built_at": "2026-01-01T00:00:00Z"}


def test_health_does_not_reveal_the_version(settings: Settings) -> None:
    s = replace(settings, app_version="v9-secretish", app_commit="c0ffee")
    with TestClient(create_app(s), client=("127.0.0.1", 50000)) as c:
        body = c.get("/health").text
    assert "v9-secretish" not in body
    assert "c0ffee" not in body


def test_startup_logs_version(settings: Settings, caplog) -> None:
    s = replace(settings, app_version="v9", app_commit="c0ffee", app_built_at="t")
    with caplog.at_level(logging.INFO):
        log_build_version(s)
    assert "event=startup version=v9 commit=c0ffee built_at=t" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_startup_warns_when_unknown_in_container(settings: Settings, caplog) -> None:
    s = replace(settings, app_version="unknown", in_container=True)
    with caplog.at_level(logging.INFO):
        log_build_version(s)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "scripts/build.sh" in warnings[0].getMessage()


def test_startup_no_warning_for_dev(settings: Settings, caplog) -> None:
    with caplog.at_level(logging.INFO):
        log_build_version(replace(settings, app_version="dev", in_container=False))
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_lifespan_logs_version(settings: Settings, caplog) -> None:
    app: FastAPI = create_app(replace(settings, app_version="v7"))
    with caplog.at_level(logging.INFO), TestClient(app):
        pass
    assert "event=startup version=v7" in caplog.text


def test_build_script_and_dockerfile_carry_the_version() -> None:
    script = (ROOT / "scripts" / "build.sh").read_text(encoding="utf-8")
    assert "git describe" in script and "docker compose" in script
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    for name in ("ARG APP_VERSION", "ARG APP_COMMIT", "ARG APP_BUILT_AT"):
        assert name in dockerfile
    assert "org.opencontainers.image.version=$APP_VERSION" in dockerfile
    assert "BUILD_INFO" in dockerfile
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    # Fixed image name: a plain `docker compose up -d` must never pick a stale versioned tag.
    assert "image: mapper:local" in compose
    assert "image: mapper:${" not in compose
    assert "docker tag mapper:local" in script
