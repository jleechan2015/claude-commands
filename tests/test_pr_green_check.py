"""Offline stdlib unit tests for .claude/hooks/pr-green-check.py."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HOOK_PATH = Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "pr-green-check.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("pr_green_check", HOOK_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _proc(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


class TestPrGreenCheck(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_module()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmpdir.name)
        self._state_patcher = mock.patch.object(self.mod, "STATE_DIR", self.state_dir)
        self._state_patcher.start()

    def tearDown(self) -> None:
        self._state_patcher.stop()
        self.tmpdir.cleanup()

    def test_get_git_context_https_and_pr_prefix(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[
                _proc("https://github.com/acme/widget.git\n"),
                _proc("feat/pr-123/fix\n"),
            ],
        ):
            self.assertEqual(
                self.mod.get_git_context(),
                ("acme", "widget", "123", "feat/pr-123/fix"),
            )

    def test_get_git_context_ssh_and_numeric_fallback(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[
                _proc("git@github.com:acme/widget.git\n"),
                _proc("session/wc-42\n"),
            ],
        ):
            self.assertEqual(
                self.mod.get_git_context(),
                ("acme", "widget", "42", "session/wc-42"),
            )

    def test_get_git_context_rest_api_fallback(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[
                _proc("https://github.com/acme/widget\n"),
                _proc("fix/no-digits-here\n"),
                _proc("789\n"),
            ],
        ):
            self.assertEqual(
                self.mod.get_git_context(),
                ("acme", "widget", "789", "fix/no-digits-here"),
            )

    def test_get_git_context_missing_remote_or_branch(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            side_effect=[_proc(""), _proc("")],
        ):
            self.assertEqual(self.mod.get_git_context(), (None, None, None, None))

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

    def test_pr_belongs_to_branch_exact_segment_and_mismatch(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps({"head": {"ref": "session/wc-18"}})),
        ):
            self.assertTrue(self.mod.pr_belongs_to_branch("acme", "widget", "18", "session/wc-18"))

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps({"head": {"ref": "wc-18"}})),
        ):
            self.assertTrue(self.mod.pr_belongs_to_branch("acme", "widget", "18", "session/wc-18"))

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps({"head": {"ref": "other-branch"}})),
        ):
            self.assertFalse(self.mod.pr_belongs_to_branch("acme", "widget", "18", "session/wc-18"))

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc("", returncode=1),
        ):
            self.assertFalse(self.mod.pr_belongs_to_branch("acme", "widget", "18", "session/wc-18"))

    def test_get_pr_state_via_rest(self) -> None:
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps({"state": "open", "number": 10})),
        ):
            self.assertEqual(
                self.mod.get_pr_state_via_rest("acme", "widget", "10"),
                {"state": "open", "number": 10},
            )

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc("", returncode=1),
        ):
            self.assertEqual(self.mod.get_pr_state_via_rest("acme", "widget", "10"), {})

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc("{not-json"),
        ):
            self.assertEqual(self.mod.get_pr_state_via_rest("acme", "widget", "10"), {})

    def test_get_cr_review_decision_via_rest(self) -> None:
        reviews = [
            {"user": {"login": "human"}, "state": "APPROVED"},
            {"user": {"login": "coderabbitai[bot]"}, "state": "CHANGES_REQUESTED"},
            {"user": {"login": "coderabbitai[bot]"}, "state": "APPROVED"},
        ]
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps(reviews)),
        ):
            self.assertEqual(self.mod.get_cr_review_decision_via_rest("acme", "widget", "10"), "APPROVED")

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc(json.dumps([{"user": {"login": "human"}, "state": "APPROVED"}])),
        ):
            self.assertEqual(self.mod.get_cr_review_decision_via_rest("acme", "widget", "10"), "none")

        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=_proc("", returncode=1),
        ):
            self.assertEqual(self.mod.get_cr_review_decision_via_rest("acme", "widget", "10"), "none")

    def test_state_read_write_and_path(self) -> None:
        fp = self.mod.state_file("acme", "widget", "55")
        self.assertEqual(fp, self.state_dir / "acme_widget_55.json")
        self.assertEqual(self.mod.read_state(fp), {})

        payload = {"pr_state": "OPEN", "backoff_multiplier": 2.0}
        self.mod.write_state(fp, payload)
        self.assertEqual(self.mod.read_state(fp), payload)

        fp.write_text("corrupt")
        self.assertEqual(self.mod.read_state(fp), {})

    def test_jitter_and_exponential_backoff_cap(self) -> None:
        with mock.patch.object(self.mod.random, "uniform", return_value=0.0):
            delay, new_mult = self.mod.exponential_backoff({})
            self.assertEqual(delay, 60.0)
            self.assertEqual(new_mult, 2.0)

            delay, new_mult = self.mod.exponential_backoff({"backoff_multiplier": 128.0})
            self.assertEqual(delay, float(self.mod.MAX_DELAY_SEC))
            self.assertEqual(new_mult, 32.0)

        with mock.patch.object(self.mod.random, "uniform", return_value=5.0):
            self.assertEqual(self.mod.jitter(100.0), 105.0)

    def test_main_exits_early_without_pr_or_branch_match(self) -> None:
        with mock.patch.object(self.mod, "get_git_context", return_value=("acme", "widget", None, "main")):
            with self.assertRaises(SystemExit) as cm:
                self.mod.main()
            self.assertEqual(cm.exception.code, 0)

        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("acme", "widget", "18", "wc-18")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=False),
            mock.patch.object(self.mod, "get_pr_state_via_rest") as mock_pr_state,
        ):
            with self.assertRaises(SystemExit) as cm:
                self.mod.main()
            self.assertEqual(cm.exception.code, 0)
            mock_pr_state.assert_not_called()

    def test_main_merged_and_missing_pr_guard(self) -> None:
        fp = self.mod.state_file("acme", "widget", "77")
        self.mod.write_state(fp, {"pr_state": "OPEN", "backoff_multiplier": 8.0})

        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("acme", "widget", "77", "pr-77")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=True),
            mock.patch.object(self.mod, "get_pr_state_via_rest", return_value={"state": "merged"}),
            mock.patch.object(self.mod, "get_cr_review_decision_via_rest") as mock_cr,
        ):
            with self.assertRaises(SystemExit) as cm:
                self.mod.main()
            self.assertEqual(cm.exception.code, 0)
            mock_cr.assert_not_called()

        saved = self.mod.read_state(fp)
        self.assertEqual(saved["pr_state"], "MERGED")
        self.assertEqual(saved["backoff_multiplier"], 1.0)

        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("acme", "widget", "77", "pr-77")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=True),
            mock.patch.object(self.mod, "get_pr_state_via_rest", return_value={}),
        ):
            with self.assertRaises(SystemExit) as cm:
                self.mod.main()
            self.assertEqual(cm.exception.code, 0)
        self.assertEqual(self.mod.read_state(fp)["pr_state"], "CLOSED")

    def test_main_cr_transition_resets_backoff(self) -> None:
        fp = self.mod.state_file("acme", "widget", "88")
        self.mod.write_state(fp, {"pr_state": "OPEN", "cr_review_state": "none", "backoff_multiplier": 8.0, "last_check_at": 1000.0})

        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("acme", "widget", "88", "pr-88")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=True),
            mock.patch.object(self.mod, "get_pr_state_via_rest", return_value={"state": "OPEN"}),
            mock.patch.object(self.mod, "get_cr_review_decision_via_rest", return_value="APPROVED"),
        ):
            with self.assertRaises(SystemExit) as cm:
                self.mod.main()
            self.assertEqual(cm.exception.code, 0)

        saved = self.mod.read_state(fp)
        self.assertEqual(saved["cr_review_state"], "APPROVED")
        self.assertEqual(saved["backoff_multiplier"], 1.0)
        self.assertEqual(saved["last_check_at"], 0)

    def test_main_backoff_writes_skip_flag_and_allows_after_window(self) -> None:
        fp = self.mod.state_file("acme", "widget", "99")
        self.mod.write_state(fp, {"pr_state": "OPEN", "cr_review_state": "none", "backoff_multiplier": 2.0, "last_check_at": 1000.0})

        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("acme", "widget", "99", "pr-99")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=True),
            mock.patch.object(self.mod, "get_pr_state_via_rest", return_value={"state": "OPEN"}),
            mock.patch.object(self.mod, "get_cr_review_decision_via_rest", return_value="none"),
            mock.patch.object(self.mod.random, "uniform", return_value=0.0),
            mock.patch.object(self.mod.time, "time", return_value=1050.0),
        ):
            with self.assertRaises(SystemExit) as cm:
                self.mod.main()
            self.assertEqual(cm.exception.code, 0)

        skip_flag = self.state_dir / ".skip_acme_widget_99"
        self.assertTrue(skip_flag.exists())
        flag_data = json.loads(skip_flag.read_text())
        self.assertEqual(flag_data["pr_num"], "99")
        self.assertEqual(flag_data["until"], 1170.0)

        with (
            mock.patch.object(self.mod, "get_git_context", return_value=("acme", "widget", "99", "pr-99")),
            mock.patch.object(self.mod, "pr_belongs_to_branch", return_value=True),
            mock.patch.object(self.mod, "get_pr_state_via_rest", return_value={"state": "OPEN"}),
            mock.patch.object(self.mod, "get_cr_review_decision_via_rest", return_value="none"),
            mock.patch.object(self.mod.random, "uniform", return_value=0.0),
            mock.patch.object(self.mod.time, "time", return_value=1200.0),
        ):
            with self.assertRaises(SystemExit) as cm:
                self.mod.main()
            self.assertEqual(cm.exception.code, 0)

        saved = self.mod.read_state(fp)
        self.assertEqual(saved["last_check_at"], 1200.0)
        self.assertEqual(saved["backoff_multiplier"], 4.0)


if __name__ == "__main__":
    unittest.main()
