#!/bin/sh
# Prints the build identity the app shows (version=, commit=, built_at=) for the source tree in $1.
# Run by the throwaway "buildinfo" stage of docker/Dockerfile.
#
# scripts/build.sh passes APP_VERSION / APP_COMMIT / APP_BUILT_AT and those win. A plain
# `docker compose up -d --build` (or Unraid's Compose button) passes "unknown", so they are read
# from the .git folder of the build context instead. Without a usable .git they stay "unknown".
set -eu

src=$1
version=${APP_VERSION:-unknown}
commit=${APP_COMMIT:-unknown}
built_at=${APP_BUILT_AT:-unknown}

# The checkout may belong to another user than the build (safe.directory), come from a file
# system without Unix permissions (filemode), and must not be written to.
repo_git() {
    git -c safe.directory='*' -c core.filemode=false --no-optional-locks -C "$src" "$@"
}

if [ "$version" = unknown ]; then
    if described=$(repo_git describe --tags --always) &&
        head=$(repo_git rev-parse HEAD) &&
        # Only what goes into the image can make it "dirty": .dockerignore hides docs, tests
        # and more, which git would otherwise report as deleted.
        changed=$(repo_git status --porcelain --untracked-files=normal -- \
            app seed docker pyproject.toml uv.lock .python-version); then
        if [ -n "$changed" ]; then
            described="${described}-dirty"
        fi
        version=$(printf '%s' "$described" | tr -c 'A-Za-z0-9_.-' '-')
        commit=$head
    else
        echo "WARNING: no usable .git in the build context, the version stays 'unknown'" >&2
    fi
fi

if [ "$built_at" = unknown ]; then
    built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
fi

printf 'version=%s\ncommit=%s\nbuilt_at=%s\n' "$version" "$commit" "$built_at"
