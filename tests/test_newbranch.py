"""Offline stdlib unit tests for .claude/commands/newbranch.py."""

import contextlib
import importlib.util
import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parents[1] / ".claude" / "commands" / "newbranch.py"


def _load_newbranch():
    spec = importlib.util.spec_from_file_location("newbranch_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


nb = _load_newbranch()


def _capture(fn, *args, **kwargs):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        result = fn(*args, **kwargs)
    return result, buf.getvalue()


class TestRunCommand(unittest.TestCase):
    def test_list_command_strips_output(self):
        completed = subprocess.CompletedProcess(
            args=["git", "status"], returncode=0, stdout=" ok \n", stderr=" err \n"
        )
        with mock.patch.object(nb.subprocess, "run", return_value=completed) as m_run:
            out, err, rc = nb.run_command(["git", "status"])
        self.assertEqual((out, err, rc), ("ok", "err", 0))
        m_run.assert_called_once_with(
            ["git", "status"], shell=False, capture_output=True, text=True, check=True
        )

    def test_string_command_is_split(self):
        completed = subprocess.CompletedProcess(
            args=["echo", "hi"], returncode=0, stdout="hi", stderr=""
        )
        with mock.patch.object(nb.subprocess, "run", return_value=completed) as m_run:
            out, err, rc = nb.run_command("echo hi", check=False)
        self.assertEqual((out, err, rc), ("hi", "", 0))
        self.assertEqual(m_run.call_args.args[0], ["echo", "hi"])
        self.assertFalse(m_run.call_args.kwargs["check"])

    def test_called_process_error_is_returned(self):
        exc = subprocess.CalledProcessError(
            returncode=128, cmd=["git", "fail"], output="out\n", stderr="fatal\n"
        )
        with mock.patch.object(nb.subprocess, "run", side_effect=exc):
            out, err, rc = nb.run_command(["git", "fail"], check=True)
        self.assertEqual((out, err, rc), ("out", "fatal", 128))


class TestGitWorkingTreeHelpers(unittest.TestCase):
    def test_check_uncommitted_changes(self):
        with mock.patch.object(nb, "run_command", return_value=("M foo.py", "", 0)):
            self.assertTrue(nb.check_uncommitted_changes())
        with mock.patch.object(nb, "run_command", return_value=("   \n", "", 0)):
            self.assertFalse(nb.check_uncommitted_changes())

    def test_stash_changes_saved(self):
        with mock.patch.object(
            nb, "run_command", return_value=("Saved working directory", "", 0)
        ):
            (ok, stashed), output = _capture(nb.stash_changes)
        self.assertEqual((ok, stashed), (True, True))
        self.assertIn("Changes stashed temporarily", output)

    def test_stash_changes_no_local_changes(self):
        with mock.patch.object(
            nb, "run_command", return_value=("No local changes to save", "", 0)
        ):
            (ok, stashed), output = _capture(nb.stash_changes)
        self.assertEqual((ok, stashed), (True, False))
        self.assertIn("already clean", output)

    def test_stash_changes_failure(self):
        with mock.patch.object(nb, "run_command", return_value=("", "boom", 1)):
            (ok, stashed), output = _capture(nb.stash_changes)
        self.assertEqual((ok, stashed), (False, False))
        self.assertIn("boom", output)

    def test_pop_stash_success_and_failure(self):
        with mock.patch.object(nb, "run_command", return_value=("Dropped refs", "", 0)):
            ok, output = _capture(nb.pop_stash)
        self.assertTrue(ok)
        self.assertIn("Dropped refs", output)
        self.assertIn("Stashed changes restored", output)

        with mock.patch.object(nb, "run_command", return_value=("", "conflict", 1)):
            ok, output = _capture(nb.pop_stash)
        self.assertFalse(ok)
        self.assertIn("conflict", output)
        self.assertIn("git stash pop", output)

    def test_get_current_branch_success_and_error(self):
        with mock.patch.object(nb, "run_command", return_value=("feature/x \n", "", 0)):
            self.assertEqual(nb.get_current_branch(), "feature/x")

        with mock.patch.object(nb, "run_command", return_value=("", "not a repo", 128)):
            with self.assertRaisesRegex(RuntimeError, "not a repo"):
                nb.get_current_branch()

        with mock.patch.object(nb, "run_command", return_value=("fallback msg", "", 1)):
            with self.assertRaisesRegex(RuntimeError, "fallback msg"):
                nb.get_current_branch()

    def test_fetch_origin_main(self):
        with mock.patch.object(nb, "run_command", return_value=("", "", 0)):
            ok, _ = _capture(nb.fetch_origin_main)
        self.assertTrue(ok)

        with mock.patch.object(nb, "run_command", return_value=("outmsg", "errmsg", 1)):
            ok, output = _capture(nb.fetch_origin_main)
        self.assertFalse(ok)
        self.assertIn("outmsg", output)
        self.assertIn("errmsg", output)


class TestSanitizeAndParse(unittest.TestCase):
    def test_sanitize_branch_name_normal_and_special_chars(self):
        self.assertEqual(nb.sanitize_branch_name("  Feature: Auth / V2! "), "feature-auth-v2")
        self.assertEqual(nb.sanitize_branch_name("--..__My_Branch__..--"), "my_branch")
        self.assertEqual(nb.sanitize_branch_name("Fix-123.4"), "fix-123.4")

    def test_sanitize_branch_name_empty_falls_back_to_timestamp(self):
        with mock.patch.object(nb.time, "time", return_value=1700000000.9):
            self.assertEqual(nb.sanitize_branch_name("!!! ///"), "dev1700000000")
            self.assertEqual(nb.sanitize_branch_name("   "), "dev1700000000")

    def test_parse_branch_request_empty_and_plain(self):
        self.assertEqual(nb.parse_branch_request([]), (None, [], False))
        self.assertEqual(
            nb.parse_branch_request(["my", "new", "feature"]),
            ("my new feature", [], False),
        )

    def test_parse_branch_request_with_trigger_and_tokens(self):
        self.assertEqual(
            nb.parse_branch_request(
                ["feat-login", "bring", "in", "changes", "abc123,", "def456", "and", "ghi789."]
            ),
            ("feat-login", ["abc123", "def456", "ghi789"], True),
        )

    def test_parse_branch_request_case_insensitive_trigger_without_prefix(self):
        self.assertEqual(
            nb.parse_branch_request(["WITH", "COMMITS", "a1b2c3"]),
            ("with commits", ["a1b2c3"], True),
        )

    def test_parse_branch_request_trigger_without_tokens(self):
        self.assertEqual(
            nb.parse_branch_request(["hotfix", "include", "change"]),
            ("hotfix", [], True),
        )


class TestCommitHelpers(unittest.TestCase):
    def test_get_local_commits_parses_and_skips_malformed(self):
        raw = "aaa111\x01fix: first\nmalformed-line\nbbb222\x01feat: a\x01b\n"
        with mock.patch.object(nb, "run_command", return_value=(raw, "", 0)):
            commits = nb.get_local_commits("origin/main")
        self.assertEqual(commits, [("aaa111", "fix: first"), ("bbb222", "feat: a\x01b")])

        with mock.patch.object(nb, "run_command", return_value=("", "err", 1)):
            self.assertEqual(nb.get_local_commits(), [])

    def test_resolve_requested_commits_no_local_commits(self):
        resolved, output = _capture(nb.resolve_requested_commits, ["abc"], [])
        self.assertEqual(resolved, [])
        self.assertIn("No local commits detected", output)

    def test_resolve_requested_commits_empty_tokens_returns_chronological(self):
        # git log returns newest first
        local = [("newest", "third"), ("middle", "second"), ("oldest", "first")]
        resolved, output = _capture(nb.resolve_requested_commits, [], local)
        self.assertEqual(resolved, ["oldest", "middle", "newest"])
        self.assertIn("Including all local commits", output)

    def test_resolve_requested_commits_rev_parse_and_dedup_and_order(self):
        local = [
            ("h3" + "0" * 38, "third"),
            ("h2" + "0" * 38, "second"),
            ("h1" + "0" * 38, "first"),
        ]
        rev_map = {
            "h3": (local[0][0], "", 0),
            "h1": (local[2][0], "", 0),
            "outside": ("9" * 40, "", 0),
        }

        def fake_run(cmd, check=False):
            return rev_map.get(cmd[2], ("", "unknown", 128))

        with mock.patch.object(nb, "run_command", side_effect=fake_run):
            resolved, output = _capture(
                nb.resolve_requested_commits,
                ["h3", "and", "", "outside", "h1", "h3"],
                local,
            )
        # Deduped and sorted oldest-to-newest
        self.assertEqual(resolved, [local[2][0], local[0][0]])
        self.assertIn("not among the local commits", output)

    def test_resolve_requested_commits_subject_match_unique_ambiguous_missing(self):
        local = [
            ("aaa111", "fix auth bug"),
            ("bbb222", "fix cache bug"),
            ("ccc333", "add metrics"),
        ]
        with mock.patch.object(nb, "run_command", return_value=("", "nope", 128)):
            resolved, output = _capture(
                nb.resolve_requested_commits, ["metrics", "fix", "nonexistent"], local
            )
        self.assertEqual(resolved, ["ccc333"])
        self.assertIn("Ambiguous reference 'fix'", output)
        self.assertIn("Could not resolve commit reference 'nonexistent'", output)

    def test_resolve_requested_commits_none_matched(self):
        local = [("aaa111", "fix auth")]
        with mock.patch.object(nb, "run_command", return_value=("", "nope", 128)):
            resolved, output = _capture(nb.resolve_requested_commits, ["missing"], local)
        self.assertEqual(resolved, [])
        self.assertIn("No committed changes selected", output)

    def test_cherry_pick_commits_empty_success_and_failure(self):
        self.assertTrue(nb.cherry_pick_commits([]))

        with mock.patch.object(nb, "run_command", return_value=("", "", 0)) as m_run:
            ok, output = _capture(nb.cherry_pick_commits, ["c1", "c2"])
        self.assertTrue(ok)
        self.assertEqual(m_run.call_count, 2)
        self.assertIn("cherry-picked successfully", output)

        with mock.patch.object(
            nb,
            "run_command",
            side_effect=[("", "", 0), ("out conflict", "err conflict", 1)],
        ):
            ok, output = _capture(nb.cherry_pick_commits, ["c1", "c2", "c3"])
        self.assertFalse(ok)
        self.assertIn("c2", output)
        self.assertIn("git cherry-pick --continue", output)


class TestMainFlow(unittest.TestCase):
    def test_main_uses_timestamp_when_no_args_and_succeeds(self):
        with (
            mock.patch.object(sys, "argv", ["newbranch.py"]),
            mock.patch.object(nb.time, "time", return_value=1700001234),
            mock.patch.object(nb, "get_current_branch", return_value="main"),
            mock.patch.object(nb, "check_uncommitted_changes", return_value=False),
            mock.patch.object(nb, "fetch_origin_main", return_value=True),
            mock.patch.object(nb, "run_command", return_value=("", "", 0)) as m_run,
        ):
            rc, output = _capture(nb.main)
        self.assertEqual(rc, 0)
        self.assertIn("dev1700001234", output)
        self.assertIn("timestamp-based branch name", output)
        self.assertEqual(
            m_run.call_args_list[0].args[0],
            ["git", "checkout", "-b", "dev1700001234", "origin/main", "--no-track"],
        )

    def test_main_returns_1_on_get_current_branch_error(self):
        with (
            mock.patch.object(sys, "argv", ["newbranch.py", "feat"]),
            mock.patch.object(nb, "get_current_branch", side_effect=RuntimeError("bad git")),
        ):
            rc, output = _capture(nb.main)
        self.assertEqual(rc, 1)
        self.assertIn("bad git", output)

    def test_main_returns_1_on_stash_failure(self):
        with (
            mock.patch.object(sys, "argv", ["newbranch.py", "feat"]),
            mock.patch.object(nb, "get_current_branch", return_value="main"),
            mock.patch.object(nb, "check_uncommitted_changes", return_value=True),
            mock.patch.object(nb, "stash_changes", return_value=(False, False)),
        ):
            rc, output = _capture(nb.main)
        self.assertEqual(rc, 1)
        self.assertIn("Failed to stash changes", output)

    def test_main_restores_stash_on_fetch_failure(self):
        with (
            mock.patch.object(sys, "argv", ["newbranch.py", "feat"]),
            mock.patch.object(nb, "get_current_branch", return_value="main"),
            mock.patch.object(nb, "check_uncommitted_changes", return_value=True),
            mock.patch.object(nb, "stash_changes", return_value=(True, True)),
            mock.patch.object(nb, "fetch_origin_main", return_value=False),
            mock.patch.object(nb, "pop_stash", return_value=True) as m_pop,
        ):
            rc, output = _capture(nb.main)
        self.assertEqual(rc, 1)
        m_pop.assert_called_once()
        self.assertIn("Restoring stashed changes after fetch failure", output)

    def test_main_restores_stash_on_checkout_failure(self):
        with (
            mock.patch.object(sys, "argv", ["newbranch.py", "feat"]),
            mock.patch.object(nb, "get_current_branch", return_value="main"),
            mock.patch.object(nb, "check_uncommitted_changes", return_value=True),
            mock.patch.object(nb, "stash_changes", return_value=(True, True)),
            mock.patch.object(nb, "fetch_origin_main", return_value=True),
            mock.patch.object(nb, "run_command", return_value=("out", "branch exists", 128)),
            mock.patch.object(nb, "pop_stash", return_value=True) as m_pop,
        ):
            rc, output = _capture(nb.main)
        self.assertEqual(rc, 1)
        m_pop.assert_called_once()
        self.assertIn("branch exists", output)

    def test_main_restores_stash_on_cherry_pick_failure(self):
        with (
            mock.patch.object(
                sys, "argv", ["newbranch.py", "feat", "bring", "in", "changes", "abc"]
            ),
            mock.patch.object(nb, "get_current_branch", return_value="main"),
            mock.patch.object(nb, "get_local_commits", return_value=[("abc123", "feat")]),
            mock.patch.object(nb, "check_uncommitted_changes", return_value=True),
            mock.patch.object(nb, "stash_changes", return_value=(True, True)),
            mock.patch.object(nb, "fetch_origin_main", return_value=True),
            mock.patch.object(nb, "run_command", return_value=("", "", 0)),
            mock.patch.object(nb, "resolve_requested_commits", return_value=["abc123"]),
            mock.patch.object(nb, "cherry_pick_commits", return_value=False),
            mock.patch.object(nb, "pop_stash", return_value=True) as m_pop,
        ):
            rc, output = _capture(nb.main)
        self.assertEqual(rc, 1)
        m_pop.assert_called_once()
        self.assertIn("after cherry-pick failure", output)

    def test_main_push_failure_is_non_fatal_warning(self):
        with (
            mock.patch.object(
                sys, "argv", ["newbranch.py", "feat", "with", "commits", "abc"]
            ),
            mock.patch.object(nb, "get_current_branch", return_value="main"),
            mock.patch.object(nb, "get_local_commits", return_value=[("abc123", "feat")]),
            mock.patch.object(nb, "check_uncommitted_changes", return_value=True),
            mock.patch.object(nb, "stash_changes", return_value=(True, True)),
            mock.patch.object(nb, "fetch_origin_main", return_value=True),
            mock.patch.object(
                nb,
                "run_command",
                side_effect=[("", "", 0), ("", "push denied", 1)],
            ),
            mock.patch.object(nb, "resolve_requested_commits", return_value=["abc123"]),
            mock.patch.object(nb, "cherry_pick_commits", return_value=True),
            mock.patch.object(nb, "pop_stash", return_value=True) as m_pop,
        ):
            rc, output = _capture(nb.main)
        self.assertEqual(rc, 0)
        m_pop.assert_called_once()
        self.assertIn("Failed to set upstream tracking", output)
        self.assertIn("push denied", output)
        self.assertIn("includes requested commits plus uncommitted work", output)


if __name__ == "__main__":
    unittest.main()
