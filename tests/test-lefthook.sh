#!/usr/bin/env bash
# Automated tests for the shared lefthook parts in lefthook/ and the consumer
# template templates/lefthook.yml, with real lefthook, git commits and pushes.
# The shared parts are served from a local git repository at a tag, so every
# fixture loads them through lefthook `remotes` the way consuming repositories do.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMPLATE="${REPO_DIR}/templates/lefthook.yml"

TMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/agent-workflow-lh-test.XXXXXX")"
trap 'rm -rf "$TMP_ROOT"' EXIT

export MISE_STATE_DIR="${TMP_ROOT}/mise-state"
export MISE_DATA_DIR="${TMP_ROOT}/mise-data"
export MISE_CONFIG_DIR="${TMP_ROOT}/mise-config"
export MISE_CACHE_DIR="${TMP_ROOT}/mise-cache"
export MISE_TRUSTED_CONFIG_PATHS="${TMP_ROOT}"
mkdir -p "$MISE_STATE_DIR" "$MISE_DATA_DIR" "$MISE_CONFIG_DIR" "$MISE_CACHE_DIR"

PASSED=0
FAILED=0

assert_fail() {
  local label="$1"
  shift
  local out
  if out=$("$@" 2>&1); then
    printf '  [FAIL] %s (expected failure, got exit 0)\n%s\n' "$label" "$out" >&2
    FAILED=$((FAILED + 1))
  else
    printf '  [pass] %s\n' "$label"
    PASSED=$((PASSED + 1))
  fi
}

assert_fail_contains() {
  local label="$1"
  local needle="$2"
  shift 2
  local out
  if out=$("$@" 2>&1); then
    printf '  [FAIL] %s (expected failure containing %q, got exit 0)\n%s\n' "$label" "$needle" "$out" >&2
    FAILED=$((FAILED + 1))
  elif [[ "$out" != *"$needle"* ]]; then
    printf '  [FAIL] %s (failed, but output missing %q)\n%s\n' "$label" "$needle" "$out" >&2
    FAILED=$((FAILED + 1))
  else
    printf '  [pass] %s\n' "$label"
    PASSED=$((PASSED + 1))
  fi
}

assert_pass() {
  local label="$1"
  shift
  local out
  if out=$("$@" 2>&1); then
    printf '  [pass] %s\n' "$label"
    PASSED=$((PASSED + 1))
  else
    printf '  [FAIL] %s (expected exit 0, failed)\n%s\n' "$label" "$out" >&2
    FAILED=$((FAILED + 1))
  fi
}

echo "0a. Version of the shared parts"
APM_VERSION="$(sed -n 's/^version: //p' "${REPO_DIR}/apm.yml")"
PARTS_VERSION="$(sed -n 's/^  agent_workflow_version: //p' "${REPO_DIR}/lefthook/base.yml")"
PREFLIGHT_VERSION="$(sed -n 's/^version = "\(.*\)"$/\1/p' "${REPO_DIR}/release-preflight/pyproject.toml")"
if [ -n "$APM_VERSION" ] && [ "$PARTS_VERSION" = "v${APM_VERSION}" ] && [ "$PREFLIGHT_VERSION" = "$APM_VERSION" ]; then
  printf '  [pass] lefthook/base.yml and release-preflight declare the apm.yml version %s\n' "$APM_VERSION"
  PASSED=$((PASSED + 1))
else
  printf '  [FAIL] apm.yml %s, lefthook/base.yml %s, release-preflight %s\n' \
    "$APM_VERSION" "$PARTS_VERSION" "$PREFLIGHT_VERSION" >&2
  FAILED=$((FAILED + 1))
fi

# The shared parts, published at a tag in a local repository. Their declared
# version is set to the tag, as when a version is cut.
SHARED="${TMP_ROOT}/agent-workflow"
SHARED_URL="file://${SHARED}"
SHARED_TAG="v9.9.9"
git init -q -b main "$SHARED"
git -C "$SHARED" config user.email "test@example.com"
git -C "$SHARED" config user.name "Test"
cp -R "${REPO_DIR}/lefthook" "${SHARED}/lefthook"

