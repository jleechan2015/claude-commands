#!/usr/bin/env python3
"""Offline stdlib unit tests for .claude/commands/pr_utils.py."""

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parents[1] / ".claude" / "commands" / "pr_utils.py"
SPEC = importlib.util.spec_from_file_location("pr_utils", MODULE_PATH)
pr_utils = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(pr_utils)


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class TestGitQueries(unittest.TestCase):
    def test_get_current_branch_strips_whitespace(self):
        with mock.patch.object(pr_utils.subprocess, "run", return_value=_completed("  feat/test\n")) as run:
            self.assertEqual(pr_utils.get_current_branch(), "feat/test")
            run.assert_called_once_with(
                ["git", "branch", "--show-current"],
                capture_output=True,
                text=True,
                check=True,
            )

    def test_get_current_branch_error_returns_unknown(self):
        for exc in (subprocess.CalledProcessError(1, "git"), FileNotFoundError("git")):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(pr_utils.subprocess, "run", side_effect=exc):
                    self.assertEqual(pr_utils.get_current_branch(), "unknown")

    def test_get_remote_tracking_branch_success(self):
        with mock.patch.object(pr_utils.subprocess, "run", return_value=_completed("origin/main\n")) as run:
            self.assertEqual(pr_utils.get_remote_tracking_branch(), "origin/main")
            run.assert_called_once_with(
                ["git", "rev-parse", "--abbrev-ref", "@{upstream}"],
                capture_output=True,
                text=True,
                check=True,
            )

    def test_get_remote_tracking_branch_error_returns_none(self):
        for exc in (subprocess.CalledProcessError(128, "git"), FileNotFoundError("git")):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(pr_utils.subprocess, "run", side_effect=exc):
                    self.assertIsNone(pr_utils.get_remote_tracking_branch())

    def test_get_git_log_summary_returns_lines(self):
        with mock.patch.object(
            pr_utils.subprocess, "run", return_value=_completed("abc123 first\ndef456 second\n")
        ) as run:
            result = pr_utils.get_git_log_summary(base_branch="develop", max_commits=5)
            self.assertEqual(result, ["abc123 first", "def456 second"])
            run.assert_called_once_with(
                ["git", "log", "develop..HEAD", "--oneline", "-5"],
                capture_output=True,
                text=True,
                check=True,
            )

    def test_get_git_log_summary_empty_and_error(self):
        with mock.patch.object(pr_utils.subprocess, "run", return_value=_completed("   \n")):
            self.assertEqual(pr_utils.get_git_log_summary(), [])
        for exc in (subprocess.CalledProcessError(128, "git"), FileNotFoundError("git")):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(pr_utils.subprocess, "run", side_effect=exc):
                    self.assertEqual(pr_utils.get_git_log_summary(), [])

    def test_get_files_changed_returns_lines(self):
        with mock.patch.object(pr_utils.subprocess, "run", return_value=_completed("a.py\nb/c.py\n")) as run:
            self.assertEqual(pr_utils.get_files_changed(base_branch="origin/main"), ["a.py", "b/c.py"])
            run.assert_called_once_with(
                ["git", "diff", "--name-only", "origin/main...HEAD"],
                capture_output=True,
                text=True,
                check=True,
            )

    def test_get_files_changed_empty_and_error(self):
        with mock.patch.object(pr_utils.subprocess, "run", return_value=_completed("")):
            self.assertEqual(pr_utils.get_files_changed(), [])
        for exc in (subprocess.CalledProcessError(128, "git"), FileNotFoundError("git")):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(pr_utils.subprocess, "run", side_effect=exc):
                    self.assertEqual(pr_utils.get_files_changed(), [])


