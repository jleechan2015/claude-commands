import importlib.util
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = (
    REPO_ROOT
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

    def _run_emit(self, payload):
        buf = io.StringIO()
        with redirect_stdout(buf):
            finished = self.mod.emit(payload)
        return finished, buf.getvalue()

    def test_assistant_text_emits_repr_and_continues(self):
        finished, out = self._run_emit(
            {
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": "  hello world \n"}]},
            }
        )
        self.assertFalse(finished)
        self.assertEqual(out, "ASSISTANT_TEXT: 'hello world'\n")

    def test_assistant_whitespace_only_text_is_ignored(self):
        finished, out = self._run_emit(
            {
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": "   \n\t  "}]},
            }
        )
        self.assertFalse(finished)
        self.assertEqual(out, "")

    def test_assistant_thinking_is_truncated_to_160_chars(self):
        long_thinking = "x" * 250
        finished, out = self._run_emit(
            {
                "type": "assistant",
                "message": {"content": [{"type": "thinking", "thinking": long_thinking}]},
            }
        )
        self.assertFalse(finished)
        expected_slice = repr(long_thinking)[:160]
        self.assertEqual(out, f"THINKING: {expected_slice}\n")

    def test_assistant_whitespace_only_thinking_is_ignored(self):
        finished, out = self._run_emit(
            {
                "type": "assistant",
                "message": {"content": [{"type": "thinking", "thinking": "   "}]},
            }
        )
        self.assertFalse(finished)
        self.assertEqual(out, "")

    def test_assistant_mixed_content_skips_unknown_blocks(self):
        finished, out = self._run_emit(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "bash"},
                        {"type": "thinking", "thinking": "plan"},
                        {"type": "text", "text": "done"},
                    ]
                },
            }
        )
        self.assertFalse(finished)
        self.assertEqual(out, "THINKING: 'plan'\nASSISTANT_TEXT: 'done'\n")

    def test_assistant_missing_message_or_content_is_safe(self):
        finished_no_msg, out_no_msg = self._run_emit({"type": "assistant"})
        finished_no_content, out_no_content = self._run_emit(
            {"type": "assistant", "message": {}}
        )
        self.assertFalse(finished_no_msg)
        self.assertFalse(finished_no_content)
        self.assertEqual(out_no_msg, "")
        self.assertEqual(out_no_content, "")

    def test_result_event_prints_metrics_and_stops(self):
        model_usage = {"claude-sonnet": {"inputTokens": 10, "outputTokens": 20}}
        finished, out = self._run_emit(
            {
                "type": "result",
                "total_cost_usd": 0.0123,
                "is_error": False,
                "stop_reason": "end_turn",
                "modelUsage": model_usage,
                "session_id": "sess-123",
            }
        )
        self.assertTrue(finished)
        self.assertIn("COST= 0.0123 IS_ERROR= False STOP_REASON= end_turn\n", out)
        self.assertIn(f"MODEL_USAGE= {json.dumps(model_usage)}\n", out)
        self.assertIn("SESSION_ID= sess-123\n", out)

    def test_result_event_defaults_missing_fields(self):
        finished, out = self._run_emit({"type": "result"})
        self.assertTrue(finished)
        self.assertEqual(
            out,
            "COST= None IS_ERROR= None STOP_REASON= None\n"
            "MODEL_USAGE= {}\n"
            "SESSION_ID= None\n",
        )

    def test_unknown_event_type_is_ignored(self):
        finished, out = self._run_emit({"type": "system", "subtype": "init"})
        self.assertFalse(finished)
        self.assertEqual(out, "")


class TestMain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def _run_main(self, stdin_text):
        buf = io.StringIO()
        exit_code = None
        with mock.patch("sys.stdin", io.StringIO(stdin_text)):
            with redirect_stdout(buf):
                try:
                    self.mod.main()
                except SystemExit as exc:
                    exit_code = exc.code
        return exit_code, buf.getvalue()

    def test_jsonl_stream_emits_and_stops_at_first_result(self):
        lines = [
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"content": [{"type": "text", "text": "first"}]},
                }
            ),
            json.dumps({"type": "result", "total_cost_usd": 0.5, "session_id": "s1"}),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"content": [{"type": "text", "text": "after-result"}]},
                }
            ),
        ]
        exit_code, out = self._run_main("\n".join(lines) + "\n")
        self.assertIsNone(exit_code)
        self.assertIn("ASSISTANT_TEXT: 'first'", out)
        self.assertIn("SESSION_ID= s1", out)
        self.assertNotIn("after-result", out)

    def test_bracketed_json_array_parses_flat_objects(self):
        obj1 = json.dumps({"type": "system", "subtype": "init"}, separators=(",", ":"))
        obj2 = json.dumps(
            {"type": "result", "total_cost_usd": 0.02, "is_error": False, "session_id": "flat"},
            separators=(",", ":"),
        )
        raw = f"[{obj1},{obj2}]\n"
        exit_code, out = self._run_main(raw)
        self.assertIsNone(exit_code)
        self.assertIn("COST= 0.02 IS_ERROR= False", out)
        self.assertIn("SESSION_ID= flat", out)

    def test_bracketed_json_array_naive_split_skips_nested_preceding_object(self):
        # Documents current parser behavior: splitting on "},{" drops the outer
        # closing braces of a preceding nested object, while still emitting the
        # trailing flat result event.
        obj1 = json.dumps(
            {
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": "from-array"}]},
            },
            separators=(",", ":"),
        )
        obj2 = json.dumps(
            {"type": "result", "total_cost_usd": 0.01, "is_error": False, "session_id": "arr"},
            separators=(",", ":"),
        )
        raw = f"[{obj1},{obj2}]\n"
        exit_code, out = self._run_main(raw)
        self.assertIsNone(exit_code)
        self.assertNotIn("ASSISTANT_TEXT: 'from-array'", out)
        self.assertIn("SESSION_ID= arr", out)

    def test_handles_blank_lines_and_carriage_returns(self):
        line = json.dumps({"type": "result", "session_id": "cr-test"})
        exit_code, out = self._run_main(f"\n   \n\r\r{line}\n")
        self.assertIsNone(exit_code)
        self.assertIn("SESSION_ID= cr-test", out)

    def test_skips_malformed_json_and_non_json_noise(self):
        good = json.dumps({"type": "result", "session_id": "ok"})
        stdin_text = (
            "wrapper log line\n"
            "{not valid json}\n"
            "[{bad},{also bad}]\n"
            f"{good}\n"
        )
        exit_code, out = self._run_main(stdin_text)
        self.assertIsNone(exit_code)
        self.assertIn("SESSION_ID= ok", out)

    def test_empty_stdin_exits_nonzero_with_message(self):
        exit_code, out = self._run_main("")
        self.assertEqual(exit_code, 1)
        self.assertIn("no result event", out)

    def test_missing_result_event_exits_nonzero_after_assistant_output(self):
        line = json.dumps(
            {
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": "partial"}]},
            }
        )
        exit_code, out = self._run_main(line + "\n")
        self.assertEqual(exit_code, 1)
        self.assertIn("ASSISTANT_TEXT: 'partial'", out)
        self.assertIn("no result event", out)


if __name__ == "__main__":
    unittest.main()