# publish_shared TAG: commit the shared parts declaring TAG, and tag them.
publish_shared() {
  local tag="$1"
  sed -i.bak -e "s|^  agent_workflow_version: .*|  agent_workflow_version: ${tag}|" "${SHARED}/lefthook/base.yml"
  rm -f "${SHARED}/lefthook/base.yml.bak"
  grep -q "^  agent_workflow_version: ${tag}\$" "${SHARED}/lefthook/base.yml"
  git -C "$SHARED" add lefthook
  git -C "$SHARED" commit -q -m "shared parts ${tag}"
  git -C "$SHARED" tag "$tag"
}
publish_shared "$SHARED_TAG"

# consumer_config [GIT_URL] [TAG]: the consumer template, its remote pointed at the local tag.
consumer_config() {
  local git_url="${1:-$SHARED_URL}" tag="${2:-$SHARED_TAG}"
  sed -e "s|git_url: https://github.com/ProjectKokage/agent-workflow\$|git_url: ${git_url}|" \
    -e "s|^    ref: &agent_workflow_ref .*|    ref: \\&agent_workflow_ref ${tag}|" "$TEMPLATE"
}

if ! consumer_config | grep -q "git_url: ${SHARED_URL}\$" \
  || ! consumer_config | grep -q "ref: &agent_workflow_ref ${SHARED_TAG}\$"; then
  echo "error: could not point templates/lefthook.yml at the local shared repository" >&2
  exit 1
fi

# make_fixture DIR CONFIG_FILE: a repository with its own origin, using CONFIG_FILE as lefthook.yml.
make_fixture() {
  local dir="$1" config="$2"
  local origin="${dir}-origin.git"
  git init --bare -q -b main "$origin"
  git init -q -b main "$dir"
  git -C "$dir" config user.email "test@example.com"
  git -C "$dir" config user.name "Test"
  git -C "$dir" remote add origin "$origin"
  mkdir -p "${dir}/migrations" "${dir}/crates/infra/migrations" "${dir}/db migrations" "${dir}/src"
  printf 'CREATE TABLE t1 (id int);\n' > "${dir}/migrations/0001_init.sql"
  printf 'CREATE TABLE t1 (id int);\n' > "${dir}/crates/infra/migrations/0001_init.sql"
  printf 'CREATE TABLE t1 (id int);\n' > "${dir}/db migrations/0001_init.sql"
  printf 'export const ok = 1;\n' > "${dir}/src/app.ts"
  printf '# Fixture\n' > "${dir}/README.md"
  cp "$config" "${dir}/lefthook.yml"
  cat > "${dir}/mise.toml" <<'TOML'
[tasks."lint:file"]
run = '''
#!/usr/bin/env bash
for f in "$@"; do
  grep -q BAD_LINT "$f" && exit 1
done
exit 0
'''
TOML
  mise trust "${dir}/mise.toml" >/dev/null 2>&1 || true
  git -C "$dir" add -A
  git -C "$dir" commit -q -m "initial"
  git -C "$dir" push -q -u origin main
  (cd "$dir" && lefthook install >/dev/null 2>&1)
}

# stage_change_on_branch DIR BRANCH: stage a harmless change on a new task branch.
stage_change_on_branch() {
  local dir="$1" branch="$2"
  git -C "$dir" checkout -q -b "$branch" main
  printf 'export const changed = "%s";\n' "$branch" > "${dir}/src/app.ts"
  git -C "$dir" add src/app.ts
}

# The commit trailer every attribution case uses.
AI_TRAILER="Co-Authored-By: Claude <noreply@anthropic.com>"

FIXTURE="${TMP_ROOT}/repo"
consumer_config > "${TMP_ROOT}/full.yml"
make_fixture "$FIXTURE" "${TMP_ROOT}/full.yml"

echo "0b. The shared parts load from the pinned tag"
if [ -f "$(git -C "$FIXTURE" rev-parse --path-format=absolute --git-path info)/lefthook-remotes/agent-workflow-${SHARED_TAG}/lefthook/base.yml" ]; then
  printf '  [pass] lefthook install fetched the shared parts at the tag\n'
  PASSED=$((PASSED + 1))
