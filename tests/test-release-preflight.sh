#!/usr/bin/env bash
# Automated mutation tests for the release preflight against real git
# repositories, linked worktrees, symlinks, branches, dirty trees, and sibling
# checkouts. Every case runs twice: against release-preflight.sh directly, and
# through the `release-preflight` command of the installed package, which is
# how repositories run it from a pinned commit.

set -euo pipefail

unset RELEASE_NO_FETCH GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="${REPO_DIR}/release-preflight/src/release_preflight/release-preflight.sh"

if [[ -z "${PREFLIGHT_RUNNER:-}" ]]; then
	PKG_TMP="$(mktemp -d "${TMPDIR:-/tmp}/agent-workflow-preflight-pkg.XXXXXX")"
	trap 'rm -rf "$PKG_TMP"' EXIT
	uv venv -q "${PKG_TMP}/venv"
	uv pip install -q --python "${PKG_TMP}/venv/bin/python" "${REPO_DIR}/release-preflight"
	status=0
	echo "== release-preflight.sh run with bash"
	PREFLIGHT_RUNNER="bash '${SCRIPT}'" bash "${BASH_SOURCE[0]}" || status=1
	echo "== release-preflight command from the installed package"
	PREFLIGHT_RUNNER="'${PKG_TMP}/venv/bin/release-preflight'" bash "${BASH_SOURCE[0]}" || status=1
	exit "$status"
fi

TMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/agent-workflow-preflight-test.XXXXXX")"
trap 'rm -rf "$TMP_ROOT"' EXIT

PASSED=0
FAILED=0

