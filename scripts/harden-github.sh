#!/usr/bin/env bash
# Apply the repository protections that are only available once the repository is PUBLIC
# (rulesets and secret scanning need a paid plan on private repos). Run it once, right after
# making the repository public, with an authenticated GitHub CLI (`gh auth login`) of the owner:
#   bash scripts/harden-github.sh [owner/repo]
# Safe to repeat: rulesets are created only when missing; settings are simply set again.
set -euo pipefail

REPO=${1:-$(gh repo view --json nameWithOwner --jq .nameWithOwner)}
if [[ "$(gh repo view "$REPO" --json visibility --jq .visibility)" != "PUBLIC" ]]; then
    echo "$REPO is not public yet: make it public first (Settings > General > Danger zone)." >&2
    exit 1
fi
echo "Hardening $REPO"

# 1. Security features.
gh api -X PATCH "repos/$REPO" --input - >/dev/null <<'JSON'
{"security_and_analysis": {
  "secret_scanning": {"status": "enabled"},
  "secret_scanning_push_protection": {"status": "enabled"},
  "dependabot_security_updates": {"status": "enabled"}}}
JSON
gh api -X PUT "repos/$REPO/vulnerability-alerts" >/dev/null           # Dependabot alerts
gh api -X PUT "repos/$REPO/private-vulnerability-reporting" >/dev/null # "Report a vulnerability"

# 2. Actions: read-only default token, workflows of first-time outside contributors need approval.
gh api -X PUT "repos/$REPO/actions/permissions/workflow" \
    -f default_workflow_permissions=read -F can_approve_pull_request_reviews=false >/dev/null
gh api -X PUT "repos/$REPO/actions/permissions/fork-pr-contributor-approval" \
    -f approval_policy=all_external_contributors >/dev/null

# 3. Merge policy: squash only (one commit per pull request on master, titled like the PR),
# merged branches are deleted, auto-merge may be switched on per pull request.
gh api -X PATCH "repos/$REPO" --input - >/dev/null <<'JSON'
{"allow_squash_merge": true, "allow_merge_commit": false, "allow_rebase_merge": false,
 "squash_merge_commit_title": "PR_TITLE", "squash_merge_commit_message": "PR_BODY",
 "delete_branch_on_merge": true, "allow_auto_merge": true, "allow_update_branch": true}
JSON

# 4. Rulesets (created only if no ruleset of that name exists).
existing=$(gh api "repos/$REPO/rulesets" --jq ".[].name")
have() { grep -qx "$1" <<<"$existing"; }

if ! have "protect master"; then
gh api -X POST "repos/$REPO/rulesets" --input - >/dev/null <<'JSON'
{"name": "protect master", "target": "branch", "enforcement": "active",
 "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
 "bypass_actors": [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "pull_request"}],
 "rules": [
  {"type": "deletion"},
  {"type": "non_fast_forward"},
  {"type": "pull_request", "parameters": {"required_approving_review_count": 0,
     "dismiss_stale_reviews_on_push": false, "require_code_owner_review": false,
     "require_last_push_approval": false, "required_review_thread_resolution": false}},
  {"type": "required_status_checks", "parameters": {"strict_required_status_checks_policy": false,
     "required_status_checks": [
       {"context": "Lint, unit tests, fixtures"}, {"context": "Browser tests"},
       {"context": "Dependency audit"}, {"context": "Docker image builds and starts"},
       {"context": "gitleaks"}]}}]}
JSON
echo "created ruleset: protect master"
fi

if ! have "protect release tags"; then
gh api -X POST "repos/$REPO/rulesets" --input - >/dev/null <<'JSON'
{"name": "protect release tags", "target": "tag", "enforcement": "active",
 "conditions": {"ref_name": {"include": ["refs/tags/v*"], "exclude": []}},
 "bypass_actors": [],
 "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "update"}]}
JSON
echo "created ruleset: protect release tags"
fi

echo "Done. Still manual: set the GHCR package to public after the first release"
echo "(GitHub: your profile > Packages > mapper > Package settings > Change visibility)."
