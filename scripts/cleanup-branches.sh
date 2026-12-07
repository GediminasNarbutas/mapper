#!/usr/bin/env bash
# Leave no leftovers after a pull request is merged: switch to master, sync it, then delete every
# local branch (and its worktree) whose remote branch is gone. GitHub deletes the remote branch on
# merge, and squash merges are not seen by `git branch --merged`, so "upstream gone" is the signal.
# Branches that were never pushed, or are still on the remote, are left alone and listed.
#   bash scripts/cleanup-branches.sh
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

if [[ -n "$(git status --porcelain)" ]]; then
    echo "Working tree has changes: commit or stash them first." >&2
    exit 1
fi
git switch master
git pull --ff-only
git fetch --prune

gone=$(git for-each-ref --format='%(refname:short) %(upstream:track)' refs/heads |
    awk '$2 == "[gone]" {print $1}')
for branch in $gone; do
    # A branch checked out in another worktree cannot be deleted until that worktree is removed.
    path=$(git worktree list --porcelain |
        awk -v b="refs/heads/$branch" '/^worktree /{p=$2} $1=="branch" && $2==b {print p}')
    if [[ -n "$path" ]]; then
        git worktree remove "$path"
        echo "removed worktree $path"
    fi
    git branch -D "$branch"
done
git worktree prune

echo "Left over (not merged, or never pushed):"
git branch --format='  %(refname:short)' | grep -v '^  master$' || echo "  none"