else
  printf '  [FAIL] lefthook install did not fetch the shared parts at the tag\n' >&2
  FAILED=$((FAILED + 1))
fi

echo "1. Pre-commit: branch guard on main & codex*"
printf 'export const a = 2;\n' > "${FIXTURE}/src/app.ts"
git -C "$FIXTURE" add src/app.ts
assert_fail "blocks direct commit on main" git -C "$FIXTURE" commit -m "on main"
git -C "$FIXTURE" reset -q HEAD src/app.ts
git -C "$FIXTURE" checkout -- src/app.ts

git -C "$FIXTURE" checkout -q -b codex/bad-branch
printf 'export const a = 2;\n' > "${FIXTURE}/src/app.ts"
git -C "$FIXTURE" add src/app.ts
assert_fail "blocks commit on codex/ branch" git -C "$FIXTURE" commit -m "on codex"
git -C "$FIXTURE" reset -q HEAD src/app.ts
git -C "$FIXTURE" checkout -- src/app.ts

echo "2. Pre-commit: immutable migrations"
git -C "$FIXTURE" checkout -q -b feature-migration-check main
printf -- '-- edited\n' >> "${FIXTURE}/migrations/0001_init.sql"
git -C "$FIXTURE" add migrations/0001_init.sql
assert_fail "blocks editing committed migration" git -C "$FIXTURE" commit -m "edit old migration"
git -C "$FIXTURE" reset -q HEAD migrations/0001_init.sql
git -C "$FIXTURE" checkout -- migrations/0001_init.sql

git -C "$FIXTURE" rm -q migrations/0001_init.sql
assert_fail "blocks deleting committed migration" git -C "$FIXTURE" commit -m "delete old migration"
git -C "$FIXTURE" reset -q HEAD migrations/0001_init.sql
git -C "$FIXTURE" checkout -- migrations/0001_init.sql

git -C "$FIXTURE" mv migrations/0001_init.sql migrations/0099_renamed.sql
assert_fail "blocks renaming committed migration" git -C "$FIXTURE" commit -m "rename old migration"
git -C "$FIXTURE" reset -q HEAD migrations/0001_init.sql migrations/0099_renamed.sql
rm -f "${FIXTURE}/migrations/0099_renamed.sql"
git -C "$FIXTURE" checkout -- migrations/0001_init.sql

printf 'CREATE TABLE t2 (id int);\n' > "${FIXTURE}/migrations/0002_new.sql"
git -C "$FIXTURE" add migrations/0002_new.sql
assert_pass "allows adding new migration" git -C "$FIXTURE" commit -m "add new migration"

echo "3. Pre-commit: staged lint gate"
printf 'export const bad = "BAD_LINT";\n' > "${FIXTURE}/src/app.ts"
git -C "$FIXTURE" add src/app.ts
assert_fail "blocks commit failing lint:file" git -C "$FIXTURE" commit -m "bad lint"
printf 'export const good = 3;\n' > "${FIXTURE}/src/app.ts"
git -C "$FIXTURE" add src/app.ts
assert_pass "allows commit passing lint:file" git -C "$FIXTURE" commit -m "good lint"

echo "4. Pre-push: clean task branch & refspec guards"
assert_pass "allows pushing clean task branch" git -C "$FIXTURE" push -u origin feature-migration-check
assert_fail "blocks explicit push HEAD:main" git -C "$FIXTURE" push origin HEAD:main
assert_fail "blocks explicit push HEAD:codex1" git -C "$FIXTURE" push origin HEAD:codex1
assert_fail "blocks deleting remote main" git -C "$FIXTURE" push origin --delete main
assert_pass "allows deleting remote task branch" git -C "$FIXTURE" push origin --delete feature-migration-check

