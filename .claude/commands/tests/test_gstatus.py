"""Offline unit tests for .claude/commands/gstatus.py."""

import importlib.util
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

GSTATUS_PATH = Path(__file__).resolve().parents[1] / "gstatus.py"
_SPEC = importlib.util.spec_from_file_location("gstatus_module", GSTATUS_PATH)
assert _SPEC is not None and _SPEC.loader is not None
gstatus = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gstatus)


class TestRunCommand(unittest.TestCase):
    def test_string_command_splits_and_forces_shell_false(self):
        mock_proc = MagicMock(returncode=0, stdout="  ok\n")
        with patch.object(gstatus.subprocess, "run", return_value=mock_proc) as run:
            out = gstatus.run_command("echo hello world", shell=True)
        self.assertEqual(out, "ok")
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["echo", "hello", "world"])
        self.assertFalse(kwargs["shell"])

    def test_nonzero_exit_returns_none(self):
        mock_proc = MagicMock(returncode=1, stdout="err")
        with patch.object(gstatus.subprocess, "run", return_value=mock_proc):
            self.assertIsNone(gstatus.run_command(["git", "status"]))

    def test_exceptions_return_none(self):
        for exc in (
            subprocess.TimeoutExpired(cmd="git", timeout=30),
            FileNotFoundError("missing"),
        ):
            with patch.object(gstatus.subprocess, "run", side_effect=exc):
                self.assertIsNone(gstatus.run_command(["git", "status"]))

    def test_invalid_shell_syntax_returns_none(self):
        self.assertIsNone(gstatus.run_command("echo 'unterminated"))


class TestGetRepoInfo(unittest.TestCase):
    def test_https_ssh_and_ssh_scheme_urls(self):
        cases = [
            ("https://github.com/octo/hello-world.git", ("octo", "hello-world")),
            ("https://github.com/octo/hello-world", ("octo", "hello-world")),
            ("git@github.com:octo/hello.repo.git", ("octo", "hello.repo")),
            ("ssh://git@github.com/octo/sub-repo.git", ("octo", "sub-repo")),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                with patch.object(gstatus, "run_command", return_value=url):
                    self.assertEqual(gstatus.get_repo_info(), expected)

    def test_rejects_invalid_and_non_github_remotes(self):
        bad_urls = [
            None,
            "",
            "https://gitlab.com/octo/repo.git",
            "https://github.com/../repo.git",
            "https://github.com/octo/..git",
            "https://github.com/" + "a" * 1000 + "/repo.git",
            "https://github.com/octo/bad$name.git",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with patch.object(gstatus, "run_command", return_value=url):
                    self.assertEqual(gstatus.get_repo_info(), (None, None))


class TestPrHelpers(unittest.TestCase):
    def test_get_pr_number_variants(self):
        with patch.object(gstatus, "run_command", side_effect=["feat/x", json.dumps([{"number": 42}])]):
            self.assertEqual(gstatus.get_pr_number(), 42)
        with patch.object(gstatus, "run_command", side_effect=["feat/x", json.dumps([{"number": "99"}])]):
            self.assertEqual(gstatus.get_pr_number(), 99)
        with patch.object(gstatus, "run_command", side_effect=["feat/x", "not-json"]):
            self.assertIsNone(gstatus.get_pr_number())
        with patch.object(gstatus, "run_command", side_effect=["feat/x", json.dumps([{"number": "abc"}])]):
            self.assertIsNone(gstatus.get_pr_number())
        with patch.object(gstatus, "run_command", return_value=None):
            self.assertIsNone(gstatus.get_pr_number())

    def test_get_pr_ci_status_edge_cases(self):
        self.assertIsNone(gstatus.get_pr_ci_status(None))
        payload = {
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "state": "OPEN",
            "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"}],
        }
        with patch.object(gstatus, "run_command", return_value=json.dumps(payload)):
            res = gstatus.get_pr_ci_status(12)
        self.assertEqual(res, payload)
        with patch.object(gstatus, "run_command", return_value="[]"):
            self.assertIsNone(gstatus.get_pr_ci_status(12))
        with patch.object(gstatus, "run_command", return_value="{bad"):
            self.assertIsNone(gstatus.get_pr_ci_status(12))


