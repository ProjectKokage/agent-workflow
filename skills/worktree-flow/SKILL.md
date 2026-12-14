---
name: worktree-flow
description: >-
  Standard workflow for creating task branches and fresh git worktrees from
  origin/main, enforcing non-codex branch naming, keeping store/production
  release builds strictly on primary clean main via release:preflight, and
  safely pruning merged worktrees.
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
4. **Worktree location:** Keep the primary checkout free for clean `main`. Every
   linked task worktree lives under `../<repo>-worktrees/<branch>` — never create
   ad-hoc sibling directories outside `<repo>-worktrees/` or inside `/tmp`.
5. **Store & production release builds (banned in worktrees):** Never build store
   release artifacts (`.aab`, `.xcarchive`, `.ipa`, or `mise run release:app`) inside
   a linked worktree or on an unmerged branch. Land the version/release-prep PR into
   `main` first, fast-forward the primary checkout to `origin/main`, and run the
   release build strictly from the primary checkout gated by `mise run release:preflight`
   (`templates/release-preflight.sh`).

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

## Store & Production Release Builds (Primary `main` Only)

Linked worktrees (`*-worktrees/<branch>`) and non-`main` branches are strictly for
development, testing, and PR verification — **never** build store release artifacts
(`.xcarchive`, `.ipa`, `.aab`) or leave shipped dSYMs / R8 `mapping.txt` inside a
worktree or on an unmerged/dirty branch. Deleting a merged worktree destroys
gitignored crash-symbolication files and breaks 1-to-1 commit provenance.

Before any store release build:

1. Land all release changes (including version/build bumps) via PR merged into `main`.
2. Switch the **primary repository checkout** (`git rev-parse --git-dir` equals
   `git rev-parse --git-common-dir`) to clean `main` synced with `origin/main`
   (stash any unrelated WIP first without discarding it).
3. Run the fail-closed preflight check (`mise run release:preflight` or
   `store-release-preflight`) — refuse to build if it fails.
4. Keep durable copies of shipped artifacts (`.xcarchive`, `.aab`, `mapping.txt`,
   plus a SHA-256 `release-manifest.json`) in the primary checkout (e.g.
   `output/release-<version>-<short_sha>/`), never in a disposable worktree.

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
