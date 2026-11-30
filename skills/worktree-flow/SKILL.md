---
name: worktree-flow
description: >-
  Standard workflow for creating task branches and fresh git worktrees from
  origin/main, enforcing branch naming rules, and safely pruning merged worktrees.
---

# Worktree & Branch Workflow

## Rules

1. **Branch naming:** Branch names MUST NEVER start with `codex` (case-insensitive,
   including `codex/` and `codex-`). Applies to local branches, worktrees, remote
   branches, and PR heads. Use short descriptive kebab-case names (e.g.
   `fix-mock-score-rounding`, `workflow-mise-ci-pilot`).
2. **PR base:** Every PR targets `main` (never a release branch).
3. **Fresh base:** Always branch from `origin/main` so worktrees do not carry stale
   base commits.

## Creating a worktree

If the repo defines `mise run wt:new`:
```sh
mise run wt:new -- <descriptive-branch-name>
```

Otherwise:
```sh
git fetch origin main
git worktree add -b <branch> "../$(basename "$(git rev-parse --show-toplevel)")-worktrees/<branch>" origin/main
```

## Safe pruning

Never delete a worktree with uncommitted changes or unmerged commits without explicit
owner confirmation.

```sh
git worktree list
# Verify merged into origin/main and clean before removing:
git -C <worktree-path> status --short
git branch --merged origin/main
git worktree remove <worktree-path>
git worktree prune -v
```
