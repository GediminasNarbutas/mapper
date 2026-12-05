"""Single source of configuration, read from environment variables.

A `.env` file is loaded as a convenience for local dev, but real environment
variables always win (docker compose passes them in via env_file).
"""

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from app.core.regions import REGION_KEYS

MIN_PASSWORD_LENGTH = 12
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
# Secrets that may come from a file (NAME_FILE) instead of the environment, see read_secret.
SECRET_NAMES = ("APP_PASSWORD", "DISCORD_WEBHOOK_URL")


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


def read_secret(environ: dict[str, str], name: str) -> str:
    """Value of secret `name`: the file named by `NAME_FILE` if set (Docker-secrets style), else
    the plain `NAME` variable. A file is preferred because environment variables stay readable
    in /proc/<pid>/environ for the whole life of the process (and of every same-uid process,
    including the browser), whereas a file is read once and not visible there. Surrounding
    whitespace (the trailing newline editors add) is stripped. Errors never echo the content."""
    path = environ.get(f"{name}_FILE", "").strip()
    if not path:
        return environ.get(name, "")
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise SettingsError(f"{name}_FILE ({path}) cannot be read: {type(exc).__name__}") from exc


def allowed_hosts_from(explicit: str, lan_bind_ip: str, public_base_url: str) -> tuple[str, ...]:
    """ALLOWED_HOSTS plus always: loopback names (the container healthcheck sends
    `Host: 127.0.0.1`), LAN_BIND_IP and the host of PUBLIC_BASE_URL, so the one URL the user
    will actually type works without extra config."""
    names = [n.strip().lower().strip("[]") for n in explicit.split(",") if n.strip()]
    extra = [
        "127.0.0.1",
        "localhost",
        lan_bind_ip.strip().lower(),
        (urlsplit(public_base_url).hostname or "").lower(),
    ]
    for name in extra:
        if name and name != "0.0.0.0" and name not in names:  # noqa: S104 - comparison only
            names.append(name)
    return tuple(names)


# Written into the image by the Dockerfile (version=..., commit=..., built_at=... lines).
BUILD_INFO_PATH = Path("/app/BUILD_INFO")


