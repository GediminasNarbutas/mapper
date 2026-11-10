"""Process-wide logging: stdout (what `docker compose logs` shows) plus a rotating file.

Python's root logger has no handler by default, so without this the app's own `event=...` lines
would never be printed anywhere. Called once at startup from `create_app` (not by tests, which
pass their own Settings and use pytest's log capture).
"""

import logging
import logging.handlers
import sys

from app.settings import Settings

FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
LOG_FILE_NAME = "mapper.log"
LOG_FILE_BYTES = 1024 * 1024
LOG_FILE_BACKUPS = 5  # 5 x 1 MB kept, so logs can never fill the data volume

# Handlers added by us carry this name, so a second call replaces instead of duplicating them.
_HANDLER_NAME = "mapper"


def configure_logging(settings: Settings) -> None:
    root = logging.getLogger()
    for handler in [h for h in root.handlers if h.get_name() == _HANDLER_NAME]:
        root.removeHandler(handler)
        handler.close()
    root.setLevel(settings.log_level)

    formatter = logging.Formatter(FORMAT)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        settings.logs_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                settings.logs_dir / LOG_FILE_NAME,
                maxBytes=LOG_FILE_BYTES,
                backupCount=LOG_FILE_BACKUPS,
                encoding="utf-8",
            )
        )
    except OSError:
        # A read-only or full data dir must not stop the app; stdout logging still works.
        logging.getLogger(__name__).warning("event=log_file_unavailable", exc_info=True)
    for handler in handlers:
        handler.set_name(_HANDLER_NAME)
        handler.setFormatter(formatter)
        root.addHandler(handler)

    # httpx logs every request URL at INFO, and the Discord webhook URL is a secret: whatever
    # LOG_LEVEL says, these stay at WARNING (create_app enforces the same for tests).
    # websockets logs handshake headers (incl. `Authorization: Basic`) at DEBUG, and the access
    # log isn't needed: keep them quiet too, so LOG_LEVEL=DEBUG can never print the password.
    for noisy in ("httpx", "httpcore", "websockets", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
