"""Offline stdlib unit tests for scan_thread_for_token.py."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = (
    REPO_ROOT
    / "hermes"
    / "skills"
    / "devops"
    / "slack-thread-token-watch"
    / "scripts"
    / "scan_thread_for_token.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("scan_thread_for_token", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


mod = _load_module()


class TestIsHumanRow(unittest.TestCase):
    def test_human_user_returns_true(self):
        self.assertTrue(mod.is_human_row({"user": "U0123ABC", "text": "ok"}))

    def test_empty_bot_id_with_human_user_returns_true(self):
        self.assertTrue(mod.is_human_row({"user": "U0123ABC", "bot_id": ""}))

    def test_bot_id_present_returns_false_even_for_u_user(self):
        self.assertFalse(mod.is_human_row({"user": "U0123ABC", "bot_id": "B999"}))

    def test_missing_user_returns_false(self):
        self.assertFalse(mod.is_human_row({"text": "hello"}))

    def test_non_u_user_prefix_returns_false(self):
        self.assertFalse(mod.is_human_row({"user": "B12345"}))
        self.assertFalse(mod.is_human_row({"user": "W12345"}))

    def test_empty_dict_returns_false(self):
        self.assertFalse(mod.is_human_row({}))


class TestStripCodeBlocks(unittest.TestCase):
    def test_strips_fenced_multiline_block(self):
        body = "before\n```\nWORKTREE_APPROVED\nline2\n```\nafter"
        self.assertEqual(mod.strip_code_blocks(body), "before\n\nafter")

    def test_strips_inline_code(self):
        body = "Example: `WORKTREE_APPROVED` is the token"
        self.assertEqual(mod.strip_code_blocks(body), "Example:  is the token")

    def test_strips_multiple_fenced_and_inline_blocks(self):
        body = "a `x` b ```tok1``` c `y` d ```\ntok2\n``` e"
        self.assertEqual(mod.strip_code_blocks(body), "a  b  c  d  e")

    def test_preserves_plain_text_and_empty_string(self):
        self.assertEqual(mod.strip_code_blocks(""), "")
        self.assertEqual(mod.strip_code_blocks("plain text"), "plain text")

    def test_unmatched_single_backtick_preserved(self):
        body = "keep `unclosed WORKTREE_APPROVED"
        self.assertEqual(mod.strip_code_blocks(body), body)


class TestScan(unittest.TestCase):
    def test_empty_messages(self):
        report = mod.scan([], "APPROVE", "100.0")
        self.assertFalse(report["matched"])
        self.assertIsNone(report["matched_at"])
        self.assertIsNone(report["matched_user"])
        self.assertIsNone(report["matched_text"])
        self.assertEqual(report["scanned_count"], 0)
        self.assertEqual(report["skipped_bot"], 0)
        self.assertEqual(report["skipped_pre_start"], 0)
        self.assertEqual(report["skipped_code_block"], 0)
        self.assertEqual(report["rows"], [])

    def test_sorts_ascending_and_returns_first_match(self):
        messages = [
            {"ts": "200.5", "user": "U2", "text": "APPROVE second"},
            {"ts": "150.1", "user": "U1", "text": "APPROVE first"},
            {"ts": "120.0", "user": "U3", "text": "unrelated"},
        ]
        report = mod.scan(messages, "APPROVE", "100.0")
        self.assertTrue(report["matched"])
        self.assertEqual(report["matched_at"], "150.1")
        self.assertEqual(report["matched_user"], "U1")
        self.assertEqual(report["matched_text"], "APPROVE first")
        # Stops on first match, so the 200.5 row is not scanned.
        self.assertEqual(report["scanned_count"], 2)
        self.assertEqual(
            [r["match_status"] for r in report["rows"]],
            ["no-match", "MATCH"],
        )

    def test_start_ts_boundary_is_inclusive(self):
        messages = [{"ts": "100.0", "user": "U1", "text": "APPROVE"}]
        report = mod.scan(messages, "APPROVE", "100.0")
        self.assertTrue(report["matched"])
        self.assertEqual(report["skipped_pre_start"], 0)

    def test_filters_bot_pre_start_and_code_blocks(self):
        messages = [
            {"ts": "110.0", "user": "U1", "bot_id": "B1", "text": "APPROVE"},
            {"ts": "99.9", "user": "U2", "text": "APPROVE"},
            {"ts": "120.0", "user": "U3", "text": "```APPROVE```"},
            {"ts": "121.0", "user": "U4", "text": "quote `APPROVE` only"},
            {"ts": "122.0", "user": "U5", "text": "approve lowercase"},
        ]
        report = mod.scan(messages, "APPROVE", "100.0")
        self.assertFalse(report["matched"])
        self.assertEqual(report["scanned_count"], 5)
        self.assertEqual(report["skipped_bot"], 1)
        self.assertEqual(report["skipped_pre_start"], 1)
        self.assertEqual(report["skipped_code_block"], 2)
        self.assertEqual(
            [r["match_status"] for r in report["rows"]],
            [
                "skipped:pre-start",
                "skipped:bot",
                "skipped:in-code-block",
                "skipped:in-code-block",
                "no-match",
            ],
        )

    def test_matches_when_token_also_appears_outside_code_block(self):
        messages = [
            {"ts": "105.0", "user": "U1", "text": "`APPROVE` confirmed: APPROVE"}
        ]
        report = mod.scan(messages, "APPROVE", "100.0")
        self.assertTrue(report["matched"])
        self.assertEqual(report["skipped_code_block"], 0)

    def test_handles_none_text_and_truncates_text_head(self):
        long_text = "x" * 150
        messages = [
            {"ts": "101.0", "user": "U1", "text": None},
            {"ts": "102.0", "user": "U2", "text": long_text},
        ]
        report = mod.scan(messages, "APPROVE", "100.0")
        self.assertEqual(report["rows"][0]["text_head"], "")
        self.assertEqual(len(report["rows"][1]["text_head"]), 120)
        self.assertFalse(report["rows"][0]["is_bot"])


class TestFetchReplies(unittest.TestCase):
    def test_missing_or_blank_token_raises(self):
        for val in ("", "   "):
            with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": val}, clear=False):
                with self.assertRaises(RuntimeError) as ctx:
                    mod.fetch_replies("C1", "100.0", 20)
                self.assertIn("SLACK_USER_TOKEN", str(ctx.exception))

    def test_successful_fetch_returns_messages(self):
        fake_resp = mock.MagicMock()
        fake_resp.stdout = json.dumps({"ok": True, "messages": [{"ts": "1.0"}]})
        with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": "xoxp-test"}):
            with mock.patch.object(mod.subprocess, "run", return_value=fake_resp) as mrun:
                msgs = mod.fetch_replies("C123", "100.5", 15)
        self.assertEqual(msgs, [{"ts": "1.0"}])
        fake_resp.raise_for_status.assert_called_once()
        cmd = mrun.call_args[0][0]
        self.assertEqual(cmd[0], "curl")
        self.assertIn("Authorization: Bearer xoxp-test", cmd)
        self.assertIn("channel=C123&ts=100.5&limit=15", cmd[-1])

    def test_ok_true_without_messages_returns_empty_list(self):
        fake_resp = mock.MagicMock()
        fake_resp.stdout = json.dumps({"ok": True})
        with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": "xoxp-test"}):
            with mock.patch.object(mod.subprocess, "run", return_value=fake_resp):
                self.assertEqual(mod.fetch_replies("C1", "100.0", 5), [])

    def test_api_error_raises_runtime_error(self):
        fake_resp = mock.MagicMock()
        fake_resp.stdout = json.dumps({"ok": False, "error": "channel_not_found"})
        with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": "xoxp-test"}):
            with mock.patch.object(mod.subprocess, "run", return_value=fake_resp):
                with self.assertRaises(RuntimeError) as ctx:
                    mod.fetch_replies("C1", "100.0", 5)
                self.assertIn("channel_not_found", str(ctx.exception))

    def test_api_error_without_error_field_uses_unknown(self):
        fake_resp = mock.MagicMock()
        fake_resp.stdout = json.dumps({"ok": False})
        with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": "xoxp-test"}):
            with mock.patch.object(mod.subprocess, "run", return_value=fake_resp):
                with self.assertRaises(RuntimeError) as ctx:
                    mod.fetch_replies("C1", "100.0", 5)
                self.assertIn("unknown", str(ctx.exception))

    def test_real_completed_process_lacks_raise_for_status(self):
        proc = subprocess.CompletedProcess(
            args=["curl"], returncode=0, stdout='{"ok": true, "messages": []}', stderr=""
        )
        with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": "xoxp-test"}):
            with mock.patch.object(mod.subprocess, "run", return_value=proc):
                with self.assertRaises(AttributeError):
                    mod.fetch_replies("C1", "100.0", 5)


class TestMain(unittest.TestCase):
    base_argv = [
        "scan_thread_for_token.py",
        "--channel",
        "C123",
        "--thread-ts",
        "100.0",
        "--token",
        "APPROVE",
        "--start-ts",
        "100.0",
    ]

    def test_main_returns_0_on_match(self):
        messages = [{"ts": "101.0", "user": "U1", "text": "APPROVE"}]
        out = io.StringIO()
        with mock.patch.object(sys, "argv", self.base_argv):
            with mock.patch.object(mod, "fetch_replies", return_value=messages):
                with redirect_stdout(out):
                    rc = mod.main()
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["matched"])

    def test_main_returns_1_on_no_match(self):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", self.base_argv):
            with mock.patch.object(mod, "fetch_replies", return_value=[]):
                with redirect_stdout(out):
                    rc = mod.main()
        self.assertEqual(rc, 1)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["matched"])

    def test_main_returns_2_and_stderr_on_error(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", self.base_argv):
            with mock.patch.object(mod, "fetch_replies", side_effect=RuntimeError("boom")):
                with redirect_stdout(out), redirect_stderr(err):
                    rc = mod.main()
        self.assertEqual(rc, 2)
        self.assertIn("ERROR fetching replies: boom", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_main_returns_2_and_json_on_error_with_json_flag(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", self.base_argv + ["--json"]):
            with mock.patch.object(mod, "fetch_replies", side_effect=RuntimeError("boom")):
                with redirect_stdout(out), redirect_stderr(err):
                    rc = mod.main()
        self.assertEqual(rc, 2)
        self.assertEqual(err.getvalue(), "")
        payload = json.loads(out.getvalue())
        self.assertEqual(payload, {"ok": False, "error": "boom"})


if __name__ == "__main__":
    unittest.main()
