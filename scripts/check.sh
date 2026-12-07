#!/usr/bin/env bash
# The same checks CI runs, locally, so a push does not start a CI run that was going to fail.
#   bash scripts/check.sh          lint, format, fixture redaction, unit tests (about a minute)
#   bash scripts/check.sh --full   the above plus the browser tests (several minutes)
# Run --full before pushing a change to the UI (app/web/), the API or the database.
set -euo pipefail
cd "$(dirname "$0")/.."

uv run ruff check .
uv run ruff format --check .
uv run python scripts/check_fixtures.py
uv run pytest -q
if [[ "${1:-}" == "--full" ]]; then
    uv run pytest -m e2e -q
fi
echo "All local checks passed."
