"""Offline unit tests for .claude/commands/header_check.py."""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_PATH = (
    Path(__file__).resolve().parents[1] / ".claude" / "commands" / "header_check.py"
)


def _load_header_check():
    spec = importlib.util.spec_from_file_location("header_check", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


header_check = _load_header_check()


class TestHeaderComplianceChecker(unittest.TestCase):
    def setUp(self):
        self.checker = header_check.HeaderComplianceChecker()

    def test_empty_and_none_responses_pass(self):
        self.assertTrue(self.checker.check_previous_response(""))
        self.assertTrue(self.checker.check_previous_response(None))

    def test_valid_header_at_end_passes(self):
        response = (
            "Task completed.\n"
            "[Local: feat/demo | Remote: origin/feat/demo | PR: #42 open]"
        )
        self.assertTrue(self.checker.check_previous_response(response))

    def test_valid_header_with_extra_whitespace_passes(self):
        response = (
            "Done.\n"
            "[Local:   main   |   Remote:   origin/main   |   PR:   none  ]\n\n"
        )
        self.assertTrue(self.checker.check_previous_response(response))

    def test_missing_header_fails(self):
        self.assertFalse(
            self.checker.check_previous_response("Just a regular response.")
        )

    def test_malformed_headers_fail(self):
        cases = [
            "[Local: main | Remote: origin/main]",
            "[Local: main | PR: none]",
            "[Remote: origin/main | PR: none]",
            "[Local: main | Remote: origin/main | PR: none",
            "Local: main | Remote: origin/main | PR: none",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertFalse(self.checker.check_previous_response(text))

    def test_header_outside_last_500_chars_fails(self):
        header = "[Local: main | Remote: origin/main | PR: none]"
        response = f"{header}\n" + ("x" * 500)
        self.assertFalse(self.checker.check_previous_response(response))

    def test_header_within_last_500_chars_passes(self):
        header = "[Local: main | Remote: origin/main | PR: none]"
        padding = "x" * (500 - len(header))
        self.assertTrue(self.checker.check_previous_response(header + padding))

    def test_save_violation_creates_and_appends_queue_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            queue_path = fake_home / ".cache" / "claude-learning" / "mcp_queue.json"
            with mock.patch.object(header_check.Path, "home", return_value=fake_home):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    first = self.checker.save_violation_to_memory_mcp()
                    second = self.checker.save_violation_to_memory_mcp()

            self.assertTrue(queue_path.exists())
            saved = json.loads(queue_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved), 2)
            self.assertEqual(saved[0], first)
            self.assertEqual(saved[1], second)

            entity = first["entities"][0]
            self.assertTrue(entity["name"].startswith("header_violation_"))
            self.assertEqual(entity["entityType"], "compliance_violation")
            self.assertTrue(
                any("MANDATORY_HEADER missing" in obs for obs in entity["observations"])
            )
            self.assertIn("Queued for Memory MCP", buf.getvalue())

    def test_save_violation_handles_corrupt_queue_json_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            queue_path = fake_home / ".cache" / "claude-learning" / "mcp_queue.json"
            queue_path.parent.mkdir(parents=True, exist_ok=True)
            queue_path.write_text("{not valid json", encoding="utf-8")

            with mock.patch.object(header_check.Path, "home", return_value=fake_home):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    entity_data = self.checker.save_violation_to_memory_mcp()

            self.assertIn("entities", entity_data)
            self.assertIn("Could not queue for Memory MCP", buf.getvalue())

    def test_report_violation_outputs_details_and_saves(self):
        fake_entity = {"entities": [{"name": "header_violation_test"}]}
        buf = io.StringIO()
        with mock.patch.object(
            self.checker, "save_violation_to_memory_mcp", return_value=fake_entity
        ) as save_mock:
            with contextlib.redirect_stdout(buf):
                self.checker.report_violation()

        save_mock.assert_called_once_with()
        output = buf.getvalue()
        self.assertIn("HEADER VIOLATION DETECTED", output)
        self.assertIn("header_violation_test", output)
        self.assertIn("[Local: branch | Remote: upstream | PR: info]", output)


class TestHeaderCheckMain(unittest.TestCase):
    def test_main_no_args_exits_zero(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["header_check.py"]):
            with contextlib.redirect_stdout(buf):
                with self.assertRaises(SystemExit) as exc:
                    header_check.main()
        self.assertEqual(exc.exception.code, 0)
        self.assertIn("no violation detected", buf.getvalue())

    def test_main_with_valid_header_exits_zero(self):
        valid = "Done. [Local: dev | Remote: origin/dev | PR: #7]"
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["header_check.py", valid]):
            with contextlib.redirect_stdout(buf):
                with self.assertRaises(SystemExit) as exc:
                    header_check.main()
        self.assertEqual(exc.exception.code, 0)

    def test_main_with_missing_header_exits_one_and_queues(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            queue_path = fake_home / ".cache" / "claude-learning" / "mcp_queue.json"
            buf = io.StringIO()
            with mock.patch.object(header_check.Path, "home", return_value=fake_home):
                with mock.patch.object(
                    sys, "argv", ["header_check.py", "Missing header response"]
                ):
                    with contextlib.redirect_stdout(buf):
                        with self.assertRaises(SystemExit) as exc:
                            header_check.main()

            self.assertEqual(exc.exception.code, 1)
            self.assertIn("HEADER VIOLATION DETECTED", buf.getvalue())
            self.assertTrue(queue_path.exists())
            saved = json.loads(queue_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved), 1)


if __name__ == "__main__":
    unittest.main()
