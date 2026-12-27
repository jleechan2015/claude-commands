#!/usr/bin/env python3
"""Offline unit tests for parse_worktrees.py."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "parse_worktrees.py"
SPEC = importlib.util.spec_from_file_location("parse_worktrees", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules["parse_worktrees"] = MODULE
SPEC.loader.exec_module(MODULE)

Worktree = MODULE.Worktree


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["git"], returncode=returncode, stdout=stdout, stderr=stderr)


class TestLoadOpenPrHeads(unittest.TestCase):
    def test_none_and_missing_path_return_empty_set(self) -> None:
        self.assertEqual(MODULE.load_open_pr_heads(None), set())
        self.assertEqual(MODULE.load_open_pr_heads(Path("/nonexistent/open_prs.txt")), set())

    def test_strips_whitespace_and_skips_comments_and_blanks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pr_file = Path(tmp) / "open_prs.txt"
            pr_file.write_text(
                "# header comment\n"
                "\n"
                "  feat/alpha  \n"
                "   # indented comment\n"
                "fix/beta\n"
                "feat/alpha\n",
                encoding="utf-8",
            )
            self.assertEqual(MODULE.load_open_pr_heads(pr_file), {"feat/alpha", "fix/beta"})


class TestParsePorcelain(unittest.TestCase):
    def test_parses_all_fields_and_ignores_prunable_substring_in_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            main_dir = os.path.realpath(tmp)
            porcelain = "\n".join([
                f"worktree {main_dir}",
                "HEAD 1111111",
                "branch refs/heads/main",
                "",
                "worktree /tmp/wt-branch-prunable",
                "HEAD 2222222",
                "branch refs/heads/pr-7980-prunable-foo",
                "",
                "worktree /tmp/wt-detached",
                "HEAD 3333333",
                "detached",
                "",
                "worktree /tmp/wt-locked",
                "HEAD 4444444",
                "branch refs/heads/fix/live-agent",
                "locked",
                "",
                "worktree /tmp/wt-prunable-bare",
                "HEAD 5555555",
                "branch refs/heads/old/bare",
                "prunable",
                "",
                "worktree /tmp/wt-prunable-reason",
                "HEAD 6666666",
                "branch refs/heads/old/gone",
                "prunable gitdir file points to non-existent location",
                "",
                "worktree /tmp/wt-trailing",
                "HEAD 7777777",
                "branch custom/ref",
            ])

            def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                if "worktree" in cmd:
                    return _completed(stdout=porcelain)
                return _completed(stdout=f"{main_dir}\n")

            with mock.patch.object(MODULE.subprocess, "run", side_effect=fake_run):
                entries = MODULE.parse_porcelain(Path(main_dir))

            self.assertEqual(len(entries), 7)
            self.assertTrue(entries[0].is_main)
            self.assertEqual(entries[0].branch, "main")

            self.assertFalse(entries[1].prunable)
            self.assertEqual(entries[1].branch, "pr-7980-prunable-foo")

            self.assertIsNone(entries[2].branch)
            self.assertFalse(entries[2].locked)

            self.assertTrue(entries[3].locked)
            self.assertEqual(entries[3].branch, "fix/live-agent")

            self.assertTrue(entries[4].prunable)
            self.assertIsNone(entries[4].prunable_reason)

            self.assertTrue(entries[5].prunable)
            self.assertEqual(entries[5].prunable_reason, "gitdir file points to non-existent location")

            self.assertEqual(entries[6].branch, "custom/ref")
            self.assertFalse(entries[6].is_main)

    def test_rev_parse_failure_leaves_is_main_false(self) -> None:
        porcelain = "worktree /tmp/wt-a\nHEAD 111\nbranch refs/heads/main\n"

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            if "worktree" in cmd:
                return _completed(stdout=porcelain)
            return _completed(returncode=128, stderr="fatal")

        with mock.patch.object(MODULE.subprocess, "run", side_effect=fake_run):
            entries = MODULE.parse_porcelain(Path("/tmp/wt-a"))

        self.assertEqual(len(entries), 1)
        self.assertFalse(entries[0].is_main)


class TestClassify(unittest.TestCase):
    def test_bucket_classification_and_precedence(self) -> None:
        entries = [
            Worktree("/repo", "main", locked=True, prunable=True, prunable_reason="x", is_main=True),
            Worktree("/wt-prunable", "feat/a", locked=True, prunable=True, prunable_reason="gone", is_main=False),
            Worktree("/wt-locked", "feat/b", locked=True, prunable=False, prunable_reason=None, is_main=False),
            Worktree("/wt-prot", "feat/open", locked=False, prunable=False, prunable_reason=None, is_main=False),
            Worktree("/wt-safe", "feat/closed", locked=False, prunable=False, prunable_reason=None, is_main=False),
        ]
        buckets = MODULE.classify(entries, {"feat/open", "feat/b"})
        self.assertEqual([e.path for e in buckets["main"]], ["/repo"])
        self.assertEqual([e.path for e in buckets["prunable_by_git"]], ["/wt-prunable"])
        self.assertEqual([e.path for e in buckets["locked"]], ["/wt-locked"])
        self.assertEqual([e.path for e in buckets["unlocked_protected"]], ["/wt-prot"])
        self.assertEqual([e.path for e in buckets["unlocked_safe"]], ["/wt-safe"])

    def test_detached_unlocked_worktree_refetches_symbolic_ref(self) -> None:
        entry = Worktree("/wt-detached", None, locked=False, prunable=False, prunable_reason=None, is_main=False)
        with mock.patch.object(MODULE.subprocess, "run", return_value=_completed(stdout="feat/active-pr\n")):
            buckets = MODULE.classify([entry], {"feat/active-pr"})
        self.assertEqual(entry.branch, "feat/active-pr")
        self.assertEqual(buckets["unlocked_protected"], [entry])

    def test_detached_symbolic_ref_timeout_falls_back_to_safe(self) -> None:
        entry = Worktree("/wt-timeout", None, locked=False, prunable=False, prunable_reason=None, is_main=False)
        with mock.patch.object(
            MODULE.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["git"], timeout=5),
        ):
            buckets = MODULE.classify([entry], {"feat/active-pr"})
        self.assertIsNone(entry.branch)
        self.assertEqual(buckets["unlocked_safe"], [entry])


class TestSizeAndReport(unittest.TestCase):
    def test_size_of_success_and_error(self) -> None:
        with mock.patch.object(MODULE.subprocess, "check_output", return_value="120M\t/tmp/wt\n"):
            self.assertEqual(MODULE.size_of("/tmp/wt"), "120M")
        with mock.patch.object(MODULE.subprocess, "check_output", side_effect=OSError("no du")):
            self.assertEqual(MODULE.size_of("/tmp/wt"), "?")

    def test_print_report_includes_sections_and_truncates_top(self) -> None:
        buckets = {
            "main": [Worktree("/repo", "main", False, False, None, True)],
            "prunable_by_git": [Worktree("/wt-p", "old/p", False, True, "missing", False)],
            "locked": [Worktree("/wt-l", None, True, False, None, False)],
            "unlocked_protected": [Worktree("/wt-pr", "feat/pr", False, False, None, False)],
            "unlocked_safe": [
                Worktree("/wt-1", "b1", False, False, None, False),
                Worktree("/wt-2", "b2", False, False, None, False),
            ],
        }
        buf = io.StringIO()
        with mock.patch.object(MODULE, "size_of", return_value="10M"), contextlib.redirect_stdout(buf):
            MODULE.print_report(Path("/repo"), buckets, show_top=1)
        out = buf.getvalue()
        self.assertIn("# Total in registry: 6", out)
        self.assertIn("## LOCKED", out)
        self.assertIn("(detached)", out)
        self.assertIn("## Unlocked + on open PR", out)
        self.assertIn("## Prunable by git", out)
        self.assertIn("(missing)", out)
        self.assertIn("... and 1 more", out)


class TestDeleteSafe(unittest.TestCase):
    def test_empty_candidates_prints_nothing_to_delete(self) -> None:
        buckets = {"main": [], "prunable_by_git": [], "locked": [], "unlocked_protected": [], "unlocked_safe": []}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            MODULE.delete_safe(Path("/repo"), buckets, dry_run=False)
        self.assertIn("Nothing to delete.", buf.getvalue())

    def test_dry_run_does_not_call_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            buckets = {
                "main": [],
                "prunable_by_git": [],
                "locked": [],
                "unlocked_protected": [],
                "unlocked_safe": [Worktree(tmp, "feat/old", False, False, None, False)],
            }
            buf = io.StringIO()
            with mock.patch.object(MODULE.subprocess, "run") as run_mock, contextlib.redirect_stdout(buf):
                MODULE.delete_safe(Path("/repo"), buckets, dry_run=True)
            run_mock.assert_not_called()
            self.assertIn("would remove:", buf.getvalue())

    def test_real_delete_uses_git_then_rm_fallback_and_tracks_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wt_git = Path(tmp) / "wt_git"
            wt_rm = Path(tmp) / "wt_rm"
            wt_fail = Path(tmp) / "wt_fail"
            wt_missing = Path(tmp) / "wt_missing"
            for d in (wt_git, wt_rm, wt_fail):
                d.mkdir()

            buckets = {
                "main": [],
                "prunable_by_git": [Worktree(str(wt_missing), "gone", False, True, "missing", False)],
                "locked": [],
                "unlocked_protected": [],
                "unlocked_safe": [
                    Worktree(str(wt_git), "b1", False, False, None, False),
                    Worktree(str(wt_rm), "b2", False, False, None, False),
                    Worktree(str(wt_fail), "b3", False, False, None, False),
                ],
            }

            def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                target = cmd[-1]
                if cmd[0] == "git" and target == str(wt_git):
                    return _completed(returncode=0)
                if cmd[0] == "git":
                    return _completed(returncode=1, stderr="locked mid-run")
                if cmd[0] == "rm" and target == str(wt_rm):
                    return _completed(returncode=0)
                raise OSError("permission denied")

            buf = io.StringIO()
            with mock.patch.object(MODULE.subprocess, "run", side_effect=fake_run), contextlib.redirect_stdout(buf):
                MODULE.delete_safe(Path("/repo"), buckets, dry_run=False)
            out = buf.getvalue()
            self.assertIn(f"removed: {wt_git}", out)
            self.assertIn(f"removed (rm -rf): {wt_rm}", out)
            self.assertIn(f"FAILED: {wt_fail}: permission denied", out)
            self.assertIn("# 1 failures:", out)


class TestMain(unittest.TestCase):
    def test_returns_2_when_parse_porcelain_fails(self) -> None:
        err = subprocess.CalledProcessError(128, ["git"], stderr="not a repo")
        stderr_buf = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["parse_worktrees.py", "/bad"]),
            mock.patch.object(MODULE, "parse_porcelain", side_effect=err),
            contextlib.redirect_stderr(stderr_buf),
        ):
            rc = MODULE.main()
        self.assertEqual(rc, 2)
        self.assertIn("git worktree list failed", stderr_buf.getvalue())

    def test_main_dry_run_and_delete_safe(self) -> None:
        wt_main = Worktree("/repo", "main", False, False, None, True)
        buf = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["parse_worktrees.py", "/repo"]),
            mock.patch.object(MODULE, "parse_porcelain", return_value=[wt_main]),
            mock.patch.object(MODULE, "delete_safe") as del_mock,
            contextlib.redirect_stdout(buf),
        ):
            rc = MODULE.main()
        self.assertEqual(rc, 0)
        del_mock.assert_not_called()

        buf2 = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["parse_worktrees.py", "/repo", "--delete-safe"]),
            mock.patch.object(MODULE, "parse_porcelain", return_value=[wt_main]),
            mock.patch.object(MODULE, "delete_safe") as del_mock,
            contextlib.redirect_stdout(buf2),
        ):
            rc2 = MODULE.main()
        self.assertEqual(rc2, 0)
        del_mock.assert_called_once()
        self.assertIn("## Post-cleanup re-triage", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
