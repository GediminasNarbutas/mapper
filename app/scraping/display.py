"""On-demand virtual screen for solving a CAPTCHA inside the container.

The container has no display, so for the duration of a solve we start
  Xvfb   - an in-memory X server (no TCP listening),
  x11vnc - exposes that screen as VNC on the container's localhost only.
The web app proxies an authenticated WebSocket to that VNC port (app/api/captcha.py); nothing
here is reachable from outside the container. Both processes are stopped afterwards.

Loopback alone is NOT a boundary: the headed Chromium that loads the hostile site runs in the same
network namespace, and x11vnc (>= 0.9.13) also speaks WebSocket on the RFB port, so page JavaScript
could `new WebSocket("ws://127.0.0.1:5900")` and drive the desktop. Hence every solve gets a fresh
random VNC password that only the app proxy's client (the noVNC page) is told.
"""

import logging
import os
import secrets
import shutil
import string
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from app.scraping.browser import browser_env

logger = logging.getLogger(__name__)

DISPLAY_NAME = ":99"
# Headed scraping of bot-protected sources runs on its own Xvfb (no VNC), so a scrape never
# collides with a solve on DISPLAY_NAME. Same SCREEN, so the browser sees the same screen size.
SCRAPE_DISPLAY_NAME = ":98"
SCREEN = "1600x1000x24"  # larger than browser.WINDOW_ARGS (1440x960), see the note there
X11_DIR = Path("/tmp/.X11-unix")  # noqa: S108 - tmpfs in compose (read-only root filesystem)
START_TIMEOUT_S = 10.0


# RFB "VNC authentication" is DES with a key taken from the first 8 password characters only, so
# 8 random characters from a 62-symbol alphabet (~47 bits) is the most the protocol can use.
_PASSWORD_ALPHABET = string.ascii_letters + string.digits
VNC_PASSWORD_LENGTH = 8


def make_vnc_password() -> str:
    return "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(VNC_PASSWORD_LENGTH))


@dataclass(frozen=True)
class VirtualDisplay:
    name: str  # the DISPLAY value for the browser
    vnc_password: str = field(repr=False)  # secret: only for the authenticated token response


def _stop(proc: subprocess.Popen[bytes]) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _wait_until(check, what: str, procs: list[subprocess.Popen[bytes]]) -> None:
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if check():
            return
        if any(p.poll() is not None for p in procs):
            break
        time.sleep(0.1)
    raise RuntimeError(f"{what} did not start")


def _vnc_listening(port: int) -> bool:
    import socket

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _prepare_x11_dir() -> None:
    # Xvfb will not create its socket directory without root, so make it ourselves (sticky,
    # world-writable like the usual /tmp/.X11-unix).
    X11_DIR.mkdir(mode=0o1777, exist_ok=True)
    X11_DIR.chmod(0o1777)  # mkdir's mode is cut by the process umask (077 in production)


def _start_xvfb(name: str) -> subprocess.Popen[bytes]:
    """Start Xvfb on display `name` and wait for its socket. Stops it again if it never appears."""
    xvfb = subprocess.Popen(  # noqa: S603 - fixed argument list
        ["Xvfb", name, "-screen", "0", SCREEN, "-nolisten", "tcp"],  # noqa: S607
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=browser_env(None),
    )
    try:
        _wait_until(lambda: (X11_DIR / f"X{name[1:]}").exists(), "Xvfb", [xvfb])
    except Exception:
        _stop(xvfb)
        raise
    return xvfb


def start_scrape_display() -> subprocess.Popen[bytes]:
    """Xvfb only (no x11vnc, no password) for headed scrapes in the container. Raises RuntimeError
    if it does not start; the caller must NOT fall back to headless (that changes the browser
    identity, which is the bug this display exists to prevent)."""
    _prepare_x11_dir()
    xvfb = _start_xvfb(SCRAPE_DISPLAY_NAME)
    logger.info("event=scrape_display_started display=%s", SCRAPE_DISPLAY_NAME)
    return xvfb


def stop_scrape_display(xvfb: subprocess.Popen[bytes]) -> None:
    _stop(xvfb)
    logger.info("event=scrape_display_stopped")


@contextmanager
def virtual_display(enabled: bool, vnc_port: int) -> Iterator[VirtualDisplay | None]:
    """Yield the display (name + this solve's VNC password) to give the browser, or None when
    `enabled` is False (local dev: the headed browser then opens a normal window on the desktop)."""
    if not enabled:
        yield None
        return
    _prepare_x11_dir()
    started: list[subprocess.Popen[bytes]] = []
    password = make_vnc_password()
    # Private directory (mkdtemp is 0700) holding a 0600 password file. Passing the password with
    # -passwd would expose it in /proc/*/cmdline, which the browser's uid can read.
    secret_dir = Path(tempfile.mkdtemp(prefix="vnc-"))
    try:
        passwd_file = secret_dir / "passwd"
        fd = os.open(passwd_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(password + chr(10))
        xvfb = _start_xvfb(DISPLAY_NAME)
        started.append(xvfb)
        vnc = subprocess.Popen(  # noqa: S603 - fixed argument list
            [  # noqa: S607 - installed by the Dockerfile, found via PATH
                "x11vnc",
                "-display",
                DISPLAY_NAME,
                "-localhost",  # listen on loopback only
                "-rfbport",
                str(vnc_port),
                "-passwdfile",
                f"rm:{passwd_file}",  # x11vnc deletes the file once it has read it
                "-safer",  # no remote-control channels (-R / X property), no -gui, no connect file
                "-nocmds",  # never run external programs
                "-shared",
                "-forever",
                "-quiet",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=browser_env(None),  # no app secrets in /proc/<pid>/environ, same uid as the browser
        )
        started.append(vnc)
        _wait_until(lambda: _vnc_listening(vnc_port), "x11vnc", started)
        logger.info("event=display_started display=%s vnc_port=%d", DISPLAY_NAME, vnc_port)
        yield VirtualDisplay(DISPLAY_NAME, password)
    finally:
        for proc in reversed(started):  # x11vnc first, then the X server it reads from
            try:
                _stop(proc)
            except Exception:  # noqa: BLE001 - cleanup is best effort
                logger.warning("event=display_stop_failed", exc_info=True)
        shutil.rmtree(secret_dir, ignore_errors=True)
        if started:
            logger.info("event=display_stopped")