class TestAnalyzeCiStatus(unittest.TestCase):
    def test_invalid_input_returns_conservative_default(self):
        for value in (None, [], "bad"):
            res = gstatus.analyze_ci_status(value)
            self.assertEqual(res["mergeable_status"], "UNKNOWN")
            self.assertFalse(res["is_mergeable"])
            self.assertTrue(res["has_failures"])

    def test_classifies_mixed_checks_and_non_dict_entries(self):
        ci_status = {
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "UNSTABLE",
            "statusCheckRollup": [
                "ignored-non-dict",
                {"name": "unit", "conclusion": "SUCCESS", "isRequired": True},
                {"context": "lint", "state": "ERROR", "description": "boom"},
                {"name": "timeout-job", "conclusion": "TIMED_OUT"},
                {"name": "queued-job", "status": "QUEUED"},
                {"name": "stale-job", "conclusion": "STALE"},
                {"name": "skipped-job", "conclusion": "SKIPPED"},
                {"name": "neutral-job", "conclusion": "NEUTRAL"},
            ],
        }
        res = gstatus.analyze_ci_status(ci_status)
        self.assertEqual([c["name"] for c in res["failing_checks"]], ["lint", "timeout-job"])
        self.assertEqual([c["name"] for c in res["pending_checks"]], ["queued-job", "stale-job"])
        self.assertEqual(
            [c["name"] for c in res["passing_checks"]],
            ["unit", "skipped-job", "neutral-job"],
        )
        self.assertTrue(res["passing_checks"][0]["required"])
        self.assertIsNone(res["failing_checks"][0]["required"])
        self.assertTrue(res["has_failures"])
        self.assertTrue(res["has_pending"])
        self.assertTrue(res["is_unstable"])
        self.assertFalse(res["is_mergeable"])

    def test_truly_mergeable_only_when_clean_and_all_passing(self):
        clean = {
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"}],
        }
        res = gstatus.analyze_ci_status(clean)
        self.assertTrue(res["is_mergeable"])
        self.assertFalse(res["has_failures"])
        self.assertFalse(res["has_pending"])

        blocked = {
            "mergeable": "CONFLICTING",
            "mergeStateStatus": "DIRTY",
            "statusCheckRollup": "not-a-list",
        }
        res_blocked = gstatus.analyze_ci_status(blocked)
        self.assertFalse(res_blocked["is_mergeable"])
        self.assertTrue(res_blocked["is_conflicting"])
        self.assertTrue(res_blocked["is_dirty"])


class TestGitAndCommitHelpers(unittest.TestCase):
    def test_get_git_status_parses_ahead_behind_and_porcelain(self):
        porcelain = "\n".join([
            "UU conflict.py",
            "M  staged.py",
            "A  added.py",
            " M modified.py",
            " D deleted.py",
            "?? new.txt",
        ])
        with patch.object(
            gstatus,
            "run_command",
            side_effect=["feat/x", "origin/feat/x", "2\t5", porcelain],
        ):
            st = gstatus.get_git_status()
        self.assertEqual(st["branch"], "feat/x")
        self.assertEqual(st["ahead_behind"], {"behind": 2, "ahead": 5})
        self.assertEqual(st["conflicts"], ["conflict.py"])
        self.assertEqual(st["staged"], ["staged.py", "added.py"])
        self.assertEqual(st["modified"], ["modified.py", "deleted.py"])
        self.assertEqual(st["untracked"], ["new.txt"])

    def test_get_git_status_malformed_ahead_behind_defaults_to_zero(self):
        with patch.object(
            gstatus,
            "run_command",
            side_effect=["feat/x", "origin/feat/x", "weird output", ""],
        ):
            st = gstatus.get_git_status()
        self.assertEqual(st["ahead_behind"], {"ahead": 0, "behind": 0})

    def test_get_recent_commits_api_filters_invalid_and_falls_back_to_git_log(self):
        api_json = json.dumps([{"sha": "abcdef123456"}, {"no_sha": True}, "bad"])
        with patch.object(gstatus, "get_repo_info", return_value=("octo", "repo")):
            with patch.object(gstatus, "run_command", return_value=api_json):
                commits = gstatus.get_recent_commits("main", limit=2)
        self.assertEqual(commits, [{"sha": "abcdef123456"}])

        git_log = "1234567890abcdef|Ada|2026-12-27 10:00:00 +0000|feat: handle a|b pipe"
        with patch.object(gstatus, "get_repo_info", return_value=("octo", "repo")):
            with patch.object(gstatus, "run_command", side_effect=["{bad-json", git_log]):
                fallback = gstatus.get_recent_commits("main", limit=1)
        self.assertEqual(len(fallback), 1)
        self.assertEqual(fallback[0]["sha"], "12345678")
        self.assertEqual(fallback[0]["commit"]["message"], "feat: handle a|b pipe")

    def test_format_commit_edge_cases(self):
        commit = {
            "sha": "1234567890",
            "author": {"name": "Ada"},
            "commit": {
                "author": {"date": "2026-12-27T08:15:00Z"},
                "message": "First line\nSecond line",
            },
        }
        self.assertEqual(gstatus.format_commit(commit), "  12345678 Ada 12/27 08:15 First line")

        fallback_commit = {
            "commit": {
                "author": {"name": "Bob", "date": "not-a-date-extra"},
                "message": "msg",
            }
        }
        self.assertEqual(
            gstatus.format_commit(fallback_commit),
            "  unknown Bob not-a-date msg",
        )

    def test_get_file_changes_parses_status_lines(self):
        diff_output = "A\tnew.py\nM\tmod.py\nD\told.py"
        with patch.object(gstatus, "run_command", side_effect=["feat/x", diff_output]):
            changes = gstatus.get_file_changes()
        self.assertEqual(
            changes,
            {"added": ["new.py"], "modified": ["mod.py"], "deleted": ["old.py"]},
        )
        with patch.object(gstatus, "run_command", return_value=None):
            self.assertEqual(
                gstatus.get_file_changes(),
                {"added": [], "modified": [], "deleted": []},
            )


if __name__ == "__main__":
    unittest.main()
