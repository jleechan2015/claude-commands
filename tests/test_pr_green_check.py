"""Offline unit tests for .claude/hooks/pr-green-check.py."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HOOK_PATH = Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "pr-green-check.py"


def _load_hook():
    spec = importlib.util.spec_from_file_location("pr_green_check_hook", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _proc(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


class TestPrGreenCheckGitContext(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_hook()

    def test_https_remote_and_pr_branch_pattern(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[
                _proc("https://github.com/acme/widget.git\n"),
                _proc("feat/pr-74/refine\n"),
            ],
        ):
            self.assertEqual(
                self.mod.get_git_context(),
                ("acme", "widget", "74", "feat/pr-74/refine"),
            )

    def test_https_remote_trailing_slash_and_digit_fallback(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[
                _proc("https://github.com/acme/widget/\n"),
                _proc("fix/auton-poller-131\n"),
            ],
        ):
            self.assertEqual(
                self.mod.get_git_context(),
                ("acme", "widget", "131", "fix/auton-poller-131"),
            )

    def test_ssh_remote_parsing(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[
                _proc("git@github.com:org-name/repo-name.git\n"),
                _proc("session/ao-670\n"),
            ],
        ):
            self.assertEqual(
                self.mod.get_git_context(),
                ("org-name", "repo-name", "670", "session/ao-670"),
            )

    def test_empty_remote_returns_all_none(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[_proc(""), _proc("")],
        ):
            self.assertEqual(self.mod.get_git_context(), (None, None, None, None))

    def test_short_remote_returns_all_none(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[_proc("just-a-string\n")],
        ):
            self.assertEqual(self.mod.get_git_context(), (None, None, None, None))

    def test_empty_branch_returns_owner_and_repo_only(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[
                _proc("https://github.com/acme/widget.git\n"),
                _proc(""),
                _proc(""),
            ],
        ):
            self.assertEqual(self.mod.get_git_context(), ("acme", "widget", None, None))

    def test_no_digits_branch_falls_back_to_gh_api(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[
                _proc("https://github.com/acme/widget.git\n"),
                _proc("fix/no-digits-here\n"),
                _proc("456\n"),
            ],
        ):
            self.assertEqual(
                self.mod.get_git_context(),
                ("acme", "widget", "456", "fix/no-digits-here"),
            )

    def test_no_digits_branch_gh_api_non_digit_returns_none_pr(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[
                _proc("https://github.com/acme/widget.git\n"),
                _proc("fix/no-digits-here\n"),
                _proc("null\n"),
            ],
        ):
            self.assertEqual(
                self.mod.get_git_context(),
                ("acme", "widget", None, "fix/no-digits-here"),
            )

    def test_subprocess_exception_returns_all_none(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=OSError("git missing"),
        ):
            self.assertEqual(self.mod.get_git_context(), (None, None, None, None))


class TestPrGreenCheckHelpers(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_hook()

    def test_pr_belongs_to_branch_exact_and_last_segment(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps({"head": {"ref": "session/wc-18"}})),
        ):
            self.assertTrue(self.mod.pr_belongs_to_branch("o", "r", "18", "session/wc-18"))

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps({"head": {"ref": "wc-18"}})),
        ):
            self.assertTrue(self.mod.pr_belongs_to_branch("o", "r", "18", "session/wc-18"))

    def test_pr_belongs_to_branch_mismatch_and_errors(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps({"head": {"ref": "other-branch"}})),
        ):
            self.assertFalse(self.mod.pr_belongs_to_branch("o", "r", "18", "session/wc-18"))

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc("", returncode=1),
        ):
            self.assertFalse(self.mod.pr_belongs_to_branch("o", "r", "18", "session/wc-18"))

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc("{not-json"),
        ):
            self.assertFalse(self.mod.pr_belongs_to_branch("o", "r", "18", "session/wc-18"))

    def test_get_pr_state_via_rest(self) -> None:
        payload = {"state": "open", "number": 42}
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps(payload)),
        ):
            self.assertEqual(self.mod.get_pr_state_via_rest("o", "r", "42"), payload)

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc("", returncode=1),
        ):
            self.assertEqual(self.mod.get_pr_state_via_rest("o", "r", "42"), {})

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=RuntimeError("boom"),
        ):
            self.assertEqual(self.mod.get_pr_state_via_rest("o", "r", "42"), {})

    def test_get_cr_review_decision_picks_latest_bot_review(self) -> None:
        reviews = [
            {"user": {"login": "coderabbitai[bot]"}, "state": "CHANGES_REQUESTED"},
            {"user": {"login": "alice"}, "state": "COMMENTED"},
            {"user": {"login": "coderabbitai[bot]"}, "state": "APPROVED"},
        ]
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps(reviews)),
        ):
            self.assertEqual(self.mod.get_cr_review_decision_via_rest("o", "r", "42"), "APPROVED")

    def test_get_cr_review_decision_edge_cases(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps([{"user": {"login": "alice"}, "state": "APPROVED"}])),
        ):
            self.assertEqual(self.mod.get_cr_review_decision_via_rest("o", "r", "42"), "none")

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc("[]"),
        ):
            self.assertEqual(self.mod.get_cr_review_decision_via_rest("o", "r", "42"), "none")

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc("", returncode=1),
        ):
            self.assertEqual(self.mod.get_cr_review_decision_via_rest("o", "r", "42"), "none")

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc("not-json"),
        ):
            self.assertEqual(self.mod.get_cr_review_decision_via_rest("o", "r", "42"), "none")

    def test_state_persistence_and_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "state.json"
            self.assertEqual(self.mod.read_state(fp), {})

            fp.write_text("{corrupt")
            self.assertEqual(self.mod.read_state(fp), {})

            data = {"pr_state": "OPEN", "backoff_multiplier": 4.0}
            self.mod.write_state(fp, data)
            self.assertEqual(self.mod.read_state(fp), data)

            # Writing to a directory path must fail silently
            self.mod.write_state(Path(tmp), data)

    def test_jitter_and_exponential_backoff_bounds(self) -> None:
        with mock.patch.object(self.mod.random, "uniform", return_value=0.0):
            delay, next_mult = self.mod.exponential_backoff({})
            self.assertEqual(delay, self.mod.INITIAL_DELAY_SEC)
            self.assertEqual(next_mult, 2.0)

            capped_delay, capped_mult = self.mod.exponential_backoff({"backoff_multiplier": 100.0})
            self.assertEqual(capped_delay, self.mod.MAX_DELAY_SEC)
            self.assertEqual(capped_mult, 32.0)

        with mock.patch.object(self.mod.random, "uniform", return_value=15.0):
            self.assertEqual(self.mod.jitter(100.0), 115.0)


class TestPrGreenCheckMain(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_hook()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmpdir.name)
        self.mod.STATE_DIR = self.state_dir

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_main_skips_when_no_pr_context(self) -> None:
        with mock.patch.object(self.mod, "get_git_context", return_value=(None, None, None, None)):
            with self.assertRaises(SystemExit) as ctx:
                self.mod.main()
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(list(self.state_dir.iterdir()), [])

    def test_main_skips_when_pr_belongs_to_other_branch(self) -> None:
        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("o", "r", "18", "wc-18")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=False),
        ):
            with self.assertRaises(SystemExit) as ctx:
                self.mod.main()
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(list(self.state_dir.iterdir()), [])

    def test_main_404_treated_as_closed_resets_backoff(self) -> None:
        fp = self.mod.state_file("o", "r", "42")
        self.mod.write_state(fp, {"pr_state": "OPEN", "backoff_multiplier": 8.0})

        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("o", "r", "42", "pr-42")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=True),
            mock.patch.object(self.mod, "get_pr_state_via_rest", return_value={}),
        ):
            with self.assertRaises(SystemExit) as ctx:
                self.mod.main()

        self.assertEqual(ctx.exception.code, 0)
        state = self.mod.read_state(fp)
        self.assertEqual(state["pr_state"], "CLOSED")
        self.assertEqual(state["backoff_multiplier"], 1.0)

    def test_main_cr_state_transition_resets_backoff(self) -> None:
        fp = self.mod.state_file("o", "r", "42")
        self.mod.write_state(
            fp,
            {"pr_state": "OPEN", "cr_review_state": "none", "backoff_multiplier": 8.0, "last_check_at": 1000},
        )

        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("o", "r", "42", "pr-42")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=True),
            mock.patch.object(self.mod, "get_pr_state_via_rest", return_value={"state": "open"}),
            mock.patch.object(self.mod, "get_cr_review_decision_via_rest", return_value="APPROVED"),
        ):
            with self.assertRaises(SystemExit) as ctx:
                self.mod.main()

        self.assertEqual(ctx.exception.code, 0)
        state = self.mod.read_state(fp)
        self.assertEqual(state["cr_review_state"], "APPROVED")
        self.assertEqual(state["backoff_multiplier"], 1.0)
        self.assertEqual(state["last_check_at"], 0)

    def test_main_within_backoff_writes_skip_flag(self) -> None:
        fp = self.mod.state_file("o", "r", "42")
        self.mod.write_state(
            fp,
            {"pr_state": "OPEN", "cr_review_state": "none", "backoff_multiplier": 1.0, "last_check_at": 1000.0},
        )

        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("o", "r", "42", "pr-42")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=True),
            mock.patch.object(self.mod, "get_pr_state_via_rest", return_value={"state": "open"}),
            mock.patch.object(self.mod, "get_cr_review_decision_via_rest", return_value="none"),
            mock.patch.object(self.mod.time, "time", return_value=1010.0),
            mock.patch.object(self.mod.random, "uniform", return_value=0.0),
        ):
            with self.assertRaises(SystemExit) as ctx:
                self.mod.main()

        self.assertEqual(ctx.exception.code, 0)
        skip_flag = self.state_dir / ".skip_o_r_42"
        self.assertTrue(skip_flag.exists())
        payload = json.loads(skip_flag.read_text())
        self.assertEqual(payload["pr_num"], "42")
        self.assertEqual(payload["until"], 1070.0)
        self.assertEqual(payload["reason"], "backoff 60s")

    def test_main_after_backoff_updates_state_without_skip_flag(self) -> None:
        fp = self.mod.state_file("o", "r", "42")
        self.mod.write_state(
            fp,
            {"pr_state": "OPEN", "cr_review_state": "none", "backoff_multiplier": 2.0, "last_check_at": 1000.0},
        )

        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("o", "r", "42", "pr-42")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=True),
            mock.patch.object(self.mod, "get_pr_state_via_rest", return_value={"state": "open"}),
            mock.patch.object(self.mod, "get_cr_review_decision_via_rest", return_value="none"),
            mock.patch.object(self.mod.time, "time", return_value=2000.0),
            mock.patch.object(self.mod.random, "uniform", return_value=0.0),
        ):
            with self.assertRaises(SystemExit) as ctx:
                self.mod.main()

        self.assertEqual(ctx.exception.code, 0)
        self.assertFalse((self.state_dir / ".skip_o_r_42").exists())
        state = self.mod.read_state(fp)
        self.assertEqual(state["last_check_at"], 2000.0)
        self.assertEqual(state["backoff_multiplier"], 4.0)


if __name__ == "__main__":
    unittest.main()
