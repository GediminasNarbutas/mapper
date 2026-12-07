# Contributing

Thanks for looking. This is a small personal project; small, focused pull requests are easiest to
review. For anything big, open an issue first so we agree on the direction.

## Set up

```
uv sync                              # Python 3.12, dev tools included
uv run playwright install chromium   # only for the browser tests
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8080
```

Copy `.env.example` to `.env` and set `APP_PASSWORD` (12+ characters). Layout, conventions and the
tech stack are in `CLAUDE.md` and `docs/PLAN.md`; the test layers are in `docs/TESTING.md`.

## Before you open a pull request

```
uv run ruff check . && uv run ruff format --check .
uv run pytest                      # unit + fixture tests, offline
uv run pytest -m e2e               # browser tests, after UI changes
uv run python scripts/check_fixtures.py
```

CI runs the same checks plus CodeQL, a secret scan and a Docker build.

## Rules that matter here

- **Conventional Commits** (`feat(capital): ...`, `fix(ui): ...`, `docs: ...`). Tests come with the
  change. Keep it plain: functions over classes, comments explain *why*.
- **New dependencies** need a written reason in the pull request. Prefer the standard library.
- **Adding or changing a source** follows `docs/adding-a-source.md`: saved fixtures first, parser
  tests, and at most **one** live page load per site while verifying. Never load aruodas or skelbiu
  headless.
- **Fixtures must be redacted**: no phone numbers, e-mails, seller or agent names, tokens. Run the
  fixture checker; git history keeps whatever you commit.
- **Be polite to the sites**: the rate limits in `.claude/rules/scraping.md` are not optional. A
  change that makes the tool faster or harder to detect will not be accepted.
- **No CAPTCHA or block circumvention**: no solver services, stealth plugins, proxy rotation or
  faked challenge clicks. Blocked sites are solved by a human through the app's CAPTCHA page.
- **Security-sensitive changes** (auth, network exposure, container, secrets) must keep the rules in
  `.claude/rules/security.md`. Report vulnerabilities privately, see `SECURITY.md`.

## Using AI assistants

The repository contains `CLAUDE.md` and `.claude/rules/` for AI coding assistants. You are welcome
to use any tool, but you are responsible for what you submit: read it, run the checks, and keep the
rules above.
