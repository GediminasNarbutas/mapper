"""Logging setup: app events reach stdout and the rotating file, secrets never do."""

import logging
import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from app.core.notify import Notifier
from app.logging_setup import LOG_FILE_NAME, configure_logging
from app.settings import Settings
from tests.unit.test_notify import DOMAINS, URL, Event


@pytest.fixture
def clean_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in [h for h in root.handlers if h not in handlers]:
        root.removeHandler(handler)
        handler.close()
    root.setLevel(level)
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.NOTSET)


def make_settings(tmp_path: Path, level: str = "INFO") -> Settings:
    return Settings(
        app_user="u",
        app_password="password-never-to-be-logged",
        data_dir=tmp_path / "data",
        discord_webhook_url=URL,
        log_level=level,
    )


@pytest.mark.usefixtures("clean_root_logger")
def test_events_go_to_stdout_and_file_in_the_documented_format(tmp_path: Path, capsys) -> None:
    configure_logging(make_settings(tmp_path))
    logging.getLogger("app.test").info("event=hello n=1")
    logging.getLogger("app.test").debug("event=hidden")
    out = capsys.readouterr().out
    assert "INFO app.test event=hello n=1" in out
    assert "event=hidden" not in out
    file_text = (tmp_path / "data" / "logs" / LOG_FILE_NAME).read_text(encoding="utf-8")
    assert "INFO app.test event=hello n=1" in file_text


@pytest.mark.usefixtures("clean_root_logger")
def test_configuring_twice_does_not_duplicate_lines(tmp_path: Path, capsys) -> None:
    settings = make_settings(tmp_path)
    configure_logging(settings)
    configure_logging(settings)
    logging.getLogger("app.test").info("event=once")
    assert capsys.readouterr().out.count("event=once") == 1


@pytest.mark.usefixtures("clean_root_logger")
def test_log_level_setting_is_applied(tmp_path: Path, capsys) -> None:
    configure_logging(make_settings(tmp_path, "DEBUG"))
    logging.getLogger("app.test").debug("event=verbose")
    assert "event=verbose" in capsys.readouterr().out


@pytest.mark.usefixtures("clean_root_logger")
@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
def test_no_secret_appears_in_logs_for_a_run_with_notifications(
    tmp_path: Path, capsys, level: str
) -> None:
    """httpx logs every request URL at INFO and the webhook URL is a secret."""
    settings = make_settings(tmp_path, level)
    configure_logging(settings)
    statuses = iter([204, 500, 500, 500, 500])  # one success, then a failing webhook

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses, 500))

    notifier = Notifier(
        settings.discord_webhook_url,
        "http://192.168.1.10:8080/",
        transport=httpx.MockTransport(handler),
        sleep=lambda _seconds: None,
    )
    notifier.new_listings([Event()], DOMAINS)
    notifier.new_listings([Event(title="Second")], DOMAINS)
    out = capsys.readouterr().out
    file_text = (tmp_path / "data" / "logs" / LOG_FILE_NAME).read_text(encoding="utf-8")
    assert "event=notify_sent" in out  # the run really logged something
    for text in (out, file_text):
        assert "SECRET-TOKEN" not in text
        assert "discord.example/api/webhooks" not in text
        assert settings.app_password not in text


@pytest.mark.usefixtures("clean_root_logger")
def test_uvicorn_style_double_lookup_of_the_app_reuses_one_instance(
    tmp_path: Path, monkeypatch
) -> None:
    """uvicorn resolves "app.main:app" twice; the secrets are gone from os.environ after the
    first load, so the second lookup must not build the app again."""
    import app.main as main

    monkeypatch.chdir(tmp_path)  # no .env to pick up
    monkeypatch.setenv("APP_USER", "u")
    monkeypatch.setenv("APP_PASSWORD", "x" * 12)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(main, "_app", None)
    old_umask = os.umask(0o022)  # create_app sets umask 077 for the whole process
    try:
        first = main.app
        second = main.app
    finally:
        os.umask(old_umask)
    assert first is second
