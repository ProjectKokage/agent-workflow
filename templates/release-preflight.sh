#!/usr/bin/env bash
# Fail-closed check that store/production release builds run only in the primary
# checkout root on clean 'main' matching 'origin/main', never inside a linked git
# worktree, via a symlink, or on an unmerged branch.
#
# Usage:
#   release-preflight.sh [--forbid-env VAR]... [--forbid-path PATH]... [--require-real-sibling DIR]...
#
# Environment:
#   RELEASE_NO_FETCH=1  Skip 'git fetch origin' and compare against existing refs/remotes/origin/main.

set -euo pipefail

has_symlink_component() {
	local target="$1" phys_pwd="$2"
	while [[ "$target" == */ && "$target" != "/" ]]; do
		target="${target%/}"
	done
	[[ -L "$target" ]] && return 0

	local cur="" rest="$target" seg cur_phys
	if [[ "$rest" == /* ]]; then
		cur="/"
		rest="${rest#/}"
	fi
	while [[ -n "$rest" ]]; do
		if [[ "$rest" == */* ]]; then
			seg="${rest%%/*}"
			rest="${rest#*/}"
		else
			seg="$rest"
			rest=""
		fi
		[[ -z "$seg" || "$seg" == "." ]] && continue
		if [[ -z "$cur" ]]; then
			cur="$seg"
		elif [[ "$cur" == "/" ]]; then
			cur="/$seg"
		else
			cur="$cur/$seg"
		fi
		if [[ -L "$cur" ]]; then
			if [[ "$cur" == /* && "$(dirname "$cur")" == "/" ]]; then
				cur_phys="$(cd "$cur" 2>/dev/null && pwd -P || true)"
				if [[ -n "$cur_phys" && "${phys_pwd}/" == "${cur_phys}/"* ]]; then
					continue
				fi
			fi
			return 0
		fi
	done
	return 1
}

forbidden_envs=()
forbidden_paths=()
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
		--forbid-path)
			if [[ $# -lt 2 || -z "$2" ]]; then
				echo "error: --forbid-path requires a path" >&2
				exit 2
			fi
			forbidden_paths+=("$2")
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
			sed -n '2,10s/^# \{0,1\}//p' "$0"
			exit 0
			;;
		*)
			echo "error: unknown argument '$1'" >&2
			exit 2
			;;
	esac
done

for git_var in \
	GIT_DIR \
	GIT_WORK_TREE \
	GIT_INDEX_FILE \
	GIT_COMMON_DIR \
	GIT_OBJECT_DIRECTORY \
	GIT_ALTERNATE_OBJECT_DIRECTORIES \
	GIT_NAMESPACE; do
	if [[ -n "${!git_var+x}" ]]; then
		echo "error: ${git_var} must be unset for store release builds" >&2
		exit 1
	fi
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

toplevel="$(git rev-parse --path-format=absolute --show-toplevel)"
phys_pwd="$(pwd -P)"
if [[ "$phys_pwd" != "$toplevel" ]]; then
	echo "error: store release builds must run from the primary checkout root ($toplevel), not '$PWD'" >&2
	exit 1
fi
if has_symlink_component "$PWD" "$phys_pwd"; then
	echo "error: store release builds must run from the real primary checkout directory, not via symlink '$PWD'" >&2
	exit 1
fi

branch_ref="$(git symbolic-ref --quiet HEAD || true)"
if [[ "$branch_ref" != "refs/heads/main" ]]; then
	branch="${branch_ref#refs/heads/}"
	echo "error: store release builds must run on branch 'main' (current: ${branch:-detached HEAD})" >&2
	exit 1
fi

dirty="$(git status --porcelain --untracked-files=no)"
if [[ -n "$dirty" ]]; then
	echo "error: store release builds require a clean tracked working tree:" >&2
	printf '%s\n' "$dirty" >&2
	exit 1
fi

fetch_note=""
if [[ "${RELEASE_NO_FETCH:-0}" == "1" ]]; then
	fetch_note="; fetch=skipped"
else
	git fetch origin '+refs/heads/main:refs/remotes/origin/main' --quiet
fi

head_sha="$(git rev-parse --verify 'HEAD^{commit}')"
if ! origin_sha="$(git rev-parse --verify --quiet 'refs/remotes/origin/main^{commit}')"; then
	echo "error: refs/remotes/origin/main not found; fetch origin/main first" >&2
	exit 1
fi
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

for fpath in ${forbidden_paths[@]+"${forbidden_paths[@]}"}; do
	if [[ -e "$fpath" || -L "$fpath" ]]; then
		echo "error: forbidden file or override '$fpath' exists; remove it before building a release" >&2
		exit 1
	fi
done

for sib in ${real_siblings[@]+"${real_siblings[@]}"}; do
	if has_symlink_component "$sib" "$phys_pwd"; then
		echo "error: sibling checkout '$sib' must be a real directory, not a symlink" >&2
		exit 1
	fi
	if [[ ! -d "$sib" ]]; then
		echo "error: required sibling checkout '$sib' does not exist" >&2
		exit 1
	fi
	if [[ "$(git -C "$sib" rev-parse --is-inside-work-tree 2>/dev/null || true)" != "true" ]]; then
		echo "error: sibling checkout '$sib' is not a git working tree" >&2
		exit 1
	fi
	sib_toplevel="$(git -C "$sib" rev-parse --path-format=absolute --show-toplevel)"
	if [[ "$sib_toplevel" == "$toplevel" || "${toplevel}/" == "${sib_toplevel}/"* || "${sib_toplevel}/" == "${toplevel}/"* ]]; then
		echo "error: sibling checkout '$sib' resolves to '$sib_toplevel', not a separate sibling repository" >&2
		exit 1
	fi
	sib_git_dir="$(git -C "$sib" rev-parse --path-format=absolute --git-dir)"
	sib_common_dir="$(git -C "$sib" rev-parse --path-format=absolute --git-common-dir)"
	if [[ "$sib_git_dir" != "$sib_common_dir" ]]; then
		echo "error: sibling checkout '$sib' must be a primary checkout, never a linked worktree" >&2
		exit 1
	fi
	sib_dirty="$(git -C "$sib" status --porcelain --untracked-files=no)"
	if [[ -n "$sib_dirty" ]]; then
		echo "error: sibling checkout '$sib' has uncommitted tracked changes:" >&2
		printf '%s\n' "$sib_dirty" >&2
		exit 1
	fi
done

echo "RELEASE_PREFLIGHT=PASS ($PWD @ main ${head_sha:0:7}${fetch_note})"
