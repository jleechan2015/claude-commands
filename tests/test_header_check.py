"""Offline edge-case unit tests for .claude/commands/header_check.py."""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parent.parent / ".claude" / "commands" / "header_check.py"
)


def _load_header_check():
    spec = importlib.util.spec_from_file_location("header_check", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hc = _load_header_check()


class TestCheckPreviousResponse(unittest.TestCase):
    def setUp(self):
        self.checker = hc.HeaderComplianceChecker()

    def test_empty_string_returns_true(self):
        self.assertTrue(self.checker.check_previous_response(""))

    def test_none_returns_true(self):
        self.assertTrue(self.checker.check_previous_response(None))

    def test_valid_header_matches(self):
        text = "Done.\n[Local: main | Remote: origin/main | PR: #42]"
        self.assertTrue(self.checker.check_previous_response(text))

    def test_valid_header_with_extra_whitespace(self):
        text = "[Local:   feat/x   |  Remote:   origin/feat/x   |  PR:   none]"
        self.assertTrue(self.checker.check_previous_response(text))

    def test_missing_header_returns_false(self):
        self.assertFalse(
            self.checker.check_previous_response("Just a plain response with no header.")
        )

    def test_missing_pr_segment_returns_false(self):
        text = "[Local: main | Remote: origin/main]"
        self.assertFalse(self.checker.check_previous_response(text))

    def test_whitespace_only_field_value_matches_current_regex(self):
        # Current HEADER_PATTERN uses \s+[^\]]+, so a second space satisfies [^\]]+.
        text = "[Local:  | Remote: origin/main | PR: #1]"
        self.assertTrue(self.checker.check_previous_response(text))

    def test_nested_closing_bracket_breaks_match(self):
        text = "[Local: main] | Remote: origin/main | PR: #1]"
        self.assertFalse(self.checker.check_previous_response(text))

    def test_header_inside_last_500_chars_matches(self):
        header = "[Local: main | Remote: origin/main | PR: #99]"
        prefix = "a" * 1000
        self.assertTrue(self.checker.check_previous_response(prefix + header))

    def test_header_beyond_last_500_chars_is_ignored(self):
        header = "[Local: main | Remote: origin/main | PR: #99]"
        suffix = "x" * 500
        self.assertFalse(self.checker.check_previous_response(header + suffix))

    def test_header_starting_at_exact_500_char_boundary_matches(self):
        header = "[Local: dev | Remote: origin/dev | PR: none]"
        padding = "y" * (500 - len(header))
        self.assertTrue(self.checker.check_previous_response("zzzz" + header + padding))


class TestSaveViolationToMemoryMcp(unittest.TestCase):
    def setUp(self):
        self.checker = hc.HeaderComplianceChecker()

    def test_creates_queue_file_and_writes_entity(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir)
            buf = io.StringIO()
            with mock.patch.object(hc.Path, "home", return_value=fake_home):
                with contextlib.redirect_stdout(buf):
                    entity = self.checker.save_violation_to_memory_mcp()

            queue_file = fake_home / ".cache" / "claude-learning" / "mcp_queue.json"
            self.assertTrue(queue_file.exists())
            saved = json.loads(queue_file.read_text(encoding="utf-8"))
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0], entity)
            self.assertEqual(entity["entities"][0]["entityType"], "compliance_violation")
            self.assertTrue(
                entity["entities"][0]["name"].startswith("header_violation_")
            )
            self.assertIn("Queued for Memory MCP", buf.getvalue())

    def test_appends_to_existing_queue(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir)
            queue_file = fake_home / ".cache" / "claude-learning" / "mcp_queue.json"
            queue_file.parent.mkdir(parents=True, exist_ok=True)
            existing = {"entities": [{"name": "prior_violation"}]}
            queue_file.write_text(json.dumps([existing]), encoding="utf-8")

            with mock.patch.object(hc.Path, "home", return_value=fake_home):
                with contextlib.redirect_stdout(io.StringIO()):
                    new_entity = self.checker.save_violation_to_memory_mcp()

            saved = json.loads(queue_file.read_text(encoding="utf-8"))
            self.assertEqual(len(saved), 2)
            self.assertEqual(saved[0], existing)
            self.assertEqual(saved[1], new_entity)

    def test_corrupt_queue_json_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir)
            queue_file = fake_home / ".cache" / "claude-learning" / "mcp_queue.json"
            queue_file.parent.mkdir(parents=True, exist_ok=True)
            queue_file.write_text("{not valid json", encoding="utf-8")

            buf = io.StringIO()
            with mock.patch.object(hc.Path, "home", return_value=fake_home):
                with contextlib.redirect_stdout(buf):
                    entity = self.checker.save_violation_to_memory_mcp()

            self.assertIn("entities", entity)
            self.assertIn("Could not queue for Memory MCP", buf.getvalue())


class TestReportViolationAndMain(unittest.TestCase):
    def test_report_violation_prints_notice_and_saves(self):
        checker = hc.HeaderComplianceChecker()
        buf = io.StringIO()
        fake_entity = {"entities": [{"name": "header_violation_test"}]}
        with mock.patch.object(
            checker, "save_violation_to_memory_mcp", return_value=fake_entity
        ) as mocked_save:
            with contextlib.redirect_stdout(buf):
                checker.report_violation()

        mocked_save.assert_called_once_with()
        output = buf.getvalue()
        self.assertIn("HEADER VIOLATION DETECTED", output)
        self.assertIn("header_violation_test", output)

    def test_main_exits_0_when_no_arg_passed(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["header_check.py"]):
            with contextlib.redirect_stdout(buf):
                with self.assertRaises(SystemExit) as ctx:
                    hc.main()
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("no violation detected", buf.getvalue())

    def test_main_exits_0_when_header_present(self):
        valid = "All done.\n[Local: main | Remote: origin/main | PR: #7]"
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["header_check.py", valid]):
            with contextlib.redirect_stdout(buf):
                with self.assertRaises(SystemExit) as ctx:
                    hc.main()
        self.assertEqual(ctx.exception.code, 0)

    def test_main_exits_1_and_queues_when_header_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir)
            buf = io.StringIO()
            with mock.patch.object(hc.Path, "home", return_value=fake_home):
                with mock.patch.object(
                    sys, "argv", ["header_check.py", "missing header here"]
                ):
                    with contextlib.redirect_stdout(buf):
                        with self.assertRaises(SystemExit) as ctx:
                            hc.main()

            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("HEADER VIOLATION DETECTED", buf.getvalue())
            queue_file = fake_home / ".cache" / "claude-learning" / "mcp_queue.json"
            self.assertTrue(queue_file.exists())


if __name__ == "__main__":
    unittest.main()
