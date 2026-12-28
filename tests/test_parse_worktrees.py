#!/usr/bin/env python3
"""Offline stdlib unit tests for parse_worktrees.py."""

from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parent.parent
    / "hermes"
    / "skills"
    / "devops"
    / "mac-disk-pressure-triage"
    / "scripts"
    / "parse_worktrees.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("parse_worktrees", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pw = _load_module()


class TestLoadOpenPrHeads(unittest.TestCase):
    def test_none_or_missing_returns_empty_set(self):
        self.assertEqual(pw.load_open_pr_heads(None), set())
        self.assertEqual(pw.load_open_pr_heads(Path("/nonexistent/open_prs.txt")), set())

    def test_parses_lines_ignoring_blanks_and_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "prs.txt"
            p.write_text("# header\n\n  feat/alpha  \n# ignored\nfix/beta\n   \n")
            self.assertEqual(pw.load_open_pr_heads(p), {"feat/alpha", "fix/beta"})


class TestParsePorcelain(unittest.TestCase):
    def _mock_porcelain_and_toplevel(self, porcelain_stdout: str, toplevel_stdout: str, toplevel_rc: int = 0):
        def fake_run(cmd, capture_output=False, text=False, check=False):
            if "worktree" in cmd and "list" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=porcelain_stdout, stderr="")
            if "rev-parse" in cmd:
                return subprocess.CompletedProcess(cmd, toplevel_rc, stdout=toplevel_stdout, stderr="")
            raise AssertionError(f"Unexpected command: {cmd}")

        return fake_run

    def test_parses_all_entry_types_and_ignores_prunable_in_branch_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            main_dir = os.path.realpath(tmp)
            porcelain = "\n".join([
                f"worktree {main_dir}",
                "HEAD 1111111",
                "branch refs/heads/main",
                "",
                "worktree /tmp/wt-branch-name-tricky",
                "HEAD 2222222",
                "branch refs/heads/fix/prunable-detection",
                "",
                "worktree /tmp/wt-locked",
                "HEAD 3333333",
                "branch refs/heads/feat/live",
                "locked held by agent",
                "",
                "worktree /tmp/wt-prunable",
                "HEAD 4444444",
                "branch refs/heads/old/gone",
                "prunable gitdir file points to non-existent location",
                "",
                "worktree /tmp/wt-prunable-bare",
                "HEAD 5555555",
                "detached",
                "prunable",
                "",
            ])
            fake_run = self._mock_porcelain_and_toplevel(porcelain, main_dir + "\n")
            with mock.patch.object(pw.subprocess, "run", side_effect=fake_run):
                entries = pw.parse_porcelain(Path(main_dir))

            self.assertEqual(len(entries), 5)

            e_main, e_tricky, e_locked, e_prun, e_prun_bare = entries
            self.assertTrue(e_main.is_main)
            self.assertEqual(e_main.branch, "main")

            self.assertFalse(e_tricky.is_main)
            self.assertFalse(e_tricky.prunable)
            self.assertEqual(e_tricky.branch, "fix/prunable-detection")

            self.assertTrue(e_locked.locked)
            self.assertEqual(e_locked.branch, "feat/live")

            self.assertTrue(e_prun.prunable)
            self.assertEqual(
                e_prun.prunable_reason,
                "gitdir file points to non-existent location",
            )

            self.assertTrue(e_prun_bare.prunable)
            self.assertIsNone(e_prun_bare.prunable_reason)
            self.assertIsNone(e_prun_bare.branch)

    def test_handles_non_refs_heads_branch_and_failed_toplevel(self):
        porcelain = "worktree /tmp/wt-custom\nHEAD abc\nbranch custom/ref\n"
        fake_run = self._mock_porcelain_and_toplevel(porcelain, "", toplevel_rc=1)
        with mock.patch.object(pw.subprocess, "run", side_effect=fake_run):
            entries = pw.parse_porcelain(Path("/tmp/repo"))
        self.assertEqual(len(entries), 1)
        self.assertFalse(entries[0].is_main)
        self.assertEqual(entries[0].branch, "custom/ref")

    def test_handles_empty_output(self):
        fake_run = self._mock_porcelain_and_toplevel("", "/tmp/repo\n")
        with mock.patch.object(pw.subprocess, "run", side_effect=fake_run):
            entries = pw.parse_porcelain(Path("/tmp/repo"))
        self.assertEqual(entries, [])


class TestClassify(unittest.TestCase):
    def test_buckets_and_precedence(self):
        entries = [
            pw.Worktree("/repo", "main", False, False, None, True),
            pw.Worktree("/wt/prun", "open-pr", True, True, "missing", False),
            pw.Worktree("/wt/lock", "open-pr", True, False, None, False),
            pw.Worktree("/wt/prot", "open-pr", False, False, None, False),
            pw.Worktree("/wt/safe", "merged", False, False, None, False),
        ]
        buckets = pw.classify(entries, {"open-pr"})
        self.assertEqual([e.path for e in buckets["main"]], ["/repo"])
        self.assertEqual([e.path for e in buckets["prunable_by_git"]], ["/wt/prun"])
        self.assertEqual([e.path for e in buckets["locked"]], ["/wt/lock"])
        self.assertEqual([e.path for e in buckets["unlocked_protected"]], ["/wt/prot"])
        self.assertEqual([e.path for e in buckets["unlocked_safe"]], ["/wt/safe"])

    def test_refetches_branch_via_symbolic_ref_when_detached(self):
        wt = pw.Worktree("/wt/detached", None, False, False, None, False)
        with mock.patch.object(
            pw.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, stdout="open-pr\n", stderr=""),
        ) as mock_run:
            buckets = pw.classify([wt], {"open-pr"})
        mock_run.assert_called_once()
        self.assertEqual(wt.branch, "open-pr")
        self.assertEqual(buckets["unlocked_protected"], [wt])

    def test_symbolic_ref_timeout_leaves_detached_as_safe(self):
        wt = pw.Worktree("/wt/detached", None, False, False, None, False)
        with mock.patch.object(
            pw.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd="git", timeout=5),
        ):
            buckets = pw.classify([wt], {"open-pr"})
        self.assertIsNone(wt.branch)
        self.assertEqual(buckets["unlocked_safe"], [wt])


