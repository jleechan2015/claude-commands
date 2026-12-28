#!/usr/bin/env python3
"""Offline stdlib unit tests for .claude/commands/gstatus.py."""

import importlib.util
import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

GSTATUS_PATH = Path(__file__).resolve().parent.parent / ".claude" / "commands" / "gstatus.py"
SPEC = importlib.util.spec_from_file_location("gstatus_under_test", GSTATUS_PATH)
assert SPEC is not None and SPEC.loader is not None
gstatus = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gstatus)


class TestRunCommand(unittest.TestCase):
    def test_string_command_uses_shell_false_and_strips_stdout(self):
        completed = subprocess.CompletedProcess(
            args=["git", "status"], returncode=0, stdout="  clean output\n", stderr=""
        )
        with mock.patch.object(gstatus.subprocess, "run", return_value=completed) as run_mock:
            result = gstatus.run_command("git status", shell=True)

        self.assertEqual(result, "clean output")
        run_mock.assert_called_once()
        args, kwargs = run_mock.call_args
        self.assertEqual(args[0], ["git", "status"])
        self.assertFalse(kwargs["shell"])

    def test_nonzero_returncode_returns_none(self):
        completed = subprocess.CompletedProcess(
            args=["git", "status"], returncode=1, stdout="error", stderr="fail"
        )
        with mock.patch.object(gstatus.subprocess, "run", return_value=completed):
            self.assertIsNone(gstatus.run_command(["git", "status"]))

    def test_invalid_shlex_syntax_returns_none(self):
        with mock.patch.object(gstatus.subprocess, "run") as run_mock:
            self.assertIsNone(gstatus.run_command('git commit -m "unterminated'))
        run_mock.assert_not_called()

    def test_timeout_and_file_not_found_return_none(self):
        for exc in (subprocess.TimeoutExpired(cmd=["git"], timeout=30), FileNotFoundError("no git")):
            with mock.patch.object(gstatus.subprocess, "run", side_effect=exc):
                self.assertIsNone(gstatus.run_command(["git", "status"]))


