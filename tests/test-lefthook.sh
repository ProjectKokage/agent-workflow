#!/usr/bin/env bash
# Automated tests verifying templates/lefthook.yml with real lefthook + git commits/pushes.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMPLATE="${REPO_DIR}/templates/lefthook.yml"

TMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/agent-workflow-lh-test.XXXXXX")"
trap 'rm -rf "$TMP_ROOT"' EXIT

export MISE_STATE_DIR="${TMP_ROOT}/mise-state"
export MISE_DATA_DIR="${TMP_ROOT}/mise-data"
export MISE_CONFIG_DIR="${TMP_ROOT}/mise-config"
export MISE_CACHE_DIR="${TMP_ROOT}/mise-cache"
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

ORIGIN="${TMP_ROOT}/origin.git"
FIXTURE="${TMP_ROOT}/repo"
git init --bare -q "$ORIGIN"
git init -q -b main "$FIXTURE"
git -C "$FIXTURE" config user.email "test@example.com"
git -C "$FIXTURE" config user.name "Test"
git -C "$FIXTURE" remote add origin "$ORIGIN"

mkdir -p "${FIXTURE}/migrations" "${FIXTURE}/src"
printf 'CREATE TABLE t1 (id int);\n' > "${FIXTURE}/migrations/0001_init.sql"
printf 'export const ok = 1;\n' > "${FIXTURE}/src/app.ts"
printf '# Fixture\n' > "${FIXTURE}/README.md"
cp "$TEMPLATE" "${FIXTURE}/lefthook.yml"
cat > "${FIXTURE}/mise.toml" <<'TOML'
[tasks."lint:file"]
run = '''
#!/usr/bin/env bash
for f in "$@"; do
  grep -q BAD_LINT "$f" && exit 1
done
exit 0
'''
TOML

export MISE_TRUSTED_CONFIG_PATHS="${FIXTURE}"
mise trust "${FIXTURE}/mise.toml" >/dev/null 2>&1 || true

git -C "$FIXTURE" add -A
git -C "$FIXTURE" commit -q -m "initial"
git -C "$FIXTURE" push -q -u origin main

(cd "$FIXTURE" && lefthook install >/dev/null)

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
assert_fail "commit-msg blocks Co-Authored-By Claude trailer" git -C "$FIXTURE" commit -m "feat: add clean" -m "Co-Authored-By: Claude <noreply@anthropic.com>"
assert_fail "commit-msg blocks Generated with Claude footer" git -C "$FIXTURE" commit -m "feat: add clean" -m "Generated with Claude Code"
assert_pass "commit-msg allows clean commit message" git -C "$FIXTURE" commit -m "feat: add clean"

git -C "$FIXTURE" checkout -q -b attr-bypass main
printf 'export const bypass = 5;\n' > "${FIXTURE}/src/app.ts"
git -C "$FIXTURE" add src/app.ts
git -C "$FIXTURE" commit -q --no-verify -m "feat: bypass hook" -m "Co-Authored-By: Claude <noreply@anthropic.com>"
assert_fail "pre-push blocks --no-verify AI attribution commit" git -C "$FIXTURE" push -u origin attr-bypass

git -C "$FIXTURE" checkout -q main
assert_fail "pre-push runs on zero-diff push from tracked main to codex/*" git -C "$FIXTURE" push origin HEAD:refs/heads/codex/sneaky

echo ""
echo "Results: ${PASSED} passed, ${FAILED} failed"
exit "$FAILED"