echo "5. Pre-push: local codex* branch to non-codex remote name"
git -C "$FIXTURE" checkout -q -b codex-tmp feature-migration-check
OUT="$(git -C "$FIXTURE" push origin codex-tmp:clean-target 2>&1 || true)"
if [[ "$OUT" == *"branch 'codex-tmp' must not start with 'codex'"* ]]; then
  printf '  [pass] reports offending local codex* branch name\n'
  PASSED=$((PASSED + 1))
else
  printf '  [FAIL] expected offending local branch name in error, got:\n%s\n' "$OUT" >&2
  FAILED=$((FAILED + 1))
fi

echo "6. Pre-push: catches whitespace & migration edits bypassed with --no-verify"
git -C "$FIXTURE" checkout -q -b bad-ws main
printf 'trailing space   \n' >> "${FIXTURE}/README.md"
git -C "$FIXTURE" add README.md
git -C "$FIXTURE" commit -q --no-verify -m "bypass whitespace"
assert_fail "pre-push blocks pushed commits with whitespace errors" git -C "$FIXTURE" push -u origin bad-ws

git -C "$FIXTURE" checkout -q -b bad-mig main
printf -- '-- edited\n' >> "${FIXTURE}/migrations/0001_init.sql"
git -C "$FIXTURE" add migrations/0001_init.sql
git -C "$FIXTURE" commit -q --no-verify -m "bypass migration"
assert_fail "pre-push blocks pushed commits modifying committed migration" git -C "$FIXTURE" push -u origin bad-mig

echo "7. Commit-msg & pre-push: AI attribution guard + zero-diff push guard"
git -C "$FIXTURE" checkout -q -b attr-check main
printf 'export const clean = 4;\n' > "${FIXTURE}/src/app.ts"
git -C "$FIXTURE" add src/app.ts
assert_fail "commit-msg blocks Co-Authored-By Claude trailer" git -C "$FIXTURE" commit -m "feat: add clean" -m "$AI_TRAILER"
assert_fail "commit-msg blocks Generated with Claude footer" git -C "$FIXTURE" commit -m "feat: add clean" -m "Generated with Claude Code"
assert_pass "commit-msg allows clean commit message" git -C "$FIXTURE" commit -m "feat: add clean"

git -C "$FIXTURE" checkout -q -b attr-bypass main
printf 'export const bypass = 5;\n' > "${FIXTURE}/src/app.ts"
git -C "$FIXTURE" add src/app.ts
git -C "$FIXTURE" commit -q --no-verify -m "feat: bypass hook" -m "$AI_TRAILER"
assert_fail "pre-push blocks --no-verify AI attribution commit" git -C "$FIXTURE" push -u origin attr-bypass

git -C "$FIXTURE" checkout -q main
assert_fail "pre-push runs on zero-diff push from tracked main to codex/*" git -C "$FIXTURE" push origin HEAD:refs/heads/codex/sneaky

echo "8. Fails closed when the shared parts cannot be fetched"
MISSING="${TMP_ROOT}/missing-remote"
consumer_config "file://${TMP_ROOT}/no-such-repository" > "${TMP_ROOT}/missing.yml"
make_fixture "$MISSING" "${TMP_ROOT}/missing.yml"
stage_change_on_branch "$MISSING" task-missing
assert_fail_contains "pre-commit fails when the remote did not load" "did not load" \
  git -C "$MISSING" commit -m "clean message"
printf 'clean message\n' > "${TMP_ROOT}/clean-msg.txt"
assert_fail_contains "commit-msg fails when the remote did not load" "did not load" \
  bash -c "cd '$MISSING' && lefthook run commit-msg '${TMP_ROOT}/clean-msg.txt'"
git -C "$MISSING" commit -q --no-verify -m "clean message"
assert_fail_contains "pre-push fails when the remote did not load" "did not load" \
  git -C "$MISSING" push -u origin task-missing
assert_fail_contains "zero-diff pre-push fails when the remote did not load" "did not load" \
  git -C "$MISSING" push origin main:refs/heads/task-zero-diff
git -C "$MISSING" checkout -q main
if [ "$(git -C "$MISSING" rev-parse HEAD)" != "$(git -C "$MISSING" rev-parse '@{push}')" ]; then
  echo "error: expected HEAD to match its upstream for the next cases" >&2
  exit 1
