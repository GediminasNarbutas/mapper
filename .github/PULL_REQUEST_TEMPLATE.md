## What and why

## Checks
- [ ] `uv run ruff check . && uv run ruff format --check .`
- [ ] `uv run pytest` (and `uv run pytest -m e2e` for UI changes)
- [ ] New or changed fixtures pass `uv run python scripts/check_fixtures.py` (no personal data)
- [ ] No live site was loaded beyond one page per site, and nothing bypasses a CAPTCHA or block
- [ ] Docs updated (`README.md`, `docs/`, `.claude/rules/` where behaviour changed)
