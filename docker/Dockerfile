# Base tag must match the locked playwright version in uv.lock (1.64.1): the Python client
# only drives the browser build that ships in the same-version image.
# Pinned by digest (multi-arch index) so a rebuilt tag upstream cannot change what we run; to
# update: bump the tag, then `docker buildx imagetools inspect <image>:<tag>` and paste the digest.
FROM mcr.microsoft.com/playwright/python:v1.65.3-noble@sha256:480ed4660a817474a498c4d4f8cd58871a6d4354e57aa048d8ed53c3f2cc17f6 AS base

# Throwaway stage: works out which build this is. It is the only place that sees the .git folder;
# the final image gets nothing from here but the small BUILD_INFO file.
FROM base AS buildinfo
COPY . /src
ARG APP_VERSION=unknown
ARG APP_COMMIT=unknown
ARG APP_BUILT_AT=unknown
RUN sh /src/docker/buildinfo.sh /src > /BUILD_INFO && cat /BUILD_INFO

FROM base

# uv 0.5.9, pinned by digest like the base image.
COPY --from=ghcr.io/astral-sh/uv:0.5.9@sha256:ba36ea627a75e2a879b7f36efe01db5a24038f8d577bd7214a6c99d5d4f4b20c /uv /usr/local/bin/uv

# Xvfb (virtual screen) + x11vnc (VNC server for it): started on demand by the app while a
# human solves a CAPTCHA, and (Xvfb only, :98, no VNC) while headed sources are scraped
# (app/scraping/display.py). No window manager, no noVNC server package:
# the app itself bridges WebSocket <-> VNC and serves the noVNC client from its static files.
RUN apt-get update \
    && apt-get install -y --no-install-recommends xvfb x11vnc \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Use the image's own Python 3.12 (never download one) and keep the venv outside the
# source tree so it is easy to reason about.
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_COMPILE_BYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/app/data \
    IN_CONTAINER=1
# IN_CONTAINER=1 makes app/scraping/browser.py start Chromium without its own sandbox: the
# hardened container (non-root uid, cap_drop ALL, no user namespaces) cannot create one, and the
# container itself is the isolation boundary there.

# Dependencies first so this layer is cached until the lock file changes.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY seed ./seed

# Build identity. The image contains no .git; /app/BUILD_INFO is the only record of what it was
# built from. scripts/build.sh passes the three ARGs (they also become the OCI labels); a plain
# `docker compose up --build` leaves the labels "unknown" but BUILD_INFO is still read from git
# by the buildinfo stage. Declared after the dependency layers on purpose: a new version string
# then never invalidates the cached uv sync.
ARG APP_VERSION=unknown
ARG APP_COMMIT=unknown
ARG APP_BUILT_AT=unknown
LABEL org.opencontainers.image.version=$APP_VERSION \
      org.opencontainers.image.revision=$APP_COMMIT \
      org.opencontainers.image.created=$APP_BUILT_AT
# A file, not ENV: the app reads the version from here, so `env_file: .env` or a compose
# `environment:` entry cannot make the running container claim a different build.
COPY --from=buildinfo /BUILD_INFO /app/BUILD_INFO

# Only /app/data is writable at runtime. The compose file runs the container as
# PUID:PGID (Unraid default 99:100) without any capabilities; pwuser is the fallback
# when the image is run without compose.
RUN mkdir -p /app/data && chown pwuser /app/data
USER pwuser

EXPOSE 8080

# Python stdlib instead of curl so the check has no extra dependency.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/health', timeout=4)"]

# Listening on 0.0.0.0 is only inside the container; the host-side publish is restricted
# to LAN_BIND_IP by docker-compose.yml.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-proxy-headers", "--ws-max-size", "65536"]