class TestPrDiscoveryAndPush(unittest.TestCase):
    def test_check_pr_exists_for_branch_returns_first_match(self):
        prs = [
            {"number": 42, "url": "https://github.com/org/repo/pull/42", "state": "OPEN", "title": "First"},
            {"number": 43, "url": "https://github.com/org/repo/pull/43", "state": "CLOSED", "title": "Second"},
        ]
        with mock.patch.object(pr_utils.subprocess, "run", return_value=_completed(json.dumps(prs))) as run:
            self.assertEqual(pr_utils.check_pr_exists_for_branch("feat/x"), prs[0])
            run.assert_called_once_with(
                ["gh", "pr", "list", "--head", "feat/x", "--json", "number,url,state,title"],
                capture_output=True,
                text=True,
                check=True,
            )

    def test_check_pr_exists_uses_current_branch_when_omitted(self):
        with (
            mock.patch.object(pr_utils, "get_current_branch", return_value="feat/auto"),
            mock.patch.object(pr_utils.subprocess, "run", return_value=_completed("[]")) as run,
        ):
            self.assertIsNone(pr_utils.check_pr_exists_for_branch())
            self.assertIn("feat/auto", run.call_args.args[0])

    def test_check_pr_exists_handles_errors_and_bad_json(self):
        with mock.patch.object(pr_utils.subprocess, "run", return_value=_completed("{not-json")):
            self.assertIsNone(pr_utils.check_pr_exists_for_branch("feat/x"))
        with mock.patch.object(pr_utils.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "gh")):
            self.assertIsNone(pr_utils.check_pr_exists_for_branch("feat/x"))

    def test_create_or_update_pr_updates_existing(self):
        existing = {"number": 7, "url": "https://github.com/org/repo/pull/7"}
        with (
            mock.patch.object(pr_utils, "get_current_branch", return_value="feat/x"),
            mock.patch.object(pr_utils, "check_pr_exists_for_branch", return_value=existing),
            mock.patch.object(pr_utils.subprocess, "run", return_value=_completed()) as run,
        ):
            ok, url = pr_utils.create_or_update_pr("New Title", "New Body")
            self.assertEqual((ok, url), (True, existing["url"]))
            run.assert_called_once_with(
                ["gh", "pr", "edit", "7", "--title", "New Title", "--body", "New Body"],
                check=True,
            )

    def test_create_or_update_pr_creates_new_and_draft(self):
        for draft, expect_flag in ((False, False), (True, True)):
            with self.subTest(draft=draft):
                with (
                    mock.patch.object(pr_utils, "get_current_branch", return_value="feat/new"),
                    mock.patch.object(pr_utils, "check_pr_exists_for_branch", return_value=None),
                    mock.patch.object(
                        pr_utils.subprocess,
                        "run",
                        return_value=_completed("https://github.com/org/repo/pull/99\n"),
                    ) as run,
                ):
                    ok, url = pr_utils.create_or_update_pr("T", "B", draft=draft, base="develop")
                    self.assertEqual((ok, url), (True, "https://github.com/org/repo/pull/99"))
                    cmd = run.call_args.args[0]
                    self.assertEqual(
                        cmd[:8],
                        ["gh", "pr", "create", "--title", "T", "--body", "B", "--base"],
                    )
                    self.assertEqual(cmd[8], "develop")
                    self.assertEqual("--draft" in cmd, expect_flag)

    def test_create_or_update_pr_failure_returns_false(self):
        err = subprocess.CalledProcessError(1, "gh")
        with (
            mock.patch.object(pr_utils, "get_current_branch", return_value="feat/x"),
            mock.patch.object(pr_utils, "check_pr_exists_for_branch", return_value=None),
            mock.patch.object(pr_utils.subprocess, "run", side_effect=err),
        ):
            ok, msg = pr_utils.create_or_update_pr("T", "B")
            self.assertFalse(ok)
            self.assertIn("gh", msg)

    def test_ensure_pushed_to_remote_sets_upstream_when_missing(self):
        with (
            mock.patch.object(pr_utils, "get_current_branch", return_value="feat/u"),
            mock.patch.object(pr_utils, "get_remote_tracking_branch", return_value=None),
            mock.patch.object(pr_utils.subprocess, "run", return_value=_completed()) as run,
        ):
            self.assertTrue(pr_utils.ensure_pushed_to_remote())
            run.assert_called_once_with(["git", "push", "-u", "origin", "HEAD:feat/u"], check=True)

    def test_ensure_pushed_to_remote_pushes_when_upstream_exists(self):
        with (
            mock.patch.object(pr_utils, "get_current_branch", return_value="feat/u"),
            mock.patch.object(pr_utils, "get_remote_tracking_branch", return_value="origin/feat/u"),
            mock.patch.object(pr_utils.subprocess, "run", return_value=_completed()) as run,
        ):
            self.assertTrue(pr_utils.ensure_pushed_to_remote())
            run.assert_called_once_with(["git", "push"], check=True)

    def test_ensure_pushed_to_remote_errors_return_false(self):
        for exc in (subprocess.CalledProcessError(1, "git"), FileNotFoundError("git")):
            with self.subTest(exc=type(exc).__name__):
                with (
                    mock.patch.object(pr_utils, "get_current_branch", return_value="feat/u"),
                    mock.patch.object(pr_utils, "get_remote_tracking_branch", return_value="origin/feat/u"),
                    mock.patch.object(pr_utils.subprocess, "run", side_effect=exc),
                ):
                    self.assertFalse(pr_utils.ensure_pushed_to_remote())


