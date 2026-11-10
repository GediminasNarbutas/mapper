"""FastAPI app factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.api import health
from app.db.connection import connect, migrate
from app.security import install_security
from app.settings import Settings, load_settings

STATIC_DIR = Path(__file__).parent / "web" / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    # Loading settings here (not at import time) means a missing/short password fails startup
    # with a clear error, and tests can pass their own Settings.
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings.ensure_dirs()
        conn = connect(settings.db_path)
        migrate(conn)
        app.state.db = conn
        try:
            yield
        finally:
            conn.close()

    # No interactive docs: smaller attack surface, and nobody needs them on a private tool.
    app = FastAPI(
        title="Mapper", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.settings = settings
    install_security(app, settings)
    app.include_router(health.router)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


def __getattr__(name: str) -> FastAPI:
    # Lets `uvicorn app.main:app` work without building the app (and reading .env) when this
    # module is merely imported, e.g. by tests.
    if name == "app":
        return create_app()
    raise AttributeError(name)
