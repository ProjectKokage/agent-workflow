#!/usr/bin/env bash
# Fail-closed check that store/production release builds run only in the primary
# checkout on clean 'main' matching 'origin/main', never inside a linked git
# worktree or on an unmerged branch.
#
# Usage:
#   release-preflight.sh [--forbid-env VAR]... [--require-real-sibling DIR]...

set -euo pipefail

forbidden_envs=()
real_siblings=()

while [[ $# -gt 0 ]]; do
	case "$1" in
		--forbid-env)
			if [[ $# -lt 2 || ! "$2" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
				echo "error: --forbid-env requires a valid environment variable name" >&2
				exit 2
			fi
			forbidden_envs+=("$2")
			shift 2
			;;
		--require-real-sibling)
			if [[ $# -lt 2 || -z "$2" ]]; then
				echo "error: --require-real-sibling requires a directory path" >&2
				exit 2
			fi
			real_siblings+=("$2")
			shift 2
			;;
		-h|--help)
			sed -n '2,8s/^# \{0,1\}//p' "$0"
			exit 0
			;;
		*)
			echo "error: unknown argument '$1'" >&2
			exit 2
			;;
	esac
done

if [[ "$(git rev-parse --is-inside-work-tree 2>/dev/null || true)" != "true" ]]; then
	echo "error: store release builds must run inside the primary git working tree" >&2
	exit 1
fi

git_dir="$(git rev-parse --path-format=absolute --git-dir)"
common_dir="$(git rev-parse --path-format=absolute --git-common-dir)"
if [[ "$git_dir" != "$common_dir" ]]; then
	echo "error: store release builds must run in the primary checkout ($(dirname "$common_dir")), never in a linked worktree ($PWD)" >&2
	exit 1
fi

branch="$(git symbolic-ref --quiet --short HEAD || true)"
if [[ "$branch" != "main" ]]; then
	echo "error: store release builds must run on branch 'main' (current: ${branch:-detached HEAD})" >&2
	exit 1
fi

dirty="$(git status --porcelain --untracked-files=no)"
if [[ -n "$dirty" ]]; then
	echo "error: store release builds require a clean tracked working tree:" >&2
	printf '%s\n' "$dirty" >&2
	exit 1
fi

if [[ "${RELEASE_NO_FETCH:-0}" != "1" ]]; then
	git fetch origin main --quiet
fi

head_sha="$(git rev-parse --verify 'HEAD^{commit}')"
origin_sha="$(git rev-parse --verify 'origin/main^{commit}')"
if [[ "$head_sha" != "$origin_sha" ]]; then
	echo "error: HEAD (${head_sha:0:7}) does not match origin/main (${origin_sha:0:7}); merge and fast-forward 'main' first" >&2
	exit 1
fi

for var in ${forbidden_envs[@]+"${forbidden_envs[@]}"}; do
	if [[ -n "${!var+x}" ]]; then
		echo "error: ${var} must be unset for store release builds" >&2
		exit 1
	fi
done

for sib in ${real_siblings[@]+"${real_siblings[@]}"}; do
	if [[ -L "$sib" ]]; then
		echo "error: sibling checkout '$sib' must be a real directory, not a symlink" >&2
		exit 1
	fi
	if [[ ! -d "$sib" ]]; then
		echo "error: required sibling checkout '$sib' does not exist" >&2
		exit 1
	fi
	if git -C "$sib" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
		sib_dirty="$(git -C "$sib" status --porcelain --untracked-files=no)"
		if [[ -n "$sib_dirty" ]]; then
			echo "error: sibling checkout '$sib' has uncommitted tracked changes:" >&2
			printf '%s\n' "$sib_dirty" >&2
			exit 1
		fi
	fi
done

echo "RELEASE_PREFLIGHT=PASS ($PWD @ main ${head_sha:0:7})"