assert_pass() {
	local label="$1"
	shift
	local out
	if out=$("$@" 2>&1); then
		if [[ "$out" == *"RELEASE_PREFLIGHT=PASS"* ]]; then
			printf '  [pass] %s\n' "$label"
			PASSED=$((PASSED + 1))
		else
			printf '  [FAIL] %s (exit 0, but missing RELEASE_PREFLIGHT=PASS)\n%s\n' "$label" "$out" >&2
			FAILED=$((FAILED + 1))
		fi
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
PRIMARY_LINK="${TMP_ROOT}/app-symlink"
WT_DIR="${TMP_ROOT}/app-worktrees/release-prep"
ADHOC_WT="${TMP_ROOT}/app-release-tmp"
SIBLING_REAL="${TMP_ROOT}/sibling-pkg"
SIBLING_LINK="${TMP_ROOT}/sibling-pkg-link"
SIBLING_WT="${TMP_ROOT}/sibling-pkg-wt"
NON_GIT_DIR="${TMP_ROOT}/plain-dir"

git init --bare -q -b main "$ORIGIN"
git init -q -b main "$PRIMARY"
git -C "$PRIMARY" config user.email "test@example.com"
git -C "$PRIMARY" config user.name "Test"
git -C "$PRIMARY" remote add origin "$ORIGIN"

mkdir -p "${PRIMARY}/subdir"
printf 'version: 1.0.0+1\n' > "${PRIMARY}/pubspec.yaml"
printf 'keep\n' > "${PRIMARY}/subdir/file.txt"
git -C "$PRIMARY" add pubspec.yaml subdir/file.txt
git -C "$PRIMARY" commit -q -m "initial"
git -C "$PRIMARY" push -q -u origin main
ln -s "$PRIMARY" "$PRIMARY_LINK"

git init -q -b main "$SIBLING_REAL"
git -C "$SIBLING_REAL" config user.email "test@example.com"
git -C "$SIBLING_REAL" config user.name "Test"
mkdir -p "${SIBLING_REAL}/dart"
printf 'name: sibling_pkg\n' > "${SIBLING_REAL}/dart/pubspec.yaml"
git -C "$SIBLING_REAL" add dart/pubspec.yaml
git -C "$SIBLING_REAL" commit -q -m "initial sibling"
ln -s "$SIBLING_REAL" "$SIBLING_LINK"
git -C "$SIBLING_REAL" worktree add -q -b sibling-task "$SIBLING_WT" HEAD
mkdir -p "$NON_GIT_DIR"

echo "1. Primary checkout root on clean main == origin/main"
assert_pass "passes on clean primary main" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER"

printf 'LOCAL_ONLY=1\n' > "${PRIMARY}/.env.local"
assert_pass "allows untracked files in primary checkout" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER"
rm -f "${PRIMARY}/.env.local"

echo "2. Blocks linked worktrees, symlinked primary checkout, and subdirectories"
git -C "$PRIMARY" worktree add -q -b release-prep "$WT_DIR" origin/main
assert_fail_contains "blocks standard linked worktree on task branch" \
	"never in a linked worktree" \
	bash -c "cd '$WT_DIR' && $PREFLIGHT_RUNNER"

assert_fail_contains "blocks GIT_DIR/GIT_WORK_TREE override inside linked worktree" \
	"GIT_DIR must be unset" \
	bash -c "cd '$WT_DIR' && GIT_DIR='${PRIMARY}/.git' GIT_WORK_TREE='$WT_DIR' $PREFLIGHT_RUNNER"

git -C "$PRIMARY" worktree add -q --detach "$ADHOC_WT" origin/main
assert_fail_contains "blocks ad-hoc sibling linked worktree even at origin/main commit" \
	"never in a linked worktree" \
	bash -c "cd '$ADHOC_WT' && $PREFLIGHT_RUNNER"

assert_fail_contains "blocks invoking via symlink to primary checkout" \
	"not via symlink" \
	bash -c "cd '$PRIMARY_LINK' && $PREFLIGHT_RUNNER"

assert_fail_contains "blocks invoking from subdirectory of primary checkout" \
	"primary checkout root" \
	bash -c "cd '${PRIMARY}/subdir' && $PREFLIGHT_RUNNER"

echo "3. Blocks non-main branch and detached HEAD in primary checkout"
git -C "$PRIMARY" checkout -q -b task-branch
assert_fail_contains "blocks non-main branch in primary checkout" \
	"must run on branch 'main'" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER"

git -C "$PRIMARY" checkout -q --detach origin/main
assert_fail_contains "blocks detached HEAD in primary checkout" \
	"detached HEAD" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER"
git -C "$PRIMARY" checkout -q main

echo "4. Blocks dirty tracked files, ambiguous tags, narrow fetch specs, and unmerged/stale main"
printf 'version: 1.0.1+2\n' > "${PRIMARY}/pubspec.yaml"
assert_fail_contains "blocks modified tracked file in primary checkout" \
	"clean tracked working tree" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER"
git -C "$PRIMARY" checkout -- pubspec.yaml

printf 'version: 1.0.1+2\n' > "${PRIMARY}/pubspec.yaml"
git -C "$PRIMARY" commit -q -am "local unpushed bump"
git -C "$PRIMARY" tag origin/main HEAD
assert_fail_contains "blocks local main ahead of origin/main even with ambiguous origin/main tag" \
	"does not match origin/main" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER"
git -C "$PRIMARY" tag -d origin/main >/dev/null
git -C "$PRIMARY" reset -q --hard refs/remotes/origin/main

OTHER="${TMP_ROOT}/other"
git clone -q -b main "$ORIGIN" "$OTHER"
git -C "$OTHER" config user.email "test@example.com"
git -C "$OTHER" config user.name "Test"
printf 'version: 1.0.2+3\n' > "${OTHER}/pubspec.yaml"
git -C "$OTHER" commit -q -am "merged upstream"
git -C "$OTHER" push -q origin main

assert_pass "RELEASE_NO_FETCH=1 compares against existing remote-tracking ref without fetching" \
	bash -c "cd '$PRIMARY' && RELEASE_NO_FETCH=1 $PREFLIGHT_RUNNER"

git -C "$PRIMARY" config remote.origin.fetch "+refs/heads/other:refs/remotes/origin/other"
assert_fail_contains "fetches refs/remotes/origin/main explicitly even with narrow remote.origin.fetch" \
	"does not match origin/main" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER"
git -C "$PRIMARY" config remote.origin.fetch "+refs/heads/*:refs/remotes/origin/*"
git -C "$PRIMARY" pull -q --ff-only origin main
assert_pass "passes once primary main fast-forwards to origin/main" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER"

echo "5. Enforces --forbid-env and --require-real-sibling"
assert_pass "passes when forbidden env is unset" \
	bash -c "cd '$PRIMARY' && unset APP_BASE_URL && $PREFLIGHT_RUNNER --forbid-env APP_BASE_URL"
assert_fail_contains "blocks non-empty forbidden env" \
	"APP_BASE_URL must be unset" \
	bash -c "cd '$PRIMARY' && APP_BASE_URL=https://staging.example $PREFLIGHT_RUNNER --forbid-env APP_BASE_URL"
assert_fail_contains "blocks empty-but-set forbidden env" \
	"APP_BASE_URL must be unset" \
	bash -c "cd '$PRIMARY' && APP_BASE_URL='' $PREFLIGHT_RUNNER --forbid-env APP_BASE_URL"

assert_pass "passes when forbidden path is absent" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --forbid-path pubspec_overrides.yaml"
printf 'dependency_overrides: {}\n' > "${PRIMARY}/pubspec_overrides.yaml"
assert_fail_contains "blocks when forbidden path exists" \
	"pubspec_overrides.yaml" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --forbid-path pubspec_overrides.yaml"
rm -f "${PRIMARY}/pubspec_overrides.yaml"

assert_pass "passes with clean real sibling checkout" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --require-real-sibling ../sibling-pkg"
assert_pass "passes with clean nested subdirectory inside real sibling checkout" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --require-real-sibling ../sibling-pkg/dart"
assert_fail_contains "blocks symlinked sibling checkout" \
	"not a symlink" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --require-real-sibling ../sibling-pkg-link"
assert_fail_contains "blocks symlinked sibling checkout with trailing slash" \
	"not a symlink" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --require-real-sibling ../sibling-pkg-link/"
assert_fail_contains "blocks nested package path inside symlinked sibling checkout" \
	"not a symlink" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --require-real-sibling ../sibling-pkg-link/dart"
assert_fail_contains "blocks linked git worktree sibling checkout" \
	"never a linked worktree" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --require-real-sibling ../sibling-pkg-wt"
assert_fail_contains "blocks plain non-git sibling directory" \
	"not a git working tree" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --require-real-sibling ../plain-dir"
assert_fail_contains "blocks bare git repository as sibling checkout" \
	"not a git working tree" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --require-real-sibling ../origin.git"
assert_fail_contains "blocks missing sibling checkout" \
	"does not exist" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --require-real-sibling ../missing-sibling"

printf 'dirty: true\n' >> "${SIBLING_REAL}/dart/pubspec.yaml"
assert_fail_contains "blocks dirty tracked file in sibling checkout" \
	"uncommitted tracked changes" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --require-real-sibling ../sibling-pkg/dart"
git -C "$SIBLING_REAL" checkout -- dart/pubspec.yaml

assert_fail_contains "rejects unknown CLI flag" \
	"unknown argument" \
	bash -c "cd '$PRIMARY' && $PREFLIGHT_RUNNER --bogus"

echo ""
echo "Results: ${PASSED} passed, ${FAILED} failed"
exit "$FAILED"