class TestSizeOfAndPrintReport(unittest.TestCase):
    def test_size_of_success_and_error(self):
        with mock.patch.object(pw.subprocess, "check_output", return_value="12M\t/tmp/wt\n"):
            self.assertEqual(pw.size_of("/tmp/wt"), "12M")
        with mock.patch.object(pw.subprocess, "check_output", side_effect=OSError("no du")):
            self.assertEqual(pw.size_of("/tmp/wt"), "?")

    def test_print_report_includes_all_sections_and_truncates_top(self):
        buckets = {
            "main": [pw.Worktree("/repo", "main", False, False, None, True)],
            "prunable_by_git": [pw.Worktree("/wt/p", "old", False, True, "gone", False)],
            "locked": [pw.Worktree("/wt/l", "live", True, False, None, False)],
            "unlocked_protected": [pw.Worktree("/wt/pr", "feat", False, False, None, False)],
            "unlocked_safe": [
                pw.Worktree("/wt/s1", "a", False, False, None, False),
                pw.Worktree("/wt/s2", None, False, False, None, False),
            ],
        }
        buf = io.StringIO()
        with mock.patch.object(pw, "size_of", return_value="4K"), redirect_stdout(buf):
            pw.print_report(Path("/repo"), buckets, show_top=1)
        out = buf.getvalue()
        self.assertIn("# Total in registry: 6", out)
        self.assertIn("## LOCKED", out)
        self.assertIn("## Unlocked + on open PR", out)
        self.assertIn("## Prunable by git", out)
        self.assertIn("(gone)", out)
        self.assertIn("## Tier 1 candidates (top 1 by size)", out)
        self.assertIn("... and 1 more", out)


class TestDeleteSafe(unittest.TestCase):
    def test_empty_candidates_prints_nothing_to_delete(self):
        buckets = {"unlocked_safe": [], "prunable_by_git": []}
        buf = io.StringIO()
        with redirect_stdout(buf):
            pw.delete_safe(Path("/repo"), buckets, dry_run=True)
        self.assertIn("Nothing to delete", buf.getvalue())

    def test_dry_run_does_not_call_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            wt = pw.Worktree(tmp, "old", False, False, None, False)
            buf = io.StringIO()
            with mock.patch.object(pw.subprocess, "run") as mock_run, redirect_stdout(buf):
                pw.delete_safe(Path("/repo"), {"unlocked_safe": [wt], "prunable_by_git": []}, dry_run=True)
            mock_run.assert_not_called()
            self.assertIn("would remove:", buf.getvalue())

    def test_real_delete_git_success_fallback_and_failure(self):
        with tempfile.TemporaryDirectory() as d1, \
             tempfile.TemporaryDirectory() as d2, \
             tempfile.TemporaryDirectory() as d3:
            missing_dir = "/tmp/does_not_exist_wt_xyz"
            buckets = {
                "unlocked_safe": [
                    pw.Worktree(d1, "a", False, False, None, False),
                    pw.Worktree(d2, "b", False, False, None, False),
                    pw.Worktree(d3, "c", False, False, None, False),
                    pw.Worktree(missing_dir, "d", False, False, None, False),
                ],
                "prunable_by_git": [],
            }

            def fake_run(cmd, capture_output=False, text=False, check=False):
                if "worktree" in cmd and "remove" in cmd:
                    target = cmd[-1]
                    if target == d1:
                        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="refused")
                if cmd[0] == "rm":
                    if cmd[-1] == d2:
                        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                    raise RuntimeError("permission denied")
                raise AssertionError(f"Unexpected command: {cmd}")

            buf = io.StringIO()
            with mock.patch.object(pw.subprocess, "run", side_effect=fake_run), redirect_stdout(buf):
                pw.delete_safe(Path("/repo"), buckets, dry_run=False)
            out = buf.getvalue()
            self.assertIn(f"removed: {d1}", out)
            self.assertIn(f"removed (rm -rf): {d2}", out)
            self.assertIn(f"FAILED: {d3}: permission denied", out)
            self.assertIn("# 1 failures:", out)
            self.assertNotIn(missing_dir, out)


class TestMain(unittest.TestCase):
    def test_main_returns_2_when_git_fails(self):
        err = subprocess.CalledProcessError(128, "git", stderr="not a git repo")
        stderr_buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["parse_worktrees.py", "/bad"]), \
             mock.patch.object(pw, "parse_porcelain", side_effect=err), \
             redirect_stderr(stderr_buf):
            rc = pw.main()
        self.assertEqual(rc, 2)
        self.assertIn("not a git repo", stderr_buf.getvalue())

    def test_main_delete_safe_runs_retriage(self):
        entry = pw.Worktree("/repo", "main", False, False, None, True)
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["parse_worktrees.py", "/repo", "--delete-safe", "--top", "5"]), \
             mock.patch.object(pw, "parse_porcelain", return_value=[entry]) as mock_parse, \
             mock.patch.object(pw, "delete_safe") as mock_del, \
             redirect_stdout(buf):
            rc = pw.main()
        self.assertEqual(rc, 0)
        self.assertEqual(mock_parse.call_count, 2)
        mock_del.assert_called_once()
        self.assertIn("## Post-cleanup re-triage", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
