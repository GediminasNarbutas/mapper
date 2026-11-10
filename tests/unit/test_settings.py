from pathlib import Path

import pytest

from app.settings import SettingsError, load_dotenv, load_settings

GOOD = {"APP_USER": "u", "APP_PASSWORD": "x" * 12}


def test_short_password_raises() -> None:
    with pytest.raises(SettingsError):
        load_settings({"APP_USER": "u", "APP_PASSWORD": "x" * 11})


def test_placeholder_password_raises() -> None:
    with pytest.raises(SettingsError):
        load_settings({"APP_USER": "u", "APP_PASSWORD": "change-me-to-a-long-random-password"})


def test_missing_password_raises() -> None:
    with pytest.raises(SettingsError):
        load_settings({"APP_USER": "u"})


def test_missing_user_raises() -> None:
    with pytest.raises(SettingsError):
        load_settings({"APP_PASSWORD": "x" * 12})


def test_defaults_and_derived_paths() -> None:
    s = load_settings(GOOD)
    assert s.data_dir == Path("./data")
    assert s.db_path == Path("./data/mapper.db")
    assert s.browser_dir == Path("./data/browser")
    assert s.thumbnails_dir == Path("./data/thumbnails")
    assert s.logs_dir == Path("./data/logs")
    assert s.captcha_timeout_min == 30


def test_repr_hides_secrets() -> None:
    s = load_settings({**GOOD, "APP_PASSWORD": "super-secret-value"})
    assert "super-secret-value" not in repr(s)


def test_dotenv_does_not_override_existing(tmp_path: Path) -> None:
    f = tmp_path / ".env"
    f.write_text('# c\nA=from_file\nB="quoted value"\n\nC=3\n', encoding="utf-8")
    env = {"A": "from_env"}
    load_dotenv(f, env)
    assert env == {"A": "from_env", "B": "quoted value", "C": "3"}


def test_fake_block_hook_needs_the_second_testing_flag() -> None:
    assert load_settings({**GOOD, "MAPPER_TEST_FAKE_BLOCK": "headed"}).test_fake_block == ""
    both = {**GOOD, "MAPPER_TEST_FAKE_BLOCK": "headed", "MAPPER_TESTING": "1"}
    assert load_settings(both).test_fake_block == "headed"
    assert load_settings({**GOOD, "MAPPER_TESTING": "1"}).test_fake_block == ""
