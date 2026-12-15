# agent-workflow

Shared APM skill package, Git guardrail templates, pre-handoff Output Gate, and mutation tests for tool-agnostic AI coding workflows (used with **Claude Code** and **Antigravity** across the Kokage and Minori repositories).

## Architecture (zero custom agent adapters)

- **Shared skills (`skills/`)**: distributed natively to `.agents/skills/` (Antigravity)
  and `.claude/skills/` (Claude Code) via `apm`.
- **Git safety & verification hooks (`lefthook/`)**: shared `lefthook` parts each
  repository loads from a pinned tag through lefthook `remotes`: a base every repository
  uses (two-stage branch protection, whitespace checks, AI-attribution guards on
  `commit-msg` plus `--no-verify` / zero-diff `pre-push` guards) and optional parts for
  immutable migrations and staged web linting. A part that does not load, or that loads
  from a tag other than the pinned one, fails every hook instead of being skipped.
  Verified by 46 mutation tests in `tests/test-lefthook.sh`.
- **Tool pinning & unified tasks (`mise.toml`)**: identical locally and in CI.
- **Declarative guardrails (`templates/claude-settings.json`)**: native
  `permissions.allow` / `permissions.deny` baseline with zero custom hook scripts.
- **Optional host-level Output Gate (`templates/output-gate-stop.py`)**: opt-in
  pre-handoff checker for `Stop` hooks or CLI that inspects runnable Markdown command
  fences before handing destructive commands (`pkill -f` flag order, unfiltered `lsof`,
  `git --no-verify` / `--force`) or unconfigured `gcloud` snippets to humans, verified
  by 11 unit tests in `tests/test_output_gate.py`.
- **Fail-closed release preflight (`release-preflight/`)**: a package each repository runs
  with `uvx` from a pinned commit. It blocks store and production release builds from
  running in a linked git worktree, via a symlink or subdirectory, on a non-`main` or
  unmerged branch, with dirty tracked files, with dev/staging override environment
  variables set, or against symlinked/non-primary/dirty sibling checkouts, verified by 30
  mutation tests in `tests/test-release-preflight.sh`, each run against the script and
  through the packaged command.

## Setup

```sh
git clone https://github.com/ProjectKokage/agent-workflow.git
cd agent-workflow
mise trust && mise install
mise run test

# Or run the test suites directly:
bash tests/test-lefthook.sh
bash tests/test-release-preflight.sh
python3 -B -m unittest discover -s tests -p 'test_*.py' -v

# Install skills globally for Claude Code + Antigravity CLI:
apm install --global ./ -t antigravity,claude
```

## Use the shared parts from a pinned version

Repositories use these parts from a pinned version of this repository, never from
copies. To move a repository to a newer version, change its pins together and run its
checks.

| Part | How a repository pins it |
|---|---|
| Skills (`skills/`) | `ProjectKokage/agent-workflow#<commit>` under `dependencies.apm` in `apm.yml`, then `apm install` |
| Git hooks (`lefthook/`) | A `remotes` entry at `ref: <tag>` in the repository's `lefthook.yml`; start from [`templates/lefthook.yml`](templates/lefthook.yml) |
| Release preflight ([`release-preflight/`](release-preflight/README.md)) | `uvx --from "git+https://github.com/ProjectKokage/agent-workflow@<commit>#subdirectory=release-preflight" release-preflight ...` |
| Store listings ([`store-listing/`](store-listing/README.md)) | `uvx --from "git+https://github.com/ProjectKokage/agent-workflow@<commit>#subdirectory=store-listing" ...` |

`apm` and `uvx` take a full commit. lefthook's `ref` takes only a tag or branch, because
lefthook clones it with `git clone --branch`, so the hooks pin the tag on that commit.

### Git hooks

[`templates/lefthook.yml`](templates/lefthook.yml) is a repository's own `lefthook.yml`.
It loads [`lefthook/base.yml`](lefthook/base.yml) and the optional parts that apply:

| Part | Adds | Needs |
|---|---|---|
| `lefthook/base.yml` | `branch-guard`, `diff-check`, `no-ai-attribution`, `push-guard` | Every repository |
| `lefthook/migrations.yml` | `immutable-migrations`, `immutable-migrations-push` | `templates.migrations_dir` naming the SQL migrations folder |
| `lefthook/lint-staged.yml` | `lint-staged` on staged web files | A `mise run lint:file -- <files>` task |

lefthook merges the remote parts over the repository's `lefthook.yml`, so:

- Keep repository-specific guards under names the shared parts do not use; a shared
  command with the same name replaces a local one.
- Keep the `agent-workflow-*` commands, the `agent_workflow_ref` template and the
  `pre-push` file set from the template. Each marker fails until its part has loaded and
  replaced it, because lefthook skips a remote it cannot fetch with only a warning. The
  shared markers then compare the version the parts declare with `agent_workflow_ref`,
  because when lefthook cannot fetch a newly pinned tag it falls back to an older
  checkout of this repository.
- `templates.migrations_dir` may contain spaces; lefthook inserts it as written.

`lefthook install` fetches the parts into `.git/info/lefthook-remotes/`, shared by the
checkout's linked worktrees; a hook run fetches them when they are missing. A fresh clone
therefore needs network access before its first commit or push.

### Cut a version

1. In one PR, set `version` in `apm.yml` and `release-preflight/pyproject.toml`, and
   `agent_workflow_version` in `lefthook/base.yml`, to the new version (`0.3.0` and
   `v0.3.0`); `mise run test` checks that they match.
2. Push the tag (`v0.3.0`) on that PR's final commit. PRs here merge with a merge commit,
   so that commit reaches `main` as it is. Do not move a tag once a repository pins it.
3. In each repository, pin the commit in `mise.toml` and `apm.yml` and the tag in
   `lefthook.yml` together.

### Other templates

| File | Purpose |
|---|---|
| `templates/output-gate-stop.py` | Optional `Stop`-hook / CLI checker for runnable Markdown command fences |
| `templates/claude-settings.json` | Reference declarative `permissions.allow` / `permissions.deny` ruleset |

## Included skills

| Skill | Purpose |
|---|---|
| `pr-review-contract` | Fresh-context contract-gated audit of invariants, docs sync, learner/website copy rules, and cross-repo agreements |
| `pr-review-adversarial` | Fresh-context proof-gated audit that proves runtime breakage, concurrency/idempotency bugs, and silent test skips while dropping unproven speculation |
| `worktree-flow` | Fresh `origin/main` worktree creation under `../<repo>-worktrees/`, non-`codex*` branch naming, primary-`main`-only release build rule, and safe pruning |
| `cross-repo-impact` | Cross-repo dependency matrix across `kokage`, `kokage-cloud`, `kokage.cloud`, `kokage_website`, and `minori` |
| `store-listing-writing` | Tone, store scope, privacy claims, the `listing_copy.md` format and the offline check for App Store and Google Play listings |

## Packages

| Package | Purpose |
|---|---|
| [`release-preflight`](release-preflight/README.md) | Fail-closed check that store and production release builds run in the primary checkout on clean `main` matching `origin/main` |
| [`store-listing`](store-listing/README.md) | Compose store screenshots and check, stage or verify listings through the App Store Connect and Google Play APIs; each app keeps its own rules in `store/listing_rules.json` |

## License

Apache License 2.0. See [LICENSE](LICENSE).
