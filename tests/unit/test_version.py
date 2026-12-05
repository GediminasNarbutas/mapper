"""Build version: settings, the authenticated /api/version, the startup log, the build script."""

import logging
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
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


# ---- docker/buildinfo.sh: a plain `docker compose up --build` knows its version too ----------

SH = shutil.which("sh")
GIT = shutil.which("git")
needs_sh = pytest.mark.skipif(SH is None or GIT is None, reason="needs sh and git")


def buildinfo(src: Path, **env: str) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    out = subprocess.run(  # noqa: S603 - our own script, fixed arguments
        [str(SH), str(ROOT / "docker" / "buildinfo.sh"), src.as_posix()],
        capture_output=True,
        text=True,
        check=True,
        env={**base, **env},
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines())


def tagged_repo(path: Path) -> str:
    """A tiny repository with one file that goes into the image and one that does not."""

    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=redacted@example.com")
        done = subprocess.run(  # noqa: S603 - fixed arguments in a temp folder
            [str(GIT), *identity, "-C", str(path), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    for name in ("app/main.py", "docs/notes.md"):
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text("one\n", encoding="utf-8")
    git("init", "-q")
    git("add", ".")
    git("commit", "-q", "-m", "one")
    git("tag", "m1")
    return git("rev-parse", "HEAD")


@needs_sh
def test_build_info_comes_from_git_without_build_args(tmp_path: Path) -> None:
    head = tagged_repo(tmp_path)
    info = buildinfo(tmp_path, APP_VERSION="unknown", APP_COMMIT="unknown", APP_BUILT_AT="unknown")
    assert (info["version"], info["commit"]) == ("m1", head)
    assert info["built_at"].endswith("Z") and info["built_at"].startswith("20")


@needs_sh
def test_dirty_only_when_something_in_the_image_changed(tmp_path: Path) -> None:
    tagged_repo(tmp_path)
    (tmp_path / "docs" / "notes.md").unlink()  # .dockerignore hides docs: not a change
    assert buildinfo(tmp_path)["version"] == "m1"
    (tmp_path / "app" / "main.py").write_text("two\n", encoding="utf-8")
    assert buildinfo(tmp_path)["version"] == "m1-dirty"


@needs_sh
def test_a_new_file_in_the_image_is_dirty_but_an_ignored_one_is_not(tmp_path: Path) -> None:
    tagged_repo(tmp_path)
    (tmp_path / ".git" / "info" / "exclude").write_text("*.log\n", encoding="utf-8")
    (tmp_path / "app" / "run.log").write_text("x", encoding="utf-8")
    assert buildinfo(tmp_path)["version"] == "m1"
    (tmp_path / "app" / "new.py").write_text("x", encoding="utf-8")
    assert buildinfo(tmp_path)["version"] == "m1-dirty"


@needs_sh
def test_build_args_win_over_git(tmp_path: Path) -> None:
    tagged_repo(tmp_path)
    info = buildinfo(tmp_path, APP_VERSION="v9", APP_COMMIT="c0ffee", APP_BUILT_AT="t")
    assert info == {"version": "v9", "commit": "c0ffee", "built_at": "t"}


@needs_sh
def test_a_copy_without_git_stays_unknown(tmp_path: Path) -> None:
    info = buildinfo(tmp_path, GIT_CEILING_DIRECTORIES=str(tmp_path.parent))
    assert (info["version"], info["commit"]) == ("unknown", "unknown")


def test_git_history_reaches_only_the_throwaway_stage() -> None:
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert ".git" not in ignored and ".env" in ignored and "secrets" in ignored
    assert ".git/config" in ignored and ".gitignore" not in ignored  # git needs the ignore rules
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    final = dockerfile[dockerfile.rindex("\nFROM ") :]
    assert "COPY . " not in final and ".git " not in final
    assert "COPY --from=buildinfo /BUILD_INFO /app/BUILD_INFO" in final
