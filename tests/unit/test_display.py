"""virtual_display: per-solve VNC password handling, without starting Xvfb/x11vnc."""

import string
import sys
from pathlib import Path

import pytest

from app.scraping import display as display_module
from app.scraping.display import make_vnc_password, virtual_display


class FakePopen:
    """Records the command line instead of starting a process."""

    started: list[list[str]] = []
    envs: list[object] = []

    def __init__(self, args: list[str], **kwargs: object) -> None:
        self.args = args
        FakePopen.started.append(args)
        FakePopen.envs.append(kwargs.get("env"))

    def poll(self) -> None:
        return None

    def terminate(self) -> None:
        pass

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:
        pass


@pytest.fixture
def fake_processes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> type[FakePopen]:
    FakePopen.started = []
    FakePopen.envs = []
    monkeypatch.setattr(display_module.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(display_module, "X11_DIR", tmp_path / "x11")
    monkeypatch.setattr(display_module, "_wait_until", lambda *a, **k: None)
    return FakePopen


def test_password_is_8_chars_of_a_large_alphabet_and_random() -> None:
    passwords = {make_vnc_password() for _ in range(50)}
    assert len(passwords) == 50
    for password in passwords:
        assert len(password) == 8  # RFB VNC-auth only looks at the first 8 characters
        assert set(password) <= set(string.ascii_letters + string.digits)


def test_x11vnc_requires_the_password_file_and_never_sees_the_password(fake_processes) -> None:
    with virtual_display(True, 5999) as shown:
        assert shown is not None
        x11vnc = next(a for a in fake_processes.started if a[0] == "x11vnc")
        assert "-nopw" not in x11vnc
        assert "-localhost" in x11vnc
        assert "-passwd" not in x11vnc  # the command line is visible in /proc/*/cmdline
        assert all(shown.vnc_password not in arg for arg in x11vnc)
        # x11vnc deletes the file itself after reading it ("rm:" prefix)
        passwdfile = x11vnc[x11vnc.index("-passwdfile") + 1]
        assert passwdfile.startswith("rm:")
        assert "-safer" in x11vnc and "-nocmds" in x11vnc


def test_password_file_holds_the_password_and_the_directory_is_removed(fake_processes) -> None:
    with virtual_display(True, 5999) as shown:
        x11vnc = next(a for a in fake_processes.started if a[0] == "x11vnc")
        path = Path(x11vnc[x11vnc.index("-passwdfile") + 1].removeprefix("rm:"))
        assert path.read_text().strip() == shown.vnc_password
        directory = path.parent
        if sys.platform != "win32":
            assert (directory.stat().st_mode & 0o777) == 0o700
            assert (path.stat().st_mode & 0o777) == 0o600
    assert not directory.exists()


def test_directory_is_removed_even_when_the_body_raises(fake_processes) -> None:
    directory = None
    with pytest.raises(RuntimeError), virtual_display(True, 5999):
        x11vnc = next(a for a in fake_processes.started if a[0] == "x11vnc")
        directory = Path(x11vnc[x11vnc.index("-passwdfile") + 1].removeprefix("rm:")).parent
        raise RuntimeError("boom")
    assert directory is not None and not directory.exists()


def test_xvfb_and_x11vnc_do_not_inherit_the_app_secrets(
    fake_processes, monkeypatch: pytest.MonkeyPatch
) -> None:
    # They run as the same uid as the hostile-page browser, so /proc/<pid>/environ is readable.
    monkeypatch.setenv("APP_PASSWORD", "super-secret-password")
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/1/TOKEN")
    with virtual_display(True, 5999):
        assert len(fake_processes.envs) == 2
        for env in fake_processes.envs:
            assert isinstance(env, dict) and "PATH" in env
            assert "APP_PASSWORD" not in env and "DISCORD_WEBHOOK_URL" not in env


def test_disabled_display_yields_none() -> None:
    with virtual_display(False, 5999) as shown:
        assert shown is None


def test_display_name_is_exposed(fake_processes) -> None:
    with virtual_display(True, 5999) as shown:
        assert shown is not None and shown.name == ":99"


def test_scrape_display_runs_xvfb_only_with_the_shared_screen(fake_processes) -> None:
    proc = display_module.start_scrape_display()
    try:
        assert len(fake_processes.started) == 1  # no x11vnc, so no VNC password either
        xvfb = fake_processes.started[0]
        assert xvfb[0] == "Xvfb"
        assert xvfb[1] == display_module.SCRAPE_DISPLAY_NAME != display_module.DISPLAY_NAME
        assert xvfb[xvfb.index("-screen") + 2] == display_module.SCREEN
        assert "tcp" in xvfb[xvfb.index("-nolisten") + 1]
    finally:
        display_module.stop_scrape_display(proc)


def test_failed_xvfb_start_terminates_the_process(fake_processes, monkeypatch) -> None:
    stopped = []
    monkeypatch.setattr(display_module, "_stop", stopped.append)

    def never_ready(*_a, **_k):
        raise RuntimeError("Xvfb did not start")

    monkeypatch.setattr(display_module, "_wait_until", never_ready)
    with pytest.raises(RuntimeError):
        display_module.start_scrape_display()
    assert len(stopped) == 1 and stopped[0].args[0] == "Xvfb"
