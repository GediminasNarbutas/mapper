import os
from pathlib import Path

import pytest

from app.settings import Settings, SettingsError, load_dotenv, load_settings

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


def test_secrets_can_come_from_files(tmp_path: Path) -> None:
    password_file = tmp_path / "pw"
    password_file.write_text("file-password-123\n", encoding="utf-8")  # editors add a newline
    webhook_file = tmp_path / "hook"
    webhook_file.write_text("https://discord.example/hook", encoding="utf-8")
    s = load_settings(
        {
            "APP_USER": "u",
            "APP_PASSWORD_FILE": str(password_file),
            "DISCORD_WEBHOOK_URL_FILE": str(webhook_file),
        }
    )
    assert s.app_password == "file-password-123"
    assert s.discord_webhook_url == "https://discord.example/hook"


def test_secret_file_wins_over_plain_variable(tmp_path: Path) -> None:
    password_file = tmp_path / "pw"
    password_file.write_text("from-the-file-123", encoding="utf-8")
    s = load_settings({**GOOD, "APP_PASSWORD_FILE": str(password_file)})
    assert s.app_password == "from-the-file-123"


def test_unreadable_secret_file_fails_without_echoing_content(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="APP_PASSWORD_FILE"):
        load_settings({"APP_USER": "u", "APP_PASSWORD_FILE": str(tmp_path / "missing")})


def test_short_password_in_file_is_still_rejected(tmp_path: Path) -> None:
    f = tmp_path / "pw"
    f.write_text("short", encoding="utf-8")
    with pytest.raises(SettingsError, match="at least"):
        load_settings({"APP_USER": "u", "APP_PASSWORD_FILE": str(f)})


def test_secrets_are_removed_from_the_process_environment(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("APP_USER", "u")
    monkeypatch.setenv("APP_PASSWORD", "x" * 12)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.example/hook")
    s = load_settings(dotenv=tmp_path / "no.env")
    assert s.app_password == "x" * 12 and s.discord_webhook_url
    assert "APP_PASSWORD" not in os.environ
    assert "DISCORD_WEBHOOK_URL" not in os.environ


def test_log_level_default_and_validation() -> None:
    assert load_settings(GOOD).log_level == "INFO"
    assert load_settings({**GOOD, "LOG_LEVEL": "debug"}).log_level == "DEBUG"
    with pytest.raises(SettingsError, match="LOG_LEVEL"):
        load_settings({**GOOD, "LOG_LEVEL": "chatty"})


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_browser_dir_is_private_even_if_it_existed_with_looser_mode(tmp_path: Path) -> None:
    s = Settings(app_user="u", app_password="x" * 12, data_dir=tmp_path / "data")
    s.browser_dir.mkdir(parents=True, mode=0o755)
    s.ensure_dirs()
    assert s.browser_dir.stat().st_mode & 0o777 == 0o700


def test_per_region_page_caps_are_parsed_from_the_environment() -> None:
    s = load_settings({**GOOD, "SCRAPE_MAX_PAGES": "7", "SCRAPE_MAX_PAGES_VILNIUS": "60"})
    assert s.max_pages_for("vilnius") == 60
    assert s.max_pages_for("kaunas") == 7 and s.max_pages_for(None) == 7


@pytest.mark.parametrize("bad", ["x", "0", "-3"])
def test_per_region_page_cap_must_be_a_positive_integer(bad: str) -> None:
    with pytest.raises(SettingsError, match="SCRAPE_MAX_PAGES_VILNIUS"):
        load_settings({**GOOD, "SCRAPE_MAX_PAGES_VILNIUS": bad})


def test_headed_sources_default_is_the_bot_protected_pair() -> None:
    assert load_settings(dict(GOOD)).scrape_headed_sources == ("aruodas", "skelbiu")


def test_headed_sources_empty_string_means_none() -> None:
    assert load_settings({**GOOD, "SCRAPE_HEADED_SOURCES": ""}).scrape_headed_sources == ()


def test_headed_sources_custom_list_is_trimmed_and_lowercased() -> None:
    env = {**GOOD, "SCRAPE_HEADED_SOURCES": " Skelbiu , domoplius ,"}
    assert load_settings(env).scrape_headed_sources == ("skelbiu", "domoplius")


def test_unautomated_sources_default_is_aruodas() -> None:
    assert load_settings(dict(GOOD)).scrape_unautomated_sources == ("aruodas",)


def test_unautomated_sources_empty_string_means_none() -> None:
    assert (
        load_settings({**GOOD, "SCRAPE_UNAUTOMATED_SOURCES": ""}).scrape_unautomated_sources == ()
    )


def test_unautomated_sources_custom_list_is_trimmed_and_lowercased() -> None:
    env = {**GOOD, "SCRAPE_UNAUTOMATED_SOURCES": " Aruodas , skelbiu ,"}
    assert load_settings(env).scrape_unautomated_sources == ("aruodas", "skelbiu")


def test_link_check_limits_default_and_override() -> None:
    default = load_settings(GOOD)
    assert (default.scrape_link_checks, default.scrape_link_checks_missing) == (20, 40)
    custom = load_settings({**GOOD, "SCRAPE_LINK_CHECKS": "5", "SCRAPE_LINK_CHECKS_MISSING": "0"})
    assert (custom.scrape_link_checks, custom.scrape_link_checks_missing) == (5, 0)
    with pytest.raises(SettingsError):
        load_settings({**GOOD, "SCRAPE_LINK_CHECKS": "many"})


def test_link_no_rotation_sources_default_custom_and_empty() -> None:
    assert load_settings(GOOD).scrape_link_no_rotation_sources == ("aruodas",)
    custom = load_settings({**GOOD, "SCRAPE_LINK_NO_ROTATION_SOURCES": " Skelbiu, ,rinka "})
    assert custom.scrape_link_no_rotation_sources == ("skelbiu", "rinka")
    empty = load_settings({**GOOD, "SCRAPE_LINK_NO_ROTATION_SOURCES": ""})
    assert empty.scrape_link_no_rotation_sources == ()