class TestGetRepoInfo(unittest.TestCase):
    def test_valid_remote_formats(self):
        cases = [
            ("https://github.com/octo-org/my.repo_1.git", ("octo-org", "my.repo_1")),
            ("git@github.com:octo-org/my-repo.git", ("octo-org", "my-repo")),
            ("ssh://git@github.com/octo-org/my-repo", ("octo-org", "my-repo")),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                with mock.patch.object(gstatus, "run_command", return_value=url):
                    self.assertEqual(gstatus.get_repo_info(), expected)

    def test_rejects_invalid_and_unsafe_remotes(self):
        bad_urls = [
            None,
            "",
            "https://gitlab.com/owner/repo.git",
            "https://evil-github.com/owner/repo.git",
            "https://github.com/../repo.git",
            "https://github.com/owner/..git",
            "https://github.com/only-owner",
            "https://github.com/" + ("a" * 40) + "/repo.git",
            "https://github.com/owner/" + ("b" * 101) + ".git",
            "https://github.com/owner;rm/repo.git",
            "https://github.com/owner/repo/" + ("x" * 1000),
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with mock.patch.object(gstatus, "run_command", return_value=url):
                    self.assertEqual(gstatus.get_repo_info(), (None, None))


class TestGetPrNumberAndCiStatus(unittest.TestCase):
    def test_get_pr_number_parses_int_and_numeric_string(self):
        for payload in ('[{"number": 42}]', '[{"number": "42"}]'):
            with self.subTest(payload=payload):
                with mock.patch.object(gstatus, "run_command", side_effect=["feat/x", payload]):
                    self.assertEqual(gstatus.get_pr_number(), 42)

    def test_get_pr_number_handles_missing_branch_and_bad_json(self):
        with mock.patch.object(gstatus, "run_command", return_value=None):
            self.assertIsNone(gstatus.get_pr_number())

        for payload in ("not-json", "{}", "[]", '[{"number": "abc"}]', '[{"number": -1}]'):
            with self.subTest(payload=payload):
                with mock.patch.object(gstatus, "run_command", side_effect=["feat/x", payload]):
                    self.assertIsNone(gstatus.get_pr_number())

    def test_get_pr_ci_status_edges(self):
        with mock.patch.object(gstatus, "run_command") as run_mock:
            self.assertIsNone(gstatus.get_pr_ci_status(None))
        run_mock.assert_not_called()

        valid_payload = json.dumps(
            {"mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "state": "OPEN"}
        )
        with mock.patch.object(gstatus, "run_command", return_value=valid_payload):
            self.assertEqual(
                gstatus.get_pr_ci_status(7),
                {
                    "mergeable": "MERGEABLE",
                    "mergeStateStatus": "CLEAN",
                    "state": "OPEN",
                    "statusCheckRollup": [],
                },
            )

        for bad in (None, "bad-json", "[]"):
            with self.subTest(bad=bad):
                with mock.patch.object(gstatus, "run_command", return_value=bad):
                    self.assertIsNone(gstatus.get_pr_ci_status(7))


class TestAnalyzeCiStatus(unittest.TestCase):
    def test_none_or_non_dict_returns_conservative_unknown_defaults(self):
        for value in (None, {}, "invalid", []):
            with self.subTest(value=value):
                result = gstatus.analyze_ci_status(value)
                self.assertEqual(result["mergeable_status"], "UNKNOWN")
                self.assertFalse(result["is_mergeable"])
                self.assertTrue(result["has_failures"])

    def test_classifies_checks_and_non_dict_entries(self):
        ci_status = {
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "statusCheckRollup": [
                "ignore-me",
                {"name": "unit", "conclusion": "FAILURE", "isRequired": True, "description": "boom"},
                {"context": "legacy", "state": "ERROR"},
                {"name": "timed", "conclusion": "TIMED_OUT", "isRequired": False},
                {"name": "lint", "conclusion": "SUCCESS", "isRequired": True},
                {"context": "status-ok", "state": "SUCCESS"},
                {"name": "skip-me", "status": "COMPLETED", "conclusion": "SKIPPED"},
                {"name": "running", "status": "IN_PROGRESS", "conclusion": None},
                {"name": "stale", "status": "COMPLETED", "conclusion": "STALE"},
                {"context": "wait", "state": "PENDING"},
            ],
        }
        res = gstatus.analyze_ci_status(ci_status)

        self.assertEqual([c["name"] for c in res["failing_checks"]], ["unit", "legacy", "timed"])
        self.assertIs(res["failing_checks"][0]["required"], True)
        self.assertIsNone(res["failing_checks"][2]["required"])
        self.assertEqual([c["name"] for c in res["passing_checks"]], ["lint", "status-ok", "skip-me"])
        self.assertEqual([c["name"] for c in res["pending_checks"]], ["running", "stale", "wait"])
        self.assertTrue(res["has_failures"])
        self.assertTrue(res["has_pending"])
        self.assertFalse(res["is_mergeable"])

    def test_mergeable_flags_matrix(self):
        clean = gstatus.analyze_ci_status(
            {
                "mergeable": "MERGEABLE",
                "mergeStateStatus": "CLEAN",
                "statusCheckRollup": [{"name": "ok", "conclusion": "SUCCESS"}],
            }
        )
        self.assertTrue(clean["is_mergeable"])
        self.assertFalse(clean["has_failures"])
        self.assertFalse(clean["has_pending"])

        flag_cases = [
            ("UNSTABLE", "MERGEABLE", "is_unstable"),
            ("DIRTY", "CONFLICTING", "is_dirty"),
            ("BLOCKED", "MERGEABLE", "is_blocked"),
            ("HAS_HOOKS", "MERGEABLE", "is_blocked"),
            ("BEHIND", "MERGEABLE", "is_behind"),
            ("DRAFT", "MERGEABLE", "is_draft"),
        ]
        for merge_state, mergeable, flag_name in flag_cases:
            with self.subTest(merge_state=merge_state, mergeable=mergeable):
                res = gstatus.analyze_ci_status(
                    {
                        "mergeable": mergeable,
                        "mergeStateStatus": merge_state,
                        "statusCheckRollup": "not-a-list",
                    }
                )
                self.assertFalse(res["is_mergeable"])
                self.assertTrue(res[flag_name])


class TestGitAndCommitHelpers(unittest.TestCase):
    def test_get_git_status_parses_ahead_behind_and_porcelain(self):
        porcelain = "\n".join(
            [
                "UU conflict.py",
                "M  staged.py",
                "A  added.py",
                " M modified.py",
                " D deleted.py",
                "?? untracked.py",
            ]
        )
        with mock.patch.object(
            gstatus,
            "run_command",
            side_effect=["feat/x", "origin/feat/x", "2\t5", porcelain],
        ):
            status = gstatus.get_git_status()

        self.assertEqual(status["ahead_behind"], {"ahead": 5, "behind": 2})
        self.assertEqual(status["conflicts"], ["conflict.py"])
        self.assertEqual(status["staged"], ["staged.py", "added.py"])
        self.assertEqual(status["modified"], ["modified.py", "deleted.py"])
        self.assertEqual(status["untracked"], ["untracked.py"])

    def test_get_git_status_malformed_ahead_behind_and_no_upstream(self):
        with mock.patch.object(
            gstatus,
            "run_command",
            side_effect=["main", "origin/main", "unexpected", ""],
        ):
            status = gstatus.get_git_status()
        self.assertEqual(status["ahead_behind"], {"ahead": 0, "behind": 0})

        with mock.patch.object(gstatus, "run_command", side_effect=["main", None, ""]):
            status_no_up = gstatus.get_git_status()
        self.assertIsNone(status_no_up["ahead_behind"])

    def test_get_recent_commits_api_filters_and_non_list(self):
        payload = json.dumps([{"sha": "abcdef1234"}, {"no_sha": True}, "bad"])
        with mock.patch.object(gstatus, "get_repo_info", return_value=("org", "repo")):
            with mock.patch.object(gstatus, "run_command", return_value=payload):
                commits = gstatus.get_recent_commits(branch="main", limit=3)
            self.assertEqual(commits, [{"sha": "abcdef1234"}])

            with mock.patch.object(gstatus, "run_command", return_value='{"message": "not a list"}'):
                self.assertEqual(gstatus.get_recent_commits(), [])

    def test_get_recent_commits_falls_back_to_git_log(self):
        log_out = "1234567890abcdef|Alice|2026-12-28 00:00:00 +0000|feat: pipe | safe\nmalformed"
        with mock.patch.object(gstatus, "get_repo_info", return_value=(None, None)):
            with mock.patch.object(gstatus, "run_command", return_value=log_out):
                commits = gstatus.get_recent_commits(branch="dev", limit=2)

        self.assertEqual(len(commits), 1)
        self.assertEqual(commits[0]["sha"], "12345678")
        self.assertEqual(commits[0]["author"]["name"], "Alice")
        self.assertEqual(commits[0]["commit"]["message"], "feat: pipe | safe")

    def test_format_commit_edges(self):
        full = {
            "sha": "1234567890abcdef",
            "author": {"name": "Alice"},
            "commit": {"author": {"date": "2026-12-28T08:15:00Z"}, "message": "Line 1\nLine 2"},
        }
        self.assertEqual(gstatus.format_commit(full), "  12345678 Alice 12/28 08:15 Line 1")

        bad_date = {
            "commit": {"author": {"name": "Bob", "date": "2026-12-28 invalid"}, "message": "msg"}
        }
        self.assertEqual(gstatus.format_commit(bad_date), "  unknown Bob 2026-12-28 msg")

        self.assertEqual(gstatus.format_commit({}), "  unknown Unknown unknown ")
        self.assertEqual(gstatus.format_commit("not-a-dict"), "  not-a-dict")

    def test_get_file_changes_parses_statuses_and_missing_branch(self):
        with mock.patch.object(gstatus, "run_command", return_value=None):
            self.assertEqual(gstatus.get_file_changes(), {"added": [], "modified": [], "deleted": []})

        diff_out = "A\tnew file.py\nM\tedit.py\nD\tremoved.py\nR100\tignored.py"
        with mock.patch.object(gstatus, "run_command", side_effect=["feat/x", diff_out]):
            changes = gstatus.get_file_changes()

        self.assertEqual(
            changes,
            {"added": ["new file.py"], "modified": ["edit.py"], "deleted": ["removed.py"]},
        )

    def test_main_rejects_non_integer_pr_arg(self):
        buf = io.StringIO()
        with mock.patch.object(gstatus.sys, "argv", ["gstatus.py", "not-a-number"]):
            with redirect_stdout(buf):
                gstatus.main()
        self.assertIn("Invalid PR number: not-a-number", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
