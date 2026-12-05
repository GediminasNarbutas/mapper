#!/usr/bin/env bash
# Build and start the container with its git version visible and baked in.
#   bash scripts/build.sh            -> docker compose up -d --build
#   bash scripts/build.sh --no-cache -> extra arguments go to `docker compose up -d --build`
# Run it with `bash` (an SMB copy loses the executable bit). The version ends up in the OCI
# labels, an extra image tag (mapper:<version>, next to mapper:local that compose runs), the
# startup log and the side panel of the UI, so a stale image is never mistaken for the current code.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# A copy without .git (e.g. files copied over SMB) or a git that refuses the directory (Unraid:
# "dubious ownership", fix with `git config --global --add safe.directory "$PWD"`) cannot know
# its version: build anyway, but show git's own message and label the image 'unknown'.
if ! APP_VERSION=$(git describe --tags --always --dirty 2>&1); then
    echo "WARNING: git could not determine the version, the image will be labelled 'unknown':" >&2
    echo "  ${APP_VERSION}" >&2
    APP_VERSION=unknown
    APP_COMMIT=unknown
else
    APP_COMMIT=$(git rev-parse HEAD)
fi
APP_BUILT_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
# A docker tag cannot contain "/" or "+", and describe output could in theory.
APP_VERSION=${APP_VERSION//[^A-Za-z0-9_.-]/-}
export APP_VERSION APP_COMMIT APP_BUILT_AT

echo "=================================================================="
echo "Building mapper ${APP_VERSION} (commit ${APP_COMMIT:0:12}, ${APP_BUILT_AT})"
if [[ "$APP_VERSION" == *-dirty ]]; then
    echo "WARNING: uncommitted changes are included in this build (version ends in -dirty)."
fi
# `describe --dirty` ignores untracked files, but the Dockerfile copies them into the image.
if [[ "$APP_VERSION" != unknown ]] && [[ -n "$(git status --porcelain --untracked-files=normal -- app seed)" ]]; then
    echo "WARNING: untracked files under app/ or seed/ are included in this build:"
    git status --porcelain --untracked-files=normal -- app seed | sed 's/^/  /'
fi
echo "=================================================================="

docker compose up -d --build "$@"

# Compose runs the fixed name mapper:local; this extra tag shows the version in `docker images`.
if [[ "$APP_VERSION" != unknown ]]; then
    docker tag mapper:local "mapper:${APP_VERSION}"
fi

echo
echo "Running container:"
container=$(docker compose ps -q app | head -n 1)
if [[ -n "$container" ]]; then
    docker inspect --format \
        '  version={{index .Config.Labels "org.opencontainers.image.version"}} commit={{index .Config.Labels "org.opencontainers.image.revision"}} built={{index .Config.Labels "org.opencontainers.image.created"}}' \
        "$container"
else
    echo "  (no running container found; check: docker compose ps)"
fi
