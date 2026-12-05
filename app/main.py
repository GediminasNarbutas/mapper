"""FastAPI app factory."""

import json
import logging
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import area, captcha, health, listings, location, regions, runs
from app.core.geo import ring_to_geojson, validate_polygon
from app.core.regions import validate_seeds
from app.db import repo
from app.db.connection import connect, migrate
from app.logging_setup import configure_logging
from app.scheduler import create_scheduler
from app.security import install_security
from app.settings import Settings, load_settings

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "web" / "static"
SEED_AREA = Path(__file__).parents[1] / "seed" / "default_area.geojson"


def seed_default_area(conn: sqlite3.Connection) -> None:
    """First start only: store the bundled Palanga polygon as its default area. Other regions
    get theirs on first access (see app/api/regions.py ensure_area)."""
    if repo.count_areas(conn, "palanga") > 0:
        return
    geojson = json.loads(SEED_AREA.read_text(encoding="utf-8"))
    ring = validate_polygon(geojson)  # a broken seed file should fail loudly at startup
    # Store the normalized ring (closed, floats), same as API saves, so history/UI agree.
    repo.insert_default_area(conn, json.dumps(ring_to_geojson(ring)))


def log_build_version(settings: Settings) -> None:
    """First log line of every start: which build is this. An image without a version was
    built from a copy git could not read, so it may be stale; that deserves a warning."""
    log.info(
        "event=startup version=%s commit=%s built_at=%s",
        settings.app_version,
        settings.app_commit,
        settings.app_built_at,
    )
    if settings.in_container and settings.app_version == "unknown":
        log.warning(
            "event=build_version_unknown hint=%s",
            "no_usable_.git_at_build_time;_build_from_a_git_checkout_or_with_scripts/build.sh",
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    # Loading settings here (not at import time) means a missing/short password fails startup
    # with a clear error, and tests can pass their own Settings.
    if settings is None:
        # Production path (uvicorn). Tests pass their own Settings and keep pytest's log capture
        # and the default umask.
        settings = load_settings()
        # Everything the app creates in data/ (db, browser cookies, logs) is private to its uid.
        os.umask(0o077)
        configure_logging(settings)
    # httpx logs every request URL at INFO, and the Discord webhook URL is a secret: whatever the
    # root logger is set to, these two stay quiet.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        log_build_version(settings)
        validate_seeds()  # a broken region seed fails startup, not a later click
        settings.ensure_dirs()
        conn = connect(settings.db_path)
        migrate(conn)
        seed_default_area(conn)
        app.state.db = conn
        # No run can be alive at startup; close rows a killed process left at 'running'.
        repo.fail_stale_runs(conn)
        scheduler = create_scheduler(settings) if settings.scheduler_enabled else None
        if scheduler is not None:
            scheduler.start()
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.shutdown(wait=False)
            conn.close()

    # No interactive docs: smaller attack surface, and nobody needs them on a private tool.
    app = FastAPI(
        title="Mapper", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.settings = settings

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default answer echoes the rejected input, and JSON cannot carry NaN or
        # Infinity: a body like {"lat": NaN} turned the 422 into a 500. Keep only where and why.
        detail = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})

    install_security(app, settings)
    app.include_router(health.router)
    app.include_router(area.router)
    app.include_router(regions.router)
    app.include_router(runs.router)
    app.include_router(listings.router)
    app.include_router(location.router)
    app.include_router(captcha.router)
    app.state.captcha_tokens = captcha.TokenStore()
    # Thumbnails live on disk (not in the image). StaticFiles refuses paths that escape the
    # directory, and the security middleware covers it. check_dir=False: the folder is created
    # in the lifespan, after this line runs.
    app.mount(
        "/thumbs", StaticFiles(directory=settings.thumbnails_dir, check_dir=False), name="thumbs"
    )
    # Covered by the security middleware like every other route (auth required).
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    # Lets `uvicorn app.main:app` work without building the app (and reading .env) when this
    # module is merely imported, e.g. by tests.
    if name == "app":
        # uvicorn resolves "app.main:app" twice (once to validate, once to serve). load_settings
        # removes the secrets from os.environ, so a second create_app() would not find the
        # password: build once and hand out the same instance.
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
