"""Offline unit tests for hermes/skills/devops/slack-thread-token-watch/scripts/scan_thread_for_token.py."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT_PATH = (
    Path(__file__).resolve().parent.parent
    / "hermes"
    / "skills"
    / "devops"
    / "slack-thread-token-watch"
    / "scripts"
    / "scan_thread_for_token.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("scan_thread_for_token", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["scan_thread_for_token"] = module
    spec.loader.exec_module(module)
    return module


mod = _load_module()


class IsHumanRowTests(unittest.TestCase):
    def test_human_user_without_bot_id(self):
        self.assertTrue(mod.is_human_row({"user": "U0123ABC"}))

    def test_bot_id_overrides_user_prefix(self):
        self.assertFalse(mod.is_human_row({"user": "U0123ABC", "bot_id": "B999"}))

    def test_missing_or_empty_user_rejected(self):
        self.assertFalse(mod.is_human_row({}))
        self.assertFalse(mod.is_human_row({"user": ""}))

    def test_non_u_user_prefix_rejected(self):
        self.assertFalse(mod.is_human_row({"user": "W0123ABC"}))
        self.assertFalse(mod.is_human_row({"user": "B0123ABC"}))


class StripCodeBlocksTests(unittest.TestCase):
    def test_removes_inline_code(self):
        self.assertEqual(mod.strip_code_blocks("say `WORKTREE_APPROVED` ok"), "say  ok")

    def test_removes_multiline_fenced_code(self):
        body = "before\n```\nline1\nWORKTREE_APPROVED\n```\nafter"
        self.assertEqual(mod.strip_code_blocks(body), "before\n\nafter")

    def test_removes_mixed_fenced_and_inline_blocks(self):
        body = "A `t1` B ```\nt2\n``` C `t3` D"
        self.assertEqual(mod.strip_code_blocks(body), "A  B  C  D")

    def test_plain_text_and_empty_string_unchanged(self):
        self.assertEqual(mod.strip_code_blocks("WORKTREE_APPROVED"), "WORKTREE_APPROVED")
        self.assertEqual(mod.strip_code_blocks(""), "")


class ScanTests(unittest.TestCase):
    def test_empty_messages(self):
        report = mod.scan([], "TOKEN", "100.0")
        self.assertFalse(report["matched"])
        self.assertIsNone(report["matched_at"])
        self.assertEqual(report["scanned_count"], 0)
        self.assertEqual(report["rows"], [])

    def test_sorts_by_ts_and_stops_at_first_match(self):
        messages = [
            {"ts": "200.0", "user": "U2", "text": "TOKEN second"},
            {"ts": "150.0", "user": "U1", "text": "TOKEN first"},
            {"ts": "110.0", "user": "U0", "text": "nothing"},
        ]
        report = mod.scan(messages, "TOKEN", "100.0")
        self.assertTrue(report["matched"])
        self.assertEqual(report["matched_at"], "150.0")
        self.assertEqual(report["matched_user"], "U1")
        self.assertEqual(report["matched_text"], "TOKEN first")
        self.assertEqual(report["scanned_count"], 2)
        self.assertEqual(
            [r["match_status"] for r in report["rows"]],
            ["no-match", "MATCH"],
        )

    def test_skips_bot_pre_start_and_code_block_then_matches_exact_start_ts(self):
        messages = [
            {"ts": "90.0", "user": "U1", "text": "TOKEN"},
            {"ts": "100.0", "user": "U1", "bot_id": "B1", "text": "TOKEN"},
            {"ts": "100.0", "user": "W1", "text": "TOKEN"},
            {"ts": "100.0", "user": "U1", "text": "please type `TOKEN`"},
            {"ts": "100.0", "user": "U2", "text": "```\nTOKEN\n```"},
            {"ts": "100.0", "user": "U3", "text": "TOKEN"},
        ]
        report = mod.scan(messages, "TOKEN", "100.0")
        self.assertTrue(report["matched"])
        self.assertEqual(report["matched_user"], "U3")
        self.assertEqual(report["skipped_pre_start"], 1)
        self.assertEqual(report["skipped_bot"], 2)
        self.assertEqual(report["skipped_code_block"], 2)
        self.assertEqual(report["scanned_count"], 6)

    def test_matches_when_token_appears_outside_and_inside_code_block(self):
        text = "example `TOKEN` confirmed: TOKEN"
        report = mod.scan([{"ts": "10.0", "user": "U1", "text": text}], "TOKEN", "10.0")
        self.assertTrue(report["matched"])
        self.assertEqual(report["skipped_code_block"], 0)
        self.assertEqual(report["matched_text"], text)

    def test_case_sensitive_and_handles_none_fields(self):
        messages = [
            {"ts": "10.0", "user": "U1", "bot_id": None, "text": None},
            {"ts": "11.0", "user": "U1", "text": "token"},
        ]
        report = mod.scan(messages, "TOKEN", "10.0")
        self.assertFalse(report["matched"])
        self.assertEqual(
            [r["match_status"] for r in report["rows"]],
            ["no-match", "no-match"],
        )

    def test_truncates_text_head_to_120_chars(self):
        long_text = "x" * 130 + " TOKEN"
        report = mod.scan([{"ts": "10.0", "user": "U1", "text": long_text}], "TOKEN", "10.0")
        self.assertTrue(report["matched"])
        self.assertEqual(len(report["rows"][0]["text_head"]), 120)
        self.assertEqual(report["matched_text"], long_text)


class FetchRepliesTests(unittest.TestCase):
    def test_empty_token_raises_runtime_error(self):
        with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": "   "}, clear=False):
            with self.assertRaises(RuntimeError) as ctx:
                mod.fetch_replies("C1", "10.0", 20)
        self.assertIn("SLACK_USER_TOKEN", str(ctx.exception))

    def test_slack_api_error_raises_runtime_error(self):
        fake_proc = mock.Mock()
        fake_proc.stdout = json.dumps({"ok": False, "error": "channel_not_found"})
        with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": "xoxp-test"}, clear=False):
            with mock.patch.object(mod.subprocess, "run", return_value=fake_proc):
                with self.assertRaises(RuntimeError) as ctx:
                    mod.fetch_replies("C1", "10.0", 20)
        self.assertIn("channel_not_found", str(ctx.exception))

    def test_returns_messages_and_defaults_missing_key(self):
        fake_proc = mock.Mock()
        fake_proc.stdout = json.dumps({"ok": True, "messages": [{"ts": "1.0"}]})
        with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": "xoxp-test"}, clear=False):
            with mock.patch.object(mod.subprocess, "run", return_value=fake_proc) as run_mock:
                msgs = mod.fetch_replies("C1", "10.0", 5)
        self.assertEqual(msgs, [{"ts": "1.0"}])
        called_cmd = run_mock.call_args.args[0]
        self.assertIn("channel=C1&ts=10.0&limit=5", called_cmd[-1])

        fake_proc.stdout = json.dumps({"ok": True})
        with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": "xoxp-test"}, clear=False):
            with mock.patch.object(mod.subprocess, "run", return_value=fake_proc):
                self.assertEqual(mod.fetch_replies("C1", "10.0", 5), [])


class MainTests(unittest.TestCase):
    def _run_main(self, argv):
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["scan_thread_for_token.py", *argv]):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = mod.main()
        return rc, stdout_buf.getvalue(), stderr_buf.getvalue()

    def test_main_returns_0_on_match(self):
        messages = [{"ts": "105.0", "user": "U1", "text": "WORKTREE_APPROVED"}]
        with mock.patch.object(mod, "fetch_replies", return_value=messages):
            rc, out, err = self._run_main(
                ["--channel", "C1", "--thread-ts", "100.0", "--token", "WORKTREE_APPROVED", "--start-ts", "100.0"]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["matched"])

    def test_main_returns_1_when_no_match(self):
        messages = [{"ts": "105.0", "user": "U1", "text": "no token here"}]
        with mock.patch.object(mod, "fetch_replies", return_value=messages):
            rc, out, err = self._run_main(
                ["--channel", "C1", "--thread-ts", "100.0", "--token", "WORKTREE_APPROVED", "--start-ts", "100.0"]
            )
        self.assertEqual(rc, 1)
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["matched"])

    def test_main_returns_2_on_fetch_error_plain_and_json(self):
        with mock.patch.object(mod, "fetch_replies", side_effect=RuntimeError("boom")):
            rc, out, err = self._run_main(
                ["--channel", "C1", "--thread-ts", "100.0", "--token", "TOK", "--start-ts", "100.0"]
            )
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("ERROR fetching replies: boom", err)

        with mock.patch.object(mod, "fetch_replies", side_effect=RuntimeError("boom")):
            rc, out, err = self._run_main(
                ["--channel", "C1", "--thread-ts", "100.0", "--token", "TOK", "--start-ts", "100.0", "--json"]
            )
        self.assertEqual(rc, 2)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), {"ok": False, "error": "boom"})


if __name__ == "__main__":
    unittest.main()
