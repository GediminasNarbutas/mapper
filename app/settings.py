"""Single source of configuration, read from environment variables.

A `.env` file is loaded as a convenience for local dev, but real environment
variables always win (docker compose passes them in via env_file).
"""

import os
from dataclasses import dataclass
from pathlib import Path

MIN_PASSWORD_LENGTH = 12


class SettingsError(RuntimeError):
    """Raised on startup when configuration is unsafe or invalid."""


def load_dotenv(path: Path, environ: dict[str, str] | None = None) -> None:
    """Tiny .env parser: KEY=VALUE lines, # comments. Never overrides existing vars."""
    env = os.environ if environ is None else environ
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        env.setdefault(key.strip(), value)


@dataclass(frozen=True)
class Settings:
    app_user: str
    app_password: str
    data_dir: Path
    discord_webhook_url: str = ""
    scrape_cron: str = "0 4 * * *"
    tz: str = "Europe/Vilnius"
    # Enabled source names; empty means "every implemented source".
    sources: tuple[str, ...] = ()
    scheduler_enabled: bool = True
    # Politeness caps per source and run. A first run on a big site converges over a few days
    # instead of hammering it: detail pages are only fetched for listings without exact coords.
    scrape_max_pages: int = 20
    scrape_max_details: int = 100
    captcha_timeout_min: int = 15

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mapper.db"

    @property
    def browser_dir(self) -> Path:
        return self.data_dir / "browser"

    @property
    def thumbnails_dir(self) -> Path:
        return self.data_dir / "thumbnails"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def home_dir(self) -> Path:
        # HOME of the container user (see docker-compose.yml); unused outside Docker.
        return self.data_dir / "home"

    def __repr__(self) -> str:
        # Custom repr so secrets (password, webhook URL) never reach logs or tracebacks.
        return f"Settings(app_user={self.app_user!r}, data_dir={str(self.data_dir)!r}, ...)"

    def ensure_dirs(self) -> None:
        for d in (
            self.data_dir,
            self.browser_dir,
            self.thumbnails_dir,
            self.logs_dir,
            self.home_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


def load_settings(environ: dict[str, str] | None = None, dotenv: Path | None = None) -> Settings:
    """Build Settings from the environment (and `.env` in the working dir if present).

    Pass `environ` explicitly (tests do) to skip both `.env` and os.environ.
    """
    if environ is None:
        load_dotenv(dotenv or Path(".env"))
        environ = dict(os.environ)

    user = environ.get("APP_USER", "").strip()
    password = environ.get("APP_PASSWORD", "")
    if not user:
        raise SettingsError("APP_USER is not set")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise SettingsError(f"APP_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters")
    # Guard against copying .env.example and forgetting to set a real password.
    if password.lower().startswith("change-me"):
        raise SettingsError("APP_PASSWORD is still a placeholder; set a real password in .env")

    try:
        captcha_timeout = int(environ.get("CAPTCHA_TIMEOUT_MIN", "15"))
    except ValueError as exc:
        raise SettingsError("CAPTCHA_TIMEOUT_MIN must be an integer") from exc

    def int_setting(name: str, default: int) -> int:
        try:
            return int(environ.get(name, str(default)))
        except ValueError as exc:
            raise SettingsError(f"{name} must be an integer") from exc

    source_names = tuple(n.strip() for n in environ.get("SOURCES", "").split(",") if n.strip())
    return Settings(
        app_user=user,
        app_password=password,
        data_dir=Path(environ.get("DATA_DIR", "./data")),
        discord_webhook_url=environ.get("DISCORD_WEBHOOK_URL", ""),
        scrape_cron=environ.get("SCRAPE_CRON", "0 4 * * *"),
        tz=environ.get("TZ", "Europe/Vilnius"),
        sources=source_names,
        scheduler_enabled=environ.get("SCHEDULER_ENABLED", "true").strip().lower()
        not in ("0", "false", "no", "off"),
        scrape_max_pages=int_setting("SCRAPE_MAX_PAGES", 20),
        scrape_max_details=int_setting("SCRAPE_MAX_DETAILS", 100),
        captcha_timeout_min=captcha_timeout,
    )