def read_build_info(path: Path) -> dict[str, str]:
    """version/commit/built_at baked into the image; empty when the file is missing or broken."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    info = {}
    for line in lines:
        key, _, value = line.partition("=")
        if value.strip():
            info[key.strip()] = value.strip()
    return info


# Bot-protected sources whose clearance cookies need one stable (headed) browser identity.
DEFAULT_HEADED_SOURCES = ("aruodas", "skelbiu")
# Sources run in a plain Chromium process that Playwright only attaches to over CDP, so the site
# sees no automation flags (navigator.webdriver is false). Owner decision, see scraping rules.
DEFAULT_UNAUTOMATED_SOURCES = ("aruodas",)
DEFAULT_NO_ROTATION_SOURCES = ("aruodas",)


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
    # Sources scraped in a headed browser (same identity as the CAPTCHA solve window); their
    # clearance cookies are bound to the browser's user agent, so headless runs would never reuse
    # a solve. Names are not validated, like `sources`.
    scrape_headed_sources: tuple[str, ...] = DEFAULT_HEADED_SOURCES
    # Sources launched without automation flags (always headed too). Names are not validated.
    scrape_unautomated_sources: tuple[str, ...] = DEFAULT_UNAUTOMATED_SOURCES
    scheduler_enabled: bool = True
    log_level: str = "INFO"
    # Politeness caps per source and run. A first run on a big site converges over a few days
    # instead of hammering it: detail pages are only fetched for listings without exact coords.
    scrape_max_pages: int = 20
    # Optional per-region override of scrape_max_pages: (region key, pages). A big city needs a
    # higher cap to be crawled to its end, which is what makes removal tracking possible.
    scrape_max_pages_regions: tuple[tuple[str, int], ...] = ()
    scrape_max_details: int = 100
    # Link check (does a stored listing's page still exist?), per source and run: how many of the
    # longest-unchecked listings to open (rotation), and the cap on listings that were missing
    # from this run's search results. 0 switches the respective part off.
    scrape_link_checks: int = 20
    scrape_link_checks_missing: int = 40
    # Rotation size for the bot-protected (headed) sources, which are touchier about page loads.
    scrape_link_checks_protected: int = 5
    # Sources with no weekly rotation at all (owner decision: aruodas challenges too readily).
    # Listings missing from a search are still checked.
    scrape_link_no_rotation_sources: tuple[str, ...] = DEFAULT_NO_ROTATION_SOURCES
    captcha_timeout_min: int = 30
    # M5: manual CAPTCHA solving (headed browser + on-demand virtual display).
    captcha_solve_enabled: bool = True
    # Base URL used in notifications, e.g. http://192.168.1.10:8080. Empty = built from APP_PORT.
    public_base_url: str = "http://127.0.0.1:8080"
    # Host header allow-list against DNS rebinding. Compared by host name only (port ignored),
    # case-insensitive. IPv6 literals are written without brackets.
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")
    # True inside the container (Dockerfile sets IN_CONTAINER=1): a CAPTCHA is then shown through
    # Xvfb + x11vnc + noVNC. Outside, a headed browser window just opens on the desktop.
    in_container: bool = False
    # Where x11vnc listens (container localhost only); the app proxies WebSocket -> this port.
    vnc_port: int = 5900
    # Tests only, env MAPPER_TEST_FAKE_BLOCK, honoured only together with MAPPER_TESTING=1 (so a
    # stray variable in a real deployment cannot swap the scraper for a fake): "1" simulates a
    # blocked source without any browser, "headed" also opens a real headed browser.
    # Never settable through the HTTP API.
    test_fake_block: str = ""
    # Build identity, baked into the image as /app/BUILD_INFO (docker/buildinfo.sh). "dev" =
    # running from a source checkout, "unknown" = an image built from a copy without git.
    app_version: str = "dev"
    app_commit: str = "unknown"
    app_built_at: str = "unknown"

    def max_pages_for(self, region: str | None) -> int:
        """Result-page cap per start URL for a (source, region) job."""
        return dict(self.scrape_max_pages_regions).get(region or "", self.scrape_max_pages)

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
        # Browser profiles hold cookies. chmod (not just mkdir's mode) so a directory created by
        # an older version, or by a looser umask, is tightened at every start.
        self.browser_dir.chmod(0o700)


def load_settings(environ: dict[str, str] | None = None, dotenv: Path | None = None) -> Settings:
    """Build Settings from the environment (and `.env` in the working dir if present).

    Pass `environ` explicitly (tests do) to skip both `.env` and os.environ.
    """
    from_process_env = environ is None
    if environ is None:
        load_dotenv(dotenv or Path(".env"))
        environ = dict(os.environ)

    user = environ.get("APP_USER", "").strip()
    password = read_secret(environ, "APP_PASSWORD")
    webhook_url = read_secret(environ, "DISCORD_WEBHOOK_URL")
    if from_process_env:
        # Keep the secrets out of anything that inherits os.environ later. NOTE: this does NOT
        # change /proc/<this pid>/environ, which always shows the environment the process was
        # started with; only the *_FILE variant keeps secrets out of there.
        for name in SECRET_NAMES:
            os.environ.pop(name, None)
    if not user:
        raise SettingsError("APP_USER is not set")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise SettingsError(f"APP_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters")
    # Guard against copying .env.example and forgetting to set a real password.
    if password.lower().startswith("change-me"):
        raise SettingsError("APP_PASSWORD is still a placeholder; set a real password in .env")

    try:
        captcha_timeout = int(environ.get("CAPTCHA_TIMEOUT_MIN", "30"))
    except ValueError as exc:
        raise SettingsError("CAPTCHA_TIMEOUT_MIN must be an integer") from exc

    def int_setting(name: str, default: int) -> int:
        try:
            return int(environ.get(name, str(default)))
        except ValueError as exc:
            raise SettingsError(f"{name} must be an integer") from exc

    def bool_setting(name: str, default: bool) -> bool:
        raw = environ.get(name, "").strip().lower()
        return default if not raw else raw not in ("0", "false", "no", "off")

    region_caps: list[tuple[str, int]] = []
    for key in REGION_KEYS:
        name = f"SCRAPE_MAX_PAGES_{key.upper()}"
        if environ.get(name, "").strip():
            pages = int_setting(name, 0)
            if pages < 1:
                raise SettingsError(f"{name} must be a positive integer")
            region_caps.append((key, pages))

    app_port = environ.get("APP_PORT", "8080").strip() or "8080"
    public_base_url = environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not public_base_url:
        public_base_url = f"http://127.0.0.1:{app_port}"
    if (
        urlsplit(public_base_url).scheme not in ("http", "https")
        or not urlsplit(public_base_url).hostname
    ):
        raise SettingsError("PUBLIC_BASE_URL must be an http(s) URL, e.g. http://192.168.1.10:8080")
    allowed_hosts = allowed_hosts_from(
        environ.get("ALLOWED_HOSTS", ""), environ.get("LAN_BIND_IP", ""), public_base_url
    )

    log_level = environ.get("LOG_LEVEL", "").strip().upper() or "INFO"
    if log_level not in LOG_LEVELS:
        raise SettingsError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}")

    source_names = tuple(n.strip() for n in environ.get("SOURCES", "").split(",") if n.strip())
    # Unset = default pair; set but empty = none.
    headed_raw = environ.get("SCRAPE_HEADED_SOURCES")
    headed_sources = (
        DEFAULT_HEADED_SOURCES
        if headed_raw is None
        else tuple(n.strip().lower() for n in headed_raw.split(",") if n.strip())
    )
    unautomated_raw = environ.get("SCRAPE_UNAUTOMATED_SOURCES")
    unautomated_sources = (
        DEFAULT_UNAUTOMATED_SOURCES
        if unautomated_raw is None
        else tuple(n.strip().lower() for n in unautomated_raw.split(",") if n.strip())
    )
    no_rotation_raw = environ.get("SCRAPE_LINK_NO_ROTATION_SOURCES")
    no_rotation_sources = (
        DEFAULT_NO_ROTATION_SOURCES
        if no_rotation_raw is None
        else tuple(n.strip().lower() for n in no_rotation_raw.split(",") if n.strip())
    )
    in_container = environ.get("IN_CONTAINER") == "1"
    if in_container:
        # Only the file baked into the image counts: environment variables (.env, compose) must
        # not be able to make a container claim another build. Missing file = "unknown".
        info = read_build_info(BUILD_INFO_PATH)
        build = {k: info.get(k, "unknown") for k in ("version", "commit", "built_at")}
    else:
        # Source checkout: "dev", with an env override for tests and experiments.
        build = {
            "version": environ.get("APP_VERSION", "").strip() or "dev",
            "commit": environ.get("APP_COMMIT", "").strip() or "unknown",
            "built_at": environ.get("APP_BUILT_AT", "").strip() or "unknown",
        }
    return Settings(
        app_user=user,
        app_password=password,
        data_dir=Path(environ.get("DATA_DIR", "./data")),
        discord_webhook_url=webhook_url,
        scrape_cron=environ.get("SCRAPE_CRON", "0 4 * * *"),
        tz=environ.get("TZ", "Europe/Vilnius"),
        sources=source_names,
        scrape_headed_sources=headed_sources,
        scrape_unautomated_sources=unautomated_sources,
        scrape_link_no_rotation_sources=no_rotation_sources,
        scheduler_enabled=environ.get("SCHEDULER_ENABLED", "true").strip().lower()
        not in ("0", "false", "no", "off"),
        log_level=log_level,
        scrape_max_pages=int_setting("SCRAPE_MAX_PAGES", 20),
        scrape_max_pages_regions=tuple(region_caps),
        scrape_max_details=int_setting("SCRAPE_MAX_DETAILS", 100),
        scrape_link_checks=int_setting("SCRAPE_LINK_CHECKS", 20),
        scrape_link_checks_missing=int_setting("SCRAPE_LINK_CHECKS_MISSING", 40),
        scrape_link_checks_protected=int_setting("SCRAPE_LINK_CHECKS_PROTECTED", 5),
        captcha_timeout_min=captcha_timeout,
        captcha_solve_enabled=bool_setting("CAPTCHA_SOLVE_ENABLED", True),
        public_base_url=public_base_url,
        allowed_hosts=allowed_hosts,
        in_container=in_container,
        test_fake_block=(
            environ.get("MAPPER_TEST_FAKE_BLOCK", "").strip().lower()
            if environ.get("MAPPER_TESTING") == "1"
            else ""
        ),
        app_version=build["version"],
        app_commit=build["commit"],
        app_built_at=build["built_at"],
    )
