#!/usr/bin/env python3
"""Offline unit tests for .claude/commands/handoff.py."""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

MODULE_PATH = Path(__file__).resolve().parent.parent / "handoff.py"
SPEC = importlib.util.spec_from_file_location("handoff_cmd", MODULE_PATH)
handoff = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(handoff)


class TestGetCurrentBranch(unittest.TestCase):
    def test_returns_stripped_branch_name(self):
        mock_res = MagicMock(stdout="feature/test-branch\n")
        with patch.object(handoff.subprocess, "run", return_value=mock_res) as mock_run:
            self.assertEqual(handoff.get_current_branch(), "feature/test-branch")
            mock_run.assert_called_once_with(
                ["git", "branch", "--show-current"],
                capture_output=True,
                text=True,
                check=True,
            )

    def test_returns_unknown_on_subprocess_error(self):
        with patch.object(
            handoff.subprocess,
            "run",
            side_effect=subprocess.CalledProcessError(1, "git"),
        ):
            self.assertEqual(handoff.get_current_branch(), "unknown")

    def test_returns_unknown_on_missing_git(self):
        with patch.object(handoff.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(handoff.get_current_branch(), "unknown")


class TestGetGitStatus(unittest.TestCase):
    def test_returns_stripped_porcelain_output(self):
        mock_res = MagicMock(stdout=" M foo.py\n?? bar.py\n")
        with patch.object(handoff.subprocess, "run", return_value=mock_res):
            self.assertEqual(handoff.get_git_status(), "M foo.py\n?? bar.py")

    def test_returns_empty_string_on_errors(self):
        for err in (subprocess.CalledProcessError(1, "git"), FileNotFoundError()):
            with patch.object(handoff.subprocess, "run", side_effect=err):
                self.assertEqual(handoff.get_git_status(), "")


class TestGenerateTaskId(unittest.TestCase):
    def test_format_and_uniqueness(self):
        ids = {handoff.generate_task_id() for _ in range(20)}
        self.assertEqual(len(ids), 20)
        for task_id in ids:
            self.assertRegex(task_id, r"^TASK-[0-9A-F]{8}$")


class TestCreateHandoffBranch(unittest.TestCase):
    def test_creates_branch_and_returns_name(self):
        with patch.object(handoff.subprocess, "run") as mock_run:
            result = handoff.create_handoff_branch("logging_fix")
            self.assertEqual(result, "handoff-logging_fix")
            mock_run.assert_called_once_with(
                ["git", "checkout", "-b", "handoff-logging_fix"], check=True
            )

    def test_returns_none_on_error(self):
        buf = io.StringIO()
        with (
            patch.object(
                handoff.subprocess,
                "run",
                side_effect=subprocess.CalledProcessError(128, "git"),
            ),
            contextlib.redirect_stdout(buf),
        ):
            self.assertIsNone(handoff.create_handoff_branch("bad"))
        self.assertIn("Failed to create branch handoff-bad", buf.getvalue())

    def test_returns_none_on_missing_git(self):
        with (
            patch.object(handoff.subprocess, "run", side_effect=FileNotFoundError),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertIsNone(handoff.create_handoff_branch("nogit"))


class TestScratchpadAndRoadmap(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_cwd = os.getcwd()
        os.chdir(self._tmpdir.name)
        Path("roadmap").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        os.chdir(self._orig_cwd)
        self._tmpdir.cleanup()

    def test_create_scratchpad_default_analysis(self):
        with patch.object(handoff, "get_current_branch", return_value="handoff-demo"):
            path = handoff.create_scratchpad("logging_fix", "Add file logging")
        self.assertEqual(path, "roadmap/scratchpad_handoff_logging_fix.md")
        content = Path(path).read_text(encoding="utf-8")
        self.assertIn("# Scratchpad: Logging Fix", content)
        self.assertIn("**Branch**: handoff-demo", content)
        self.assertIn("**Goal**: Add file logging", content)
        self.assertIn("Add analysis details here...", content)

    def test_create_scratchpad_custom_analysis(self):
        with patch.object(handoff, "get_current_branch", return_value="main"):
            path = handoff.create_scratchpad(
                "cache_fix", "Fix stale cache", analysis_content="Root cause found."
            )
        content = Path(path).read_text(encoding="utf-8")
        self.assertIn("Root cause found.", content)
        self.assertNotIn("Add analysis details here...", content)

    def test_update_roadmap_inserts_once_under_next_priority(self):
        roadmap_path = Path("roadmap/roadmap.md")
        roadmap_path.write_text(
            "# Roadmap\n\n"
            "### Next Priority Tasks (Ready to Start)\n"
            "- **TASK-00000001** Existing item\n\n"
            "### Next Priority Tasks (Ready to Start)\n"
            "- Duplicate section header\n",
            encoding="utf-8",
        )
        with patch.object(handoff, "generate_task_id", return_value="TASK-ABCD1234"):
            task_id = handoff.update_roadmap("api_fix", "Fix API timeout")
        self.assertEqual(task_id, "TASK-ABCD1234")
        updated = roadmap_path.read_text(encoding="utf-8")
        expected_line = "- **TASK-ABCD1234** 🟡 Fix API timeout - HANDOFF READY"
        self.assertEqual(updated.count(expected_line), 1)
        self.assertIn("- **TASK-00000001** Existing item", updated)
        lines = updated.splitlines()
        idx_header = lines.index("### Next Priority Tasks (Ready to Start)")
        self.assertEqual(lines[idx_header + 1], expected_line)


class TestCreatePr(unittest.TestCase):
    def test_success_runs_git_and_gh_commands(self):
        gh_res = MagicMock(stdout="https://github.com/org/repo/pull/42\n")
        with (
            patch.object(handoff, "get_current_branch", return_value="handoff-demo"),
            patch.object(
                handoff.subprocess,
                "run",
                side_effect=[MagicMock(), MagicMock(), MagicMock(), gh_res],
            ) as mock_run,
        ):
            url = handoff.create_pr(
                "demo", "Demo task", "roadmap/scratchpad_handoff_demo.md"
            )
        self.assertEqual(url, "https://github.com/org/repo/pull/42")
        self.assertEqual(mock_run.call_count, 4)
        self.assertEqual(
            mock_run.call_args_list[0].args[0],
            ["git", "add", "roadmap/scratchpad_handoff_demo.md", "roadmap/roadmap.md"],
        )
        self.assertEqual(
            mock_run.call_args_list[2].args[0],
            ["git", "push", "-u", "origin", "handoff-demo"],
        )
        pr_cmd = mock_run.call_args_list[3].args[0]
        self.assertEqual(pr_cmd[:4], ["gh", "pr", "create", "--title"])
        self.assertEqual(pr_cmd[4], "Handoff: Demo task")

    def test_returns_none_on_subprocess_error(self):
        buf = io.StringIO()
        with (
            patch.object(handoff, "get_current_branch", return_value="handoff-demo"),
            patch.object(
                handoff.subprocess,
                "run",
                side_effect=subprocess.CalledProcessError(1, "gh"),
            ),
            contextlib.redirect_stdout(buf),
        ):
            self.assertIsNone(handoff.create_pr("demo", "Demo task", "s.md"))
        self.assertIn("Failed to create PR", buf.getvalue())


class TestCreateNewRoadmapBranch(unittest.TestCase):
    def test_creates_timestamped_roadmap_branch(self):
        with patch.object(handoff.subprocess, "run") as mock_run:
            branch = handoff.create_new_roadmap_branch()
        self.assertRegex(branch, r"^roadmap\d+$")
        self.assertEqual(mock_run.call_args_list[0].args[0], ["git", "checkout", "main"])
        self.assertEqual(
            mock_run.call_args_list[1].args[0], ["git", "pull", "origin", "main"]
        )
        self.assertEqual(
            mock_run.call_args_list[2].args[0], ["git", "checkout", "-b", branch]
        )

    def test_returns_none_on_errors(self):
        for err in (subprocess.CalledProcessError(1, "git"), FileNotFoundError()):
            with (
                patch.object(handoff.subprocess, "run", side_effect=err),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertIsNone(handoff.create_new_roadmap_branch())


class TestGenerateWorkerPrompt(unittest.TestCase):
    def test_includes_task_reference_and_scratchpad(self):
        prompt = handoff.generate_worker_prompt(
            "demo",
            "Implement retry logic",
            "https://github.com/org/repo/pull/99",
            "roadmap/scratchpad_handoff_demo.md",
        )
        self.assertIn("Implement retry logic", prompt)
        self.assertIn("https://github.com/org/repo/pull/99", prompt)
        self.assertIn("`roadmap/scratchpad_handoff_demo.md`", prompt)
        self.assertIn("### Deliverables", prompt)


class TestMain(unittest.TestCase):
    def test_prints_usage_when_too_few_args(self):
        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["handoff.py", "only_one"]),
            contextlib.redirect_stdout(buf),
        ):
            handoff.main()
        self.assertIn("Usage: /handoff [task_name] [description]", buf.getvalue())

    def test_aborts_when_git_status_dirty(self):
        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["handoff.py", "t1", "Desc"]),
            patch.object(handoff, "get_git_status", return_value="M file.py"),
            patch.object(handoff, "create_handoff_branch") as mock_branch,
            contextlib.redirect_stdout(buf),
        ):
            handoff.main()
        self.assertIn("uncommitted changes", buf.getvalue())
        mock_branch.assert_not_called()

    def test_aborts_when_branch_creation_fails(self):
        with (
            patch.object(sys, "argv", ["handoff.py", "t1", "Desc"]),
            patch.object(handoff, "get_git_status", return_value=""),
            patch.object(handoff, "create_handoff_branch", return_value=None),
            patch.object(handoff, "create_scratchpad") as mock_sp,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            handoff.main()
        mock_sp.assert_not_called()

    def test_aborts_when_pr_creation_fails(self):
        with (
            patch.object(sys, "argv", ["handoff.py", "t1", "Desc"]),
            patch.object(handoff, "get_git_status", return_value=""),
            patch.object(handoff, "create_handoff_branch", return_value="handoff-t1"),
            patch.object(handoff, "create_scratchpad", return_value="sp.md"),
            patch.object(handoff, "update_roadmap", return_value="TASK-12345678"),
            patch.object(handoff, "create_pr", return_value=None),
            patch.object(handoff, "create_new_roadmap_branch") as mock_new,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            handoff.main()
        mock_new.assert_not_called()

    def test_happy_path_prints_summary_and_worker_prompt(self):
        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["handoff.py", "t1", "Ship", "feature"]),
            patch.object(handoff, "get_git_status", return_value=""),
            patch.object(handoff, "create_handoff_branch", return_value="handoff-t1"),
            patch.object(handoff, "create_scratchpad", return_value="sp.md"),
            patch.object(handoff, "update_roadmap", return_value="TASK-12345678"),
            patch.object(
                handoff,
                "create_pr",
                return_value="https://github.com/org/repo/pull/7",
            ),
            patch.object(
                handoff, "create_new_roadmap_branch", return_value="roadmap999"
            ),
            contextlib.redirect_stdout(buf),
        ):
            handoff.main()
        out = buf.getvalue()
        self.assertIn("HANDOFF COMPLETE", out)
        self.assertIn("TASK-12345678", out)
        self.assertIn("roadmap999", out)
        self.assertIn("Ship feature", out)
        self.assertIn("https://github.com/org/repo/pull/7", out)


if __name__ == "__main__":
    unittest.main()
