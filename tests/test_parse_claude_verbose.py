"""Offline stdlib unit tests for parse_claude_verbose.py."""

import contextlib
import importlib.util
import io
import json
import pathlib
import sys
import unittest
from unittest import mock


SCRIPT_PATH = (
    pathlib.Path(__file__).resolve().parent.parent
    / "hermes"
    / "skills"
    / "devops"
    / "claude-codex-provider-routing"
    / "scripts"
    / "parse_claude_verbose.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("parse_claude_verbose", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestEmit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def _capture_emit(self, payload):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            done = self.mod.emit(payload)
        return done, buf.getvalue()

    def test_assistant_text_and_thinking_emitted(self):
        payload = {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "text", "text": "  hello world  "},
                    {"type": "thinking", "thinking": "  step by step  "},
                    {"type": "tool_use", "name": "bash"},
                ]
            },
        }
        done, out = self._capture_emit(payload)
        self.assertFalse(done)
        self.assertIn("ASSISTANT_TEXT: 'hello world'", out)
        self.assertIn("THINKING: 'step by step'", out)
        self.assertNotIn("tool_use", out)

    def test_assistant_skips_blank_text_and_thinking(self):
        payload = {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "text", "text": "   \n\t  "},
                    {"type": "thinking", "thinking": ""},
                ]
            },
        }
        done, out = self._capture_emit(payload)
        self.assertFalse(done)
        self.assertEqual(out, "")

    def test_assistant_thinking_truncated_to_160_chars(self):
        long_thinking = "x" * 300
        payload = {
            "type": "assistant",
            "message": {"content": [{"type": "thinking", "thinking": long_thinking}]},
        }
        done, out = self._capture_emit(payload)
        self.assertFalse(done)
        line = out.strip()
        prefix = "THINKING: "
        self.assertTrue(line.startswith(prefix))
        self.assertEqual(len(line) - len(prefix), 160)

    def test_assistant_missing_message_or_content(self):
        done, out = self._capture_emit({"type": "assistant"})
        self.assertFalse(done)
        self.assertEqual(out, "")

    def test_result_emits_metrics_and_returns_true(self):
        payload = {
            "type": "result",
            "total_cost_usd": 0.042,
            "is_error": False,
            "stop_reason": "end_turn",
            "modelUsage": {"claude-sonnet": {"inputTokens": 12}},
            "session_id": "sess-123",
        }
        done, out = self._capture_emit(payload)
        self.assertTrue(done)
        self.assertIn("COST= 0.042 IS_ERROR= False STOP_REASON= end_turn", out)
        self.assertIn('MODEL_USAGE= {"claude-sonnet": {"inputTokens": 12}}', out)
        self.assertIn("SESSION_ID= sess-123", out)

    def test_result_defaults_missing_model_usage(self):
        done, out = self._capture_emit({"type": "result"})
        self.assertTrue(done)
        self.assertIn("COST= None IS_ERROR= None STOP_REASON= None", out)
        self.assertIn("MODEL_USAGE= {}", out)
        self.assertIn("SESSION_ID= None", out)

    def test_unknown_event_type_ignored(self):
        done, out = self._capture_emit({"type": "system", "subtype": "init"})
        self.assertFalse(done)
        self.assertEqual(out, "")


class TestMain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def _run_main(self, raw_stdin):
        buf = io.StringIO()
        exit_code = None
        with mock.patch.object(sys, "stdin", io.StringIO(raw_stdin)):
            with contextlib.redirect_stdout(buf):
                try:
                    self.mod.main()
                except SystemExit as exc:
                    exit_code = exc.code
        return exit_code, buf.getvalue()

    def test_jsonl_stream_stops_at_first_result(self):
        lines = [
            "",
            "\r   \r",
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"content": [{"type": "text", "text": "answer"}]},
                }
            ),
            json.dumps({"type": "result", "total_cost_usd": 0.01, "session_id": "s1"}),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"content": [{"type": "text", "text": "after-result"}]},
                }
            ),
        ]
        exit_code, out = self._run_main("\n".join(lines) + "\n")
        self.assertIsNone(exit_code)
        self.assertIn("ASSISTANT_TEXT: 'answer'", out)
        self.assertIn("SESSION_ID= s1", out)
        self.assertNotIn("after-result", out)

    def test_bracketed_json_array_with_cr_prefix_flat_events(self):
        events = [
            {"type": "system", "subtype": "init"},
            {"type": "result", "total_cost_usd": 0.0, "is_error": False, "session_id": "arr1"},
        ]
        raw = "\r" + json.dumps(events, separators=(",", ":")) + "\n"
        exit_code, out = self._run_main(raw)
        self.assertIsNone(exit_code)
        self.assertIn("SESSION_ID= arr1", out)

    def test_bracketed_array_nested_object_split_quirk(self):
        # Known parser quirk: split("},{") strips one trailing "}" before ",{",
        # and endswith("}") stays True for nested objects ending in "}}".
        events = [
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}},
            {"type": "result", "total_cost_usd": 0.0, "is_error": False, "session_id": "arr2"},
        ]
        raw = json.dumps(events, separators=(",", ":")) + "\n"
        exit_code, out = self._run_main(raw)
        self.assertIsNone(exit_code)
        self.assertNotIn("ASSISTANT_TEXT", out)
        self.assertIn("SESSION_ID= arr2", out)

    def test_bracketed_array_skips_malformed_object_and_continues(self):
        raw = '[{not valid json},{"type":"result","session_id":"recovered"}]\n'
        exit_code, out = self._run_main(raw)
        self.assertIsNone(exit_code)
        self.assertIn("SESSION_ID= recovered", out)

    def test_malformed_brace_line_ignored_before_valid_result(self):
        raw = "{broken json}\nnon-json banner\n" + json.dumps(
            {"type": "result", "session_id": "ok"}
        )
        exit_code, out = self._run_main(raw)
        self.assertIsNone(exit_code)
        self.assertIn("SESSION_ID= ok", out)

    def test_empty_stdin_exits_nonzero(self):
        exit_code, out = self._run_main("\n   \n\r\n")
        self.assertEqual(exit_code, 1)
        self.assertIn("no result event", out)

    def test_assistant_without_result_exits_nonzero(self):
        raw = json.dumps(
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "partial"}]}}
        )
        exit_code, out = self._run_main(raw)
        self.assertEqual(exit_code, 1)
        self.assertIn("ASSISTANT_TEXT: 'partial'", out)
        self.assertIn("no result event", out)

    def test_bracketed_array_missing_result_exits_nonzero(self):
        raw = '[{"type":"assistant"}]\n'
        exit_code, out = self._run_main(raw)
        self.assertEqual(exit_code, 1)
        self.assertIn("no result event", out)


if __name__ == "__main__":
    unittest.main()