class TestTestsAndFormatting(unittest.TestCase):
    def test_run_tests_success(self):
        with mock.patch.object(pr_utils.subprocess, "run", return_value=_completed("12 tests passed")) as run:
            self.assertEqual(pr_utils.run_tests("./custom.sh"), (True, "12 tests passed"))
            run.assert_called_once_with(["./custom.sh"], capture_output=True, text=True, check=True)

    def test_run_tests_failure_prefers_stdout_then_str(self):
        err_with_out = subprocess.CalledProcessError(1, "./run_tests.sh", output="FAIL line")
        with mock.patch.object(pr_utils.subprocess, "run", side_effect=err_with_out):
            self.assertEqual(pr_utils.run_tests(), (False, "FAIL line"))

        err_no_out = subprocess.CalledProcessError(2, "./run_tests.sh", output="")
        with mock.patch.object(pr_utils.subprocess, "run", side_effect=err_no_out):
            ok, msg = pr_utils.run_tests()
            self.assertFalse(ok)
            self.assertIn("returned non-zero exit status 2", msg)

    def test_format_test_results(self):
        self.assertEqual(
            pr_utils.format_test_results(True, "Summary: 42 TESTS PASSED!"),
            "✅ **Tests**: 42 tests passing",
        )
        self.assertEqual(
            pr_utils.format_test_results(True, "all green"),
            "✅ **Tests**: all tests passing",
        )
        self.assertEqual(
            pr_utils.format_test_results(False, "1 failed"),
            "❌ **Tests**: Some tests failing (see details below)",
        )


