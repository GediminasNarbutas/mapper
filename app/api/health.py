from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/health")
def health() -> dict[str, str]:
    # Unauthenticated (container healthcheck): deliberately says nothing about the build.
    return {"status": "ok"}


@router.get("/api/version")
def version(request: Request) -> dict[str, str]:
    """Which build is running. Behind the normal auth, unlike /health."""
    s = request.app.state.settings
    return {"version": s.app_version, "commit": s.app_commit, "built_at": s.app_built_at}
