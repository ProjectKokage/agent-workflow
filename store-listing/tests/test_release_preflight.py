"""Offline unit tests for store_listing.release_preflight."""

from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from store_listing.release_preflight import (
    PreflightError,
    check_release_checkout,
    main,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


class ReleasePreflightTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.bare = self.root / "origin.git"
        self.primary = self.root / "app"

        _git(self.root, "init", "--bare", "--initial-branch=main", str(self.bare))
        _git(self.root, "clone", str(self.bare), str(self.primary))
        _git(self.primary, "config", "user.name", "Test User")
        _git(self.primary, "config", "user.email", "test@example.com")
        _git(self.primary, "checkout", "-B", "main")
        (self.primary / "README.md").write_text("hello\n", encoding="utf-8")
        _git(self.primary, "add", "README.md")
        _git(self.primary, "commit", "-m", "Initial commit")
        _git(self.primary, "push", "-u", "origin", "main")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_clean_primary_main_passes_even_with_untracked_output(self) -> None:
        output_dir = self.primary / "output"
        output_dir.mkdir()
        (output_dir / "bundle.txt").write_text("artifact\n", encoding="utf-8")

        facts = check_release_checkout(self.primary, fetch=True, env={})
        self.assertEqual(facts.toplevel, self.primary)
        self.assertEqual(facts.branch, "main")
        self.assertEqual(facts.head_sha, _git(self.primary, "rev-parse", "HEAD"))

        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["--repo-dir", str(self.primary)])
        self.assertEqual(code, 0)
        self.assertIn("RELEASE_PREFLIGHT=PASS", stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")

    def test_linked_worktree_fails_and_names_primary_checkout(self) -> None:
        worktree = self.root / "app-worktrees" / "release-check"
        worktree.parent.mkdir(parents=True, exist_ok=True)
        _git(self.primary, "worktree", "add", "--detach", str(worktree), "origin/main")

        with self.assertRaises(PreflightError) as ctx:
            check_release_checkout(worktree, fetch=False, env={})
        self.assertIn("linked git worktree", str(ctx.exception))
        self.assertIn(str(self.primary), str(ctx.exception))

    def test_feature_branch_on_primary_checkout_fails(self) -> None:
        _git(self.primary, "checkout", "-b", "feature/align-store")

        with self.assertRaises(PreflightError) as ctx:
            check_release_checkout(self.primary, fetch=False, env={})
        self.assertIn("must run on branch 'main'", str(ctx.exception))
        self.assertIn("feature/align-store", str(ctx.exception))

    def test_dirty_tracked_file_fails(self) -> None:
        (self.primary / "README.md").write_text("modified\n", encoding="utf-8")

        with self.assertRaises(PreflightError) as ctx:
            check_release_checkout(self.primary, fetch=False, env={})
        self.assertIn("clean tracked working tree", str(ctx.exception))
        self.assertIn("README.md", str(ctx.exception))

    def test_head_ahead_or_behind_origin_main_fails(self) -> None:
        (self.primary / "README.md").write_text("local ahead\n", encoding="utf-8")
        _git(self.primary, "commit", "-am", "Unpushed local commit")

        with self.assertRaises(PreflightError) as ctx:
            check_release_checkout(self.primary, fetch=True, env={})
        self.assertIn("does not match origin/main", str(ctx.exception))

    def test_forbidden_env_var_fails(self) -> None:
        with self.assertRaises(PreflightError) as ctx:
            check_release_checkout(
                self.primary,
                fetch=False,
                forbid_env=("MINORI_APP_URL",),
                env={"MINORI_APP_URL": "http://localhost:4173"},
            )
        self.assertIn("MINORI_APP_URL", str(ctx.exception))

    def test_cli_returns_nonzero_on_failure(self) -> None:
        _git(self.primary, "checkout", "-b", "not-main")
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["--repo-dir", str(self.primary), "--no-fetch"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("RELEASE_PREFLIGHT=FAIL", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
