"""On-demand virtual screen for solving a CAPTCHA inside the container.

The container has no display, so for the duration of a solve we start
  Xvfb   - an in-memory X server (no TCP listening),
  x11vnc - exposes that screen as VNC on the container's localhost only.
The web app proxies an authenticated WebSocket to that VNC port (app/api/captcha.py); nothing
here is reachable from outside the container. Both processes are stopped afterwards.
"""

import logging
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

DISPLAY_NAME = ":99"
SCREEN = "1280x900x24"
X11_DIR = Path("/tmp/.X11-unix")  # noqa: S108 - tmpfs in compose (read-only root filesystem)
START_TIMEOUT_S = 10.0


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


@contextmanager
def virtual_display(enabled: bool, vnc_port: int) -> Iterator[str | None]:
    """Yield the DISPLAY to give the browser, or None when `enabled` is False (local dev: the
    headed browser then opens a normal window on the desktop)."""
    if not enabled:
        yield None
        return
    # Xvfb will not create its socket directory without root, so make it ourselves (sticky,
    # world-writable like the usual /tmp/.X11-unix).
    X11_DIR.mkdir(mode=0o1777, exist_ok=True)
    started: list[subprocess.Popen[bytes]] = []
    try:
        xvfb = subprocess.Popen(  # noqa: S603 - fixed argument list
            ["Xvfb", DISPLAY_NAME, "-screen", "0", SCREEN, "-nolisten", "tcp"],  # noqa: S607
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        started.append(xvfb)
        _wait_until(lambda: (X11_DIR / f"X{DISPLAY_NAME[1:]}").exists(), "Xvfb", started)
        vnc = subprocess.Popen(  # noqa: S603 - fixed argument list
            [  # noqa: S607 - installed by the Dockerfile, found via PATH
                "x11vnc",
                "-display",
                DISPLAY_NAME,
                "-localhost",  # listen on loopback only
                "-rfbport",
                str(vnc_port),
                "-nopw",  # safe only because of -localhost; auth happens in the app proxy
                "-shared",
                "-forever",
                "-quiet",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        started.append(vnc)
        _wait_until(lambda: _vnc_listening(vnc_port), "x11vnc", started)
        logger.info("event=display_started display=%s vnc_port=%d", DISPLAY_NAME, vnc_port)
        yield DISPLAY_NAME
    finally:
        for proc in reversed(started):  # x11vnc first, then the X server it reads from
            try:
                _stop(proc)
            except Exception:  # noqa: BLE001 - cleanup is best effort
                logger.warning("event=display_stop_failed", exc_info=True)
        if started:
            logger.info("event=display_stopped")
