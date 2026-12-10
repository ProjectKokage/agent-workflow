#!/usr/bin/env bash
# Automated mutation tests for templates/release-preflight.sh against real git
# repositories, linked worktrees, branches, dirty trees, and sibling checkouts.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFLIGHT="${REPO_DIR}/templates/release-preflight.sh"

TMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/agent-workflow-preflight-test.XXXXXX")"
trap 'rm -rf "$TMP_ROOT"' EXIT

PASSED=0
FAILED=0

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

ORIGIN="${TMP_ROOT}/origin.git"
PRIMARY="${TMP_ROOT}/app"
WT_DIR="${TMP_ROOT}/app-worktrees/release-prep"
ADHOC_WT="${TMP_ROOT}/app-release-tmp"
SIBLING_REAL="${TMP_ROOT}/fonix"
SIBLING_LINK="${TMP_ROOT}/fonix-link"

git init --bare -q "$ORIGIN"
git init -q -b main "$PRIMARY"
git -C "$PRIMARY" config user.email "test@example.com"
git -C "$PRIMARY" config user.name "Test"
git -C "$PRIMARY" remote add origin "$ORIGIN"

printf 'version: 1.0.0+1\n' > "${PRIMARY}/pubspec.yaml"
git -C "$PRIMARY" add pubspec.yaml
git -C "$PRIMARY" commit -q -m "initial"
git -C "$PRIMARY" push -q -u origin main

git init -q -b main "$SIBLING_REAL"
git -C "$SIBLING_REAL" config user.email "test@example.com"
git -C "$SIBLING_REAL" config user.name "Test"
printf 'name: fonix\n' > "${SIBLING_REAL}/pubspec.yaml"
git -C "$SIBLING_REAL" add pubspec.yaml
git -C "$SIBLING_REAL" commit -q -m "initial sibling"
ln -s "$SIBLING_REAL" "$SIBLING_LINK"

echo "1. Primary checkout on clean main == origin/main"
assert_pass "passes on clean primary main" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT'"

printf 'LOCAL_ONLY=1\n' > "${PRIMARY}/.env.local"
assert_pass "allows untracked files in primary checkout" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT'"
rm -f "${PRIMARY}/.env.local"

echo "2. Blocks linked worktrees (standard and ad-hoc)"
git -C "$PRIMARY" worktree add -q -b release-prep "$WT_DIR" origin/main
assert_fail_contains "blocks standard linked worktree on task branch" \
	"never in a linked worktree" \
	bash -c "cd '$WT_DIR' && bash '$PREFLIGHT'"

git -C "$PRIMARY" worktree add -q --detach "$ADHOC_WT" origin/main
assert_fail_contains "blocks ad-hoc sibling linked worktree even at origin/main commit" \
	"never in a linked worktree" \
	bash -c "cd '$ADHOC_WT' && bash '$PREFLIGHT'"

echo "3. Blocks non-main branch and detached HEAD in primary checkout"
git -C "$PRIMARY" checkout -q -b task-branch
assert_fail_contains "blocks non-main branch in primary checkout" \
	"must run on branch 'main'" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT'"

git -C "$PRIMARY" checkout -q --detach origin/main
assert_fail_contains "blocks detached HEAD in primary checkout" \
	"detached HEAD" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT'"
git -C "$PRIMARY" checkout -q main

echo "4. Blocks dirty tracked files and unmerged/stale main"
printf 'version: 1.0.1+2\n' > "${PRIMARY}/pubspec.yaml"
assert_fail_contains "blocks modified tracked file in primary checkout" \
	"clean tracked working tree" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT'"
git -C "$PRIMARY" checkout -- pubspec.yaml

printf 'version: 1.0.1+2\n' > "${PRIMARY}/pubspec.yaml"
git -C "$PRIMARY" commit -q -am "local unpushed bump"
assert_fail_contains "blocks local main ahead of origin/main" \
	"does not match origin/main" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT'"
git -C "$PRIMARY" reset -q --hard origin/main

OTHER="${TMP_ROOT}/other"
git clone -q "$ORIGIN" "$OTHER"
git -C "$OTHER" config user.email "test@example.com"
git -C "$OTHER" config user.name "Test"
printf 'version: 1.0.2+3\n' > "${OTHER}/pubspec.yaml"
git -C "$OTHER" commit -q -am "merged upstream"
git -C "$OTHER" push -q origin main
assert_fail_contains "fetches origin/main and blocks stale local main" \
	"does not match origin/main" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT'"
git -C "$PRIMARY" pull -q --ff-only origin main
assert_pass "passes once primary main fast-forwards to origin/main" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT'"

echo "5. Enforces --forbid-env and --require-real-sibling"
assert_pass "passes when forbidden env is unset" \
	bash -c "cd '$PRIMARY' && unset KOKAGE_CLOUD_BASE_URL && bash '$PREFLIGHT' --forbid-env KOKAGE_CLOUD_BASE_URL"
assert_fail_contains "blocks non-empty forbidden env" \
	"KOKAGE_CLOUD_BASE_URL must be unset" \
	bash -c "cd '$PRIMARY' && KOKAGE_CLOUD_BASE_URL=https://staging.example bash '$PREFLIGHT' --forbid-env KOKAGE_CLOUD_BASE_URL"
assert_fail_contains "blocks empty-but-set forbidden env" \
	"KOKAGE_CLOUD_BASE_URL must be unset" \
	bash -c "cd '$PRIMARY' && KOKAGE_CLOUD_BASE_URL='' bash '$PREFLIGHT' --forbid-env KOKAGE_CLOUD_BASE_URL"

assert_pass "passes with clean real sibling checkout" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT' --require-real-sibling ../fonix"
assert_fail_contains "blocks symlinked sibling checkout" \
	"not a symlink" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT' --require-real-sibling ../fonix-link"
assert_fail_contains "blocks missing sibling checkout" \
	"does not exist" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT' --require-real-sibling ../missing-sibling"

printf 'dirty: true\n' >> "${SIBLING_REAL}/pubspec.yaml"
assert_fail_contains "blocks dirty tracked file in sibling checkout" \
	"uncommitted tracked changes" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT' --require-real-sibling ../fonix"
git -C "$SIBLING_REAL" checkout -- pubspec.yaml

assert_fail_contains "rejects unknown CLI flag" \
	"unknown argument" \
	bash -c "cd '$PRIMARY' && bash '$PREFLIGHT' --bogus"

echo ""
echo "Results: ${PASSED} passed, ${FAILED} failed"
exit "$FAILED"