fi
assert_fail_contains "pre-push of another ref to main fails when the remote did not load and HEAD is up to date" \
  "did not load" git -C "$MISSING" push origin task-missing:refs/heads/main
assert_fail_contains "pre-push of another ref to codex/* fails when the remote did not load and HEAD is up to date" \
  "did not load" git -C "$MISSING" push origin task-missing:refs/heads/codex/sneaky

echo "9. Base only: optional parts stay off"
BASE_ONLY="${TMP_ROOT}/base-only"
cat > "${TMP_ROOT}/base-only.yml" <<YAML
remotes:
  - git_url: ${SHARED_URL}
    ref: ${SHARED_TAG}
    configs:
      - lefthook/base.yml

templates:
  agent_workflow_ref: ${SHARED_TAG}

pre-commit:
  commands:
    agent-workflow-base:
      run: |
        echo "error: the shared lefthook guards did not load." >&2
        exit 1

commit-msg:
  commands:
    agent-workflow-base:
      run: |
        echo "error: the shared lefthook guards did not load." >&2
        exit 1

pre-push:
  files: git ls-files lefthook.yml
  commands:
    agent-workflow-base:
      run: |
        # {files}
        echo "error: the shared lefthook guards did not load." >&2
        exit 1
YAML
make_fixture "$BASE_ONLY" "${TMP_ROOT}/base-only.yml"
git -C "$BASE_ONLY" checkout -q -b task-base main
printf 'export const bad = "BAD_LINT";\n' > "${BASE_ONLY}/src/app.ts"
git -C "$BASE_ONLY" add src/app.ts
assert_fail_contains "base-only consumer still blocks AI attribution" "AI attribution" \
  git -C "$BASE_ONLY" commit -m "feat: x" -m "$AI_TRAILER"
assert_pass "base-only consumer runs no lint-staged part" \
  git -C "$BASE_ONLY" commit -m "feat: lint part is off"
printf -- '-- edited\n' >> "${BASE_ONLY}/migrations/0001_init.sql"
git -C "$BASE_ONLY" add migrations/0001_init.sql
assert_pass "base-only consumer runs no migrations part" \
  git -C "$BASE_ONLY" commit -m "edit migration without the migrations part"
assert_fail "base-only consumer still blocks direct push to main" \
  git -C "$BASE_ONLY" push origin HEAD:main

echo "10. Migrations part: fails closed without migrations_dir, follows a custom folder"
NO_DIR="${TMP_ROOT}/no-migrations-dir"
consumer_config | sed -e '/^templates:/,/^$/d' > "${TMP_ROOT}/no-dir.yml"
if grep -q 'migrations_dir:' "${TMP_ROOT}/no-dir.yml"; then
  echo "error: could not drop templates.migrations_dir from the template" >&2
  exit 1
fi
make_fixture "$NO_DIR" "${TMP_ROOT}/no-dir.yml"
stage_change_on_branch "$NO_DIR" task-no-dir
assert_fail_contains "pre-commit fails when migrations_dir is not set" "set templates.migrations_dir" \
  git -C "$NO_DIR" commit -m "clean message"
git -C "$NO_DIR" commit -q --no-verify -m "clean message"
assert_fail_contains "pre-push fails when migrations_dir is not set" "set templates.migrations_dir" \
  git -C "$NO_DIR" push -u origin task-no-dir

CUSTOM="${TMP_ROOT}/custom-migrations-dir"
consumer_config | sed -e 's|^  migrations_dir: migrations$|  migrations_dir: crates/infra/migrations|' > "${TMP_ROOT}/custom.yml"
if ! grep -q '^  migrations_dir: crates/infra/migrations$' "${TMP_ROOT}/custom.yml"; then
  echo "error: could not set a custom migrations_dir in the template" >&2
  exit 1
