"""Offline unit tests for parse_claude_verbose.py."""

import importlib.util
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "parse_claude_verbose.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("parse_claude_verbose", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


pcv = _load_module()


class TestEmit(unittest.TestCase):
    def test_assistant_text_strips_whitespace(self):
        buf = io.StringIO()
        event = {
            "type": "assistant",
            "message": {"content": [{"type": "text", "text": "  hello world \n"}]},
        }
        with redirect_stdout(buf):
            done = pcv.emit(event)
        self.assertFalse(done)
        self.assertEqual(buf.getvalue(), "ASSISTANT_TEXT: 'hello world'\n")

    def test_assistant_skips_empty_text_and_thinking(self):
        buf = io.StringIO()
        event = {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "text", "text": "   "},
                    {"type": "thinking", "thinking": "\n\t"},
                    {"type": "tool_use", "name": "bash"},
                ]
            },
        }
        with redirect_stdout(buf):
            done = pcv.emit(event)
        self.assertFalse(done)
        self.assertEqual(buf.getvalue(), "")

    def test_assistant_thinking_truncated_to_160_chars(self):
        buf = io.StringIO()
        long_thought = "a" * 200
        event = {
            "type": "assistant",
            "message": {"content": [{"type": "thinking", "thinking": long_thought}]},
        }
        with redirect_stdout(buf):
            done = pcv.emit(event)
        self.assertFalse(done)
        expected = f"THINKING: {repr(long_thought)[:160]}\n"
        self.assertEqual(buf.getvalue(), expected)

    def test_assistant_missing_message_and_content(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertFalse(pcv.emit({"type": "assistant"}))
            self.assertFalse(pcv.emit({"type": "assistant", "message": {}}))
        self.assertEqual(buf.getvalue(), "")

    def test_unknown_event_type_returns_false_without_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            done = pcv.emit({"type": "system", "subtype": "init"})
        self.assertFalse(done)
        self.assertEqual(buf.getvalue(), "")

    def test_result_event_prints_metrics_and_returns_true(self):
        buf = io.StringIO()
        usage = {"claude-sonnet": {"inputTokens": 12, "outputTokens": 34}}
        event = {
            "type": "result",
            "total_cost_usd": 0.0123,
            "is_error": False,
            "stop_reason": "end_turn",
            "modelUsage": usage,
            "session_id": "sess-123",
        }
        with redirect_stdout(buf):
            done = pcv.emit(event)
        self.assertTrue(done)
        lines = buf.getvalue().splitlines()
        self.assertEqual(lines[0], "COST= 0.0123 IS_ERROR= False STOP_REASON= end_turn")
        self.assertEqual(lines[1], f"MODEL_USAGE= {json.dumps(usage)}")
        self.assertEqual(lines[2], "SESSION_ID= sess-123")

    def test_result_event_defaults_when_optional_fields_missing(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            done = pcv.emit({"type": "result"})
        self.assertTrue(done)
        lines = buf.getvalue().splitlines()
        self.assertEqual(lines[0], "COST= None IS_ERROR= None STOP_REASON= None")
        self.assertEqual(lines[1], "MODEL_USAGE= {}")
        self.assertEqual(lines[2], "SESSION_ID= None")


class TestMain(unittest.TestCase):
    def test_jsonl_stream_ignores_noise_and_stops_at_first_result(self):
        stream = "\n".join(
            [
                "",
                "   ",
                "plain log noise",
                "\r" + json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}}),
                "{not valid json}",
                json.dumps({"type": "result", "total_cost_usd": 0.01, "is_error": False, "stop_reason": "end_turn", "session_id": "s1"}),
                json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "should not appear"}]}}),
            ]
        )
        buf = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stream)), redirect_stdout(buf):
            pcv.main()
        out = buf.getvalue()
        self.assertIn("ASSISTANT_TEXT: 'ok'", out)
        self.assertIn("SESSION_ID= s1", out)
        self.assertNotIn("should not appear", out)

    def test_json_array_line_splits_flat_objects_and_exits_on_result(self):
        init = {"type": "system", "subtype": "init"}
        result = {"type": "result", "total_cost_usd": 0.02, "is_error": False, "stop_reason": "end_turn", "session_id": "arr-1"}
        array_line = "[" + json.dumps(init, separators=(",", ":")) + "," + json.dumps(result, separators=(",", ":")) + "]"
        buf = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(array_line)), redirect_stdout(buf):
            pcv.main()
        out = buf.getvalue()
        self.assertIn("COST= 0.02 IS_ERROR= False STOP_REASON= end_turn", out)
        self.assertIn("SESSION_ID= arr-1", out)

    def test_json_array_nested_assistant_before_result_dropped_by_naive_split(self):
        # Current implementation splits arrays on '},{', which breaks objects ending in '}}'.
        assistant = {"type": "assistant", "message": {"content": [{"type": "text", "text": "from array"}]}}
        result = {"type": "result", "total_cost_usd": 0.02, "is_error": False, "stop_reason": "end_turn", "session_id": "arr-nested"}
        array_line = "[" + json.dumps(assistant, separators=(",", ":")) + "," + json.dumps(result, separators=(",", ":")) + "]"
        buf = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(array_line)), redirect_stdout(buf):
            pcv.main()
        out = buf.getvalue()
        self.assertNotIn("ASSISTANT_TEXT: 'from array'", out)
        self.assertIn("SESSION_ID= arr-nested", out)

    def test_json_array_skips_malformed_entry_and_finds_result(self):
        result = {"type": "result", "total_cost_usd": 0.0, "is_error": False, "stop_reason": "end_turn", "session_id": "arr-2"}
        array_line = "[{broken}," + json.dumps(result, separators=(",", ":")) + "]"
        buf = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(array_line)), redirect_stdout(buf):
            pcv.main()
        self.assertIn("SESSION_ID= arr-2", buf.getvalue())

    def test_no_result_event_exits_nonzero(self):
        stream = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "partial"}]}}) + "\n"
        buf = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stream)), redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                pcv.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("ASSISTANT_TEXT: 'partial'", buf.getvalue())
        self.assertIn("(no result event", buf.getvalue())

    def test_empty_stdin_exits_nonzero(self):
        buf = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("")), redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                pcv.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("(no result event", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
