# release-preflight

A fail-closed check that a store or production release build runs only in the
primary checkout root, on clean `main` matching `origin/main`. It refuses a
linked worktree, a symlinked path, a subdirectory, another branch, dirty
tracked files, `GIT_*` overrides, the dev or staging settings a repository
names, and sibling checkouts that are symlinks, linked worktrees or dirty.

## Use it from a pinned commit

Run it with `uvx` from a full commit of this repository, the way the
[store-listing](../store-listing/README.md) tool is used:

```toml
# mise.toml
[vars]
release_preflight = "git+https://github.com/ProjectKokage/agent-workflow@<commit>#subdirectory=release-preflight"

[tasks."release:preflight"]
dir = "{{cwd}}"
run = """
#!/usr/bin/env bash
set -euo pipefail
exec uvx -q --from "{{vars.release_preflight}}" release-preflight \\
	--forbid-env APP_CLOUD_BASE_URL \\
	--forbid-path pubspec_overrides.yaml \\
	--require-real-sibling ../sibling-package
"""
```

`dir = "{{cwd}}"` keeps the caller's directory, so a run from a linked
worktree or a subdirectory is refused rather than moved to the project root.
When `uvx` cannot fetch the pinned commit, the task fails, so the release does
not start.

## Options

| Option | Effect |
|---|---|
| `--forbid-env VAR` | Fail when `VAR` is set, even to an empty value |
| `--forbid-path PATH` | Fail when `PATH` exists, including a dangling symlink |
| `--require-real-sibling DIR` | Require `DIR` to be a real, clean primary checkout of a separate repository |

`RELEASE_NO_FETCH=1` compares against the existing `refs/remotes/origin/main`
instead of fetching it first. The command prints `RELEASE_PREFLIGHT=PASS` and
exits 0 only when every check passes.

The mutation tests in [`tests/test-release-preflight.sh`](../tests/test-release-preflight.sh)
run the script directly and through this package's `release-preflight` command.