fi
make_fixture "$CUSTOM" "${TMP_ROOT}/custom.yml"
git -C "$CUSTOM" checkout -q -b task-custom main
printf -- '-- edited\n' >> "${CUSTOM}/crates/infra/migrations/0001_init.sql"
git -C "$CUSTOM" add crates/infra/migrations/0001_init.sql
assert_fail_contains "pre-commit guards migrations in the custom folder" "is immutable" \
  git -C "$CUSTOM" commit -m "edit custom migration"
git -C "$CUSTOM" commit -q --no-verify -m "edit custom migration"
assert_fail_contains "pre-push guards migrations in the custom folder" "add a new migration instead" \
  git -C "$CUSTOM" push -u origin task-custom
git -C "$CUSTOM" checkout -q -b task-custom-other main
printf -- '-- edited\n' >> "${CUSTOM}/migrations/0001_init.sql"
git -C "$CUSTOM" add migrations/0001_init.sql
assert_pass "custom folder leaves other .sql files alone" \
  git -C "$CUSTOM" commit -m "edit a file outside the migrations folder"

echo "11. A folder name with a space"
SPACED="${TMP_ROOT}/spaced-migrations-dir"
consumer_config | sed -e 's|^  migrations_dir: migrations$|  migrations_dir: db migrations|' > "${TMP_ROOT}/spaced.yml"
if ! grep -q '^  migrations_dir: db migrations$' "${TMP_ROOT}/spaced.yml"; then
  echo "error: could not set a spaced migrations_dir in the template" >&2
  exit 1
fi
make_fixture "$SPACED" "${TMP_ROOT}/spaced.yml"
git -C "$SPACED" checkout -q -b task-spaced main
printf -- '-- edited\n' >> "${SPACED}/db migrations/0001_init.sql"
git -C "$SPACED" add "db migrations/0001_init.sql"
assert_fail_contains "pre-commit guards migrations in a folder with a space" "is immutable" \
  git -C "$SPACED" commit -m "edit spaced migration"
git -C "$SPACED" commit -q --no-verify -m "edit spaced migration"
assert_fail_contains "pre-push guards migrations in a folder with a space" "add a new migration instead" \
  git -C "$SPACED" push -u origin task-spaced

echo "12. Linked worktrees use the shared parts"
LINKED="${TMP_ROOT}/repo-linked"
git -C "$FIXTURE" worktree add -q -b task-linked "$LINKED" main
printf 'export const linked = 1;\n' > "${LINKED}/src/app.ts"
git -C "$LINKED" add src/app.ts
assert_fail_contains "linked worktree commit-msg blocks AI attribution" "AI attribution" \
  git -C "$LINKED" commit -m "feat: linked" -m "$AI_TRAILER"
assert_pass "linked worktree allows a clean commit" git -C "$LINKED" commit -m "feat: linked"
assert_fail "linked worktree blocks direct push to main" git -C "$LINKED" push origin HEAD:main

echo "13. A newly pinned tag that cannot be fetched fails instead of using an older one"
STALE="${TMP_ROOT}/stale-pin"
make_fixture "$STALE" "${TMP_ROOT}/full.yml"
NEXT_TAG="v9.9.10"
publish_shared "$NEXT_TAG"
mv "$SHARED" "${SHARED}.offline"
consumer_config "$SHARED_URL" "$NEXT_TAG" > "${STALE}/lefthook.yml"
stage_change_on_branch "$STALE" task-stale
assert_fail_contains "pre-commit fails when lefthook falls back to an older tag" \
  "pins agent-workflow ${NEXT_TAG}, but lefthook loaded the shared parts from ${SHARED_TAG}" \
  git -C "$STALE" commit -m "clean message"
git -C "$STALE" commit -q --no-verify -m "clean message"
assert_fail_contains "pre-push fails when lefthook falls back to an older tag" \
  "pins agent-workflow ${NEXT_TAG}" git -C "$STALE" push -u origin task-stale
mv "${SHARED}.offline" "$SHARED"
(cd "$STALE" && lefthook install >/dev/null 2>&1)
assert_pass "the same push passes once the new tag is fetched" git -C "$STALE" push -u origin task-stale

echo ""
echo "Results: ${PASSED} passed, ${FAILED} failed"
exit "$FAILED"
