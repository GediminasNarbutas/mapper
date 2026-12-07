# Autonomous execution workflow

## Source of truth
- `docs/PLAN.md` holds milestones and tasks. Each task is a checkbox. Update the checkbox **in the same commit**
  that completes the task.
- Git history + tags `m0`…`m10` = completed gates.

## Resume procedure (start of every session)
1. `git status`, `git log --oneline -15`, `git tag -l "m*"`.
2. Read `docs/PLAN.md` and find the first milestone without a tag, then its first unchecked task.
3. If the working tree is dirty: inspect the diff, then finish or revert the half-done task. Never blindly `git checkout .`.
4. Re-run `uv run pytest` to confirm the last gate is still green before continuing.
5. Optional: `ecc:resume-session` if a session file exists in `~/.claude/session-data/`.

## Model routing
| Work | Model | How |
|---|---|---|
| Planning, architecture decisions, debugging stuck loops | Fable (fall back to Opus if Fable is unavailable) | main session on Fable, or `Agent` with `model: fable` (e.g. `ecc:planner`, `ecc:architect`, `Plan`); retry with `model: opus` if the Fable call fails |
| Implementation: scrapers, API, DB, frontend, Docker, tests | Sonnet | `Agent` with `model: sonnet` (e.g. `ecc:tdd-guide`, `general-purpose`) |
| Checking and verifying other agents' work: code review, milestone gate review, security review, verification runs | Opus | `Agent` with `model: opus` (e.g. `ecc:code-reviewer`, `ecc:python-reviewer`, `ecc:security-reviewer`) |
| Simple tasks: docs, fixture capture, formatting, simple lookups, changelog | Haiku | `Agent` with `model: haiku` (e.g. `ecc:doc-updater`, `Explore`) |

An agent never verifies its own output: work implemented by Sonnet is reviewed by Opus before its task is checked off.

## ECC capabilities to use
- Planning/review: `ecc:planner`, `ecc:architect`, `ecc:code-reviewer`, `ecc:python-reviewer`,
  `ecc:security-reviewer`
- Building: `ecc:tdd-guide` (tests first), `ecc:build-error-resolver`, skills `ecc:fastapi-patterns`,
  `ecc:python-testing`, `ecc:docker-patterns`, `ecc:frontend-patterns`
- Gates: `ecc:verification-loop`, `ecc:checkpoint`, `ecc:quality-gate`
- Continuity: `ecc:save-session` at the end of each milestone, `ecc:resume-session` on restart
- E2E/UI checks: `ecc:e2e-runner` or `ecc:browser-qa` against the running app at M2, M4, M10

## GateGuard (kept enabled by decision)
ECC's GateGuard blocks the first Bash call per session **and the first Write/Edit of each file** with a
"Fact-Forcing Gate" error. That is expected: state the facts it asks for (current request, what the
command/file does, which loader reads it, that nothing existing covers it), then retry the same call.
Don't disable the hook and don't treat it as a failure. Subagent prompts must include this instruction
and quote the milestone task they're working on, so they have a "verbatim instruction" to cite.

## Gate definition (every milestone)
A milestone is complete only when **all** of these hold:
1. All its tasks are checked in PLAN.md.
2. `uv run ruff check .` and `uv run pytest` pass.
3. The milestone's specific acceptance checks pass (listed in PLAN.md).
4. The review agent named in the milestone reports no HIGH/CRITICAL findings.
5. Commit `mN: <summary>` + tag `mN`, then `git push origin <branch> --tags`.

If a gate fails 3 times in a row on the same issue: stop, write the blocker into PLAN.md under
"Blockers", commit as `wip(mN): blocked — <reason>`, push, and end the session with a summary.

## Git
- Work branch: `feat/v1`. Never commit to `master`, never force-push, never rewrite pushed history.
  The user merges to master.
- Commit messages: Conventional Commits. End with the attribution trailer configured by the harness.
- Small commits within a milestone are fine. The tag marks the gate.
- **Green locally before every push, and few pushes.** Run `bash scripts/check.sh` (ruff, format,
  fixture check, unit tests) before `git push`, and `bash scripts/check.sh --full` (adds the
  browser tests) when `app/web/`, the API or the database changed. Do not push to find out
  whether tests pass: each push to a pull request starts about six minutes of CI jobs. Batch
  commits, push once, open pull requests as drafts until local checks pass, and after a CI
  failure reproduce and fix it locally before pushing again (Linux-only browser failures: run the
  suite in the Playwright Linux image).
- **No leftover branches or worktrees.** Once a pull request is merged and `master` is synced,
  nothing of it may remain: GitHub deletes the remote branch on merge (repository setting), and
  `bash scripts/cleanup-branches.sh` syncs `master` and deletes the local branch and its worktree
  (squash merges are invisible to `git branch --merged`, so it uses "remote branch gone"). Run it
  after every merge, and remove an abandoned branch or worktree (`git worktree remove`,
  `git branch -D`, `git push origin --delete`) when you drop its pull request. Never leave stale
  `worktree-*` or `claude/*` branches around.
- GitHub issues are closed only once the fix is on `master`, i.e. the pull request is merged (owner
  decision 2026-12-05). Never close an issue by hand while the fix is only on a work branch. In
  commits use `Refs #N`; put `Closes #N` in the pull request description so the merge closes it.

## Stop-and-ask conditions (the only times to interrupt the user)
- A new dependency outside the approved list seems necessary.
- robots.txt or ToS clearly forbids the needed scraping path.
- A secret/credential is needed that isn't in `.env`.
- Docker isn't available when a container task starts.
- Any destructive action outside `data/` or the repo working tree.
