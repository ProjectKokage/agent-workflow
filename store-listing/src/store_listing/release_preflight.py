"""Fail-closed git checkout preflight for store and production release builds.

Ensures store release binaries (.xcarchive, .ipa, .aab) and their symbolication
artifacts (dSYMs, R8 mapping.txt) are built only from the primary repository
checkout on clean ``main`` synced with ``origin/main`` — never from a disposable
linked git worktree, a feature branch, or a dirty working tree.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Sequence


class PreflightError(RuntimeError):
    """Raised when a checkout violates release-build safety preconditions."""


@dataclasses.dataclass(frozen=True)
class ReleaseCheckoutFacts:
    toplevel: Path
    branch: str
    head_sha: str
    remote_ref: str


def _run_git(repo_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise PreflightError(f"failed to run git: {exc}") from exc


def check_release_checkout(
    repo_dir: Path,
    *,
    expected_branch: str = "main",
    remote_ref: str = "origin/main",
    fetch: bool = True,
    forbid_env: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
) -> ReleaseCheckoutFacts:
    """Validate that ``repo_dir`` is a clean primary checkout on ``expected_branch``."""
    repo_dir = Path(repo_dir).resolve()
    env_map = os.environ if env is None else env

    rev = _run_git(
        repo_dir,
        "rev-parse",
        "--path-format=absolute",
        "--show-toplevel",
        "--git-dir",
        "--git-common-dir",
    )
    if rev.returncode != 0:
        detail = rev.stderr.strip() or rev.stdout.strip() or "not a git repository"
        raise PreflightError(f"{repo_dir}: {detail}")

    lines = [line.strip() for line in rev.stdout.splitlines() if line.strip()]
    if len(lines) != 3:
        raise PreflightError(f"unexpected git rev-parse output: {rev.stdout!r}")

    toplevel = Path(lines[0]).resolve()
    git_dir = Path(lines[1]).resolve()
    git_common_dir = Path(lines[2]).resolve()

    if git_dir != git_common_dir:
        primary_root = git_common_dir.parent
        raise PreflightError(
            f"store release builds must run in the primary checkout ({primary_root}), "
            f"never in a linked git worktree ({toplevel})"
        )

    sym = _run_git(toplevel, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = sym.stdout.strip() if sym.returncode == 0 else ""
    if branch != expected_branch:
        current = branch or "detached HEAD"
        raise PreflightError(
            f"store release builds must run on branch '{expected_branch}' "
            f"(current: {current})"
        )

    status = _run_git(toplevel, "status", "--porcelain", "--untracked-files=no")
    if status.returncode != 0:
        raise PreflightError(f"git status failed: {status.stderr.strip()}")
    dirty_lines = [line for line in status.stdout.splitlines() if line.strip()]
    if dirty_lines:
        preview = "; ".join(dirty_lines[:10])
        suffix = f" (+{len(dirty_lines) - 10} more)" if len(dirty_lines) > 10 else ""
        raise PreflightError(
            "store release builds require a clean tracked working tree "
            f"(dirty files: {preview}{suffix})"
        )

    if fetch:
        if "/" not in remote_ref:
            raise PreflightError(
                f"remote ref '{remote_ref}' must be formatted as '<remote>/<branch>'"
            )
        remote_name, remote_branch = remote_ref.split("/", 1)
        fetched = _run_git(toplevel, "fetch", "--quiet", remote_name, remote_branch)
        if fetched.returncode != 0:
            detail = fetched.stderr.strip() or fetched.stdout.strip() or "fetch failed"
            raise PreflightError(f"git fetch {remote_name} {remote_branch} failed: {detail}")

    head_proc = _run_git(toplevel, "rev-parse", "--verify", "HEAD^{commit}")
    if head_proc.returncode != 0:
        raise PreflightError(f"unable to resolve HEAD: {head_proc.stderr.strip()}")
    head_sha = head_proc.stdout.strip()

    remote_proc = _run_git(toplevel, "rev-parse", "--verify", f"{remote_ref}^{{commit}}")
    if remote_proc.returncode != 0:
        raise PreflightError(
            f"unable to resolve '{remote_ref}': {remote_proc.stderr.strip()}"
        )
    remote_sha = remote_proc.stdout.strip()

    if head_sha != remote_sha:
        raise PreflightError(
            f"HEAD ({head_sha[:7]}) does not match {remote_ref} ({remote_sha[:7]}); "
            f"merge and fast-forward '{expected_branch}' before building a release"
        )

    set_forbidden = [var for var in forbid_env if env_map.get(var)]
    if set_forbidden:
        joined = ", ".join(set_forbidden)
        raise PreflightError(
            f"forbidden development override environment variable(s) set: {joined}"
        )

    return ReleaseCheckoutFacts(
        toplevel=toplevel,
        branch=branch,
        head_sha=head_sha,
        remote_ref=remote_ref,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="store-release-preflight",
        description=(
            "Verify that a store release build runs in the primary repository checkout "
            "on clean main matching origin/main (never in a linked worktree)."
        ),
    )
    parser.add_argument(
        "--repo-dir",
        type=Path,
        default=Path.cwd(),
        help="Repository directory to validate (default: current working directory).",
    )
    parser.add_argument(
        "--branch",
        default="main",
        help="Required branch name (default: main).",
    )
    parser.add_argument(
        "--remote-ref",
        default="origin/main",
        help="Required remote tracking ref that HEAD must equal (default: origin/main).",
    )
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="Skip 'git fetch' before comparing HEAD to --remote-ref.",
    )
    parser.add_argument(
        "--forbid-env",
        action="append",
        default=[],
        metavar="VAR",
        help="Fail if environment variable VAR is set and non-empty (repeatable).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        facts = check_release_checkout(
            args.repo_dir,
            expected_branch=args.branch,
            remote_ref=args.remote_ref,
            fetch=not args.no_fetch,
            forbid_env=tuple(args.forbid_env),
        )
    except PreflightError as exc:
        print(f"RELEASE_PREFLIGHT=FAIL: {exc}", file=sys.stderr)
        return 1

    print(
        f"RELEASE_PREFLIGHT=PASS ({facts.toplevel} @ {facts.branch} {facts.head_sha[:7]})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