class TestScratchpadAndDescription(unittest.TestCase):
    def test_read_scratchpad_reads_existing_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            try:
                os.chdir(tmp)
                os.makedirs("roadmap", exist_ok=True)
                Path("roadmap/scratchpad_feat_a.md").write_text("hello scratchpad")
                self.assertEqual(pr_utils.read_scratchpad("feat_a"), "hello scratchpad")
                self.assertIsNone(pr_utils.read_scratchpad("missing"))
                with mock.patch.object(pr_utils, "get_current_branch", return_value="feat_a"):
                    self.assertEqual(pr_utils.read_scratchpad(), "hello scratchpad")
            finally:
                os.chdir(cwd)

    def test_parse_scratchpad_summary_empty(self):
        expected = {"goal": "", "summary": "", "implementation": "", "testing": ""}
        self.assertEqual(pr_utils.parse_scratchpad_summary(""), expected)

    def test_parse_scratchpad_summary_sections_and_edge_cases(self):
        content = (
            "**Goal**: Fix bug: handle colons\n"
            "## Analysis Summary\n"
            "Line one\n"
            "### Ignored subheading\n"
            "Line two\n"
            "## Implementation\n"
            "Edited module\n"
            "## Testing\n"
            "Run unittest\n"
        )
        parsed = pr_utils.parse_scratchpad_summary(content)
        self.assertEqual(parsed["goal"], "Fix bug: handle colons")
        self.assertEqual(parsed["summary"], "Line one\nLine two")
        self.assertEqual(parsed["implementation"], "Edited module")
        self.assertEqual(parsed["testing"], "Run unittest")

    def test_generate_pr_description_normal_with_truncation(self):
        long_impl = "I" * 600
        scratchpad = (
            "**Goal**: Ship cleanly\n"
            "## Summary\n"
            "Great change\n"
            "## Implementation\n"
            f"{long_impl}\n"
            "## Testing\n"
            "All unit tests\n"
        )
        files = [f"file_{i}.py" for i in range(25)]
        desc = pr_utils.generate_pr_description(
            title="Title",
            branch="feat/clean",
            test_success=True,
            test_output="15 tests passed",
            scratchpad_content=scratchpad,
            commit_messages=["ignored when scratchpad summary exists"],
            files_changed=files,
            is_handoff=False,
        )
        self.assertIn("**Branch**: `feat/clean`", desc)
        self.assertIn("✅ **Tests**: 15 tests passing", desc)
        self.assertIn("**Goal**: Ship cleanly", desc)
        self.assertIn("### Description\n\nGreat change", desc)
        self.assertNotIn("### Changes", desc)
        self.assertIn(f"### Implementation Details\n\n{'I' * 500}...", desc)
        self.assertIn("### Files Changed (25)", desc)
        self.assertIn("- `file_19.py`", desc)
        self.assertNotIn("- `file_20.py`", desc)
        self.assertIn("- ... and 5 more files", desc)
        self.assertIn("### Testing Requirements\n\nAll unit tests", desc)
        self.assertNotIn("### Test Output", desc)
        self.assertIn("Co-Authored-By: Claude", desc)

    def test_generate_pr_description_falls_back_to_commits_and_includes_failed_output(self):
        commits = [f"c{i} msg" for i in range(12)]
        long_err = "E" * 1200
        desc = pr_utils.generate_pr_description(
            title="Fix",
            branch="feat/fail",
            test_success=False,
            test_output=long_err,
            commit_messages=commits,
            files_changed=["only.py"],
        )
        self.assertIn("### Changes\n\n", desc)
        self.assertIn("- c9 msg", desc)
        self.assertNotIn("- c10 msg", desc)
        self.assertIn("❌ **Tests**: Some tests failing", desc)
        self.assertIn(f"### Test Output\n\n```\n{'E' * 1000}...\n```", desc)

    def test_generate_pr_description_handoff_mode(self):
        scratchpad = (
            "**Goal**: Plan handoff\n"
            "## Summary\n"
            "Plan details\n"
            "## Implementation\n"
            "Should be omitted\n"
            "## Testing\n"
            "Verify later\n"
        )
        desc = pr_utils.generate_pr_description(
            title="Handoff",
            branch="feat/handoff",
            test_success=False,
            test_output="error output",
            scratchpad_content=scratchpad,
            files_changed=["a.py"],
            is_handoff=True,
        )
        self.assertIn("Ready for implementation handoff", desc)
        self.assertIn("roadmap/scratchpad_handoff_feat/handoff.md", desc)
        self.assertNotIn("**Branch**:", desc)
        self.assertNotIn("### Implementation Details", desc)
        self.assertNotIn("### Files Changed", desc)
        self.assertNotIn("### Test Output", desc)
        self.assertNotIn("Co-Authored-By: Claude", desc)
        self.assertIn("### Testing Requirements\n\nVerify later", desc)


if __name__ == "__main__":
    unittest.main()
