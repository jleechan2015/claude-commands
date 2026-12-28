#!/usr/bin/env python3
"""Offline stdlib unittest edge-case tests for .claude/commands/save_mcp_queue.py."""

import contextlib
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / ".claude" / "commands" / "save_mcp_queue.py"

SPEC = importlib.util.spec_from_file_location("save_mcp_queue", MODULE_PATH)
save_mcp_queue = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(save_mcp_queue)


class TestProcessMcpQueue(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.fake_home = Path(self._tmpdir.name)
        self.queue_file = (
            self.fake_home / ".cache" / "claude-learning" / "mcp_queue.json"
        )
        self._home_patcher = mock.patch.object(
            save_mcp_queue.Path, "home", return_value=self.fake_home
        )
        self._home_patcher.start()

    def tearDown(self):
        self._home_patcher.stop()
        # Restore permissions before TemporaryDirectory cleanup if a test changed them.
        if self.queue_file.exists() and not self.queue_file.is_dir():
            try:
                os.chmod(self.queue_file, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass
        self._tmpdir.cleanup()

    def _write_queue(self, content: str) -> None:
        self.queue_file.parent.mkdir(parents=True, exist_ok=True)
        self.queue_file.write_text(content, encoding="utf-8")

    def _run_capture(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = save_mcp_queue.process_mcp_queue()
        return result, buf.getvalue()

    def test_missing_queue_file_returns_zero(self):
        result, out = self._run_capture()
        self.assertEqual(result, 0)
        self.assertIn("No queued entities found.", out)
        self.assertFalse(self.queue_file.exists())

    def test_empty_list_queue_returns_zero_without_rewriting(self):
        self._write_queue("[]")
        result, out = self._run_capture()
        self.assertEqual(result, 0)
        self.assertIn("Queue is empty.", out)
        self.assertEqual(json.loads(self.queue_file.read_text(encoding="utf-8")), [])

    def test_falsy_json_values_return_zero(self):
        for raw in ("null", "{}", "false", "0", '""'):
            with self.subTest(raw=raw):
                self._write_queue(raw)
                result, out = self._run_capture()
                self.assertEqual(result, 0)
                self.assertIn("Queue is empty.", out)
                # File is left untouched when falsy.
                self.assertEqual(self.queue_file.read_text(encoding="utf-8"), raw)

    def test_single_entity_processed_and_cleared(self):
        entity = {"name": "pattern-1", "entityType": "lesson", "observations": ["ok"]}
        self._write_queue(json.dumps([entity]))

        result, out = self._run_capture()
        self.assertEqual(result, 1)
        self.assertIn("Processing 1 queued entities...", out)
        self.assertIn("Would save to Memory MCP:", out)
        self.assertIn('"pattern-1"', out)
        self.assertIn("Processed 1 entities", out)
        self.assertEqual(json.loads(self.queue_file.read_text(encoding="utf-8")), [])

    def test_multiple_entities_with_nested_data_and_unicode(self):
        entities = [
            {"id": 1, "meta": {"tags": ["a", "b"]}},
            {"id": 2, "note": "caf\u00e9"},
            {"id": 3, "empty": None},
        ]
        self._write_queue(json.dumps(entities, ensure_ascii=False))

        result, out = self._run_capture()
        self.assertEqual(result, 3)
        self.assertIn("Processing 3 queued entities...", out)
        self.assertEqual(out.count("Would save to Memory MCP:"), 3)
        self.assertIn("Processed 3 entities", out)
        self.assertEqual(json.loads(self.queue_file.read_text(encoding="utf-8")), [])

    def test_second_call_after_processing_returns_zero(self):
        self._write_queue(json.dumps([{"name": "once"}]))
        first_result, _ = self._run_capture()
        second_result, second_out = self._run_capture()
        self.assertEqual(first_result, 1)
        self.assertEqual(second_result, 0)
        self.assertIn("Queue is empty.", second_out)

    def test_malformed_json_returns_minus_one_and_preserves_file(self):
        bad = "{not valid json"
        self._write_queue(bad)

        result, out = self._run_capture()
        self.assertEqual(result, -1)
        self.assertIn("Error processing queue:", out)
        self.assertEqual(self.queue_file.read_text(encoding="utf-8"), bad)

    def test_empty_file_returns_minus_one(self):
        self._write_queue("")

        result, out = self._run_capture()
        self.assertEqual(result, -1)
        self.assertIn("Error processing queue:", out)

    def test_truthy_non_iterable_json_returns_minus_one(self):
        self._write_queue("42")

        result, out = self._run_capture()
        self.assertEqual(result, -1)
        self.assertIn("Error processing queue:", out)
        self.assertEqual(self.queue_file.read_text(encoding="utf-8"), "42")

    def test_queue_path_is_directory_returns_minus_one(self):
        self.queue_file.mkdir(parents=True, exist_ok=True)

        result, out = self._run_capture()
        self.assertEqual(result, -1)
        self.assertIn("Error processing queue:", out)

    def test_write_error_when_clearing_returns_minus_one(self):
        self._write_queue(json.dumps([{"name": "stay"}]))
        real_open = open

        def failing_write_open(file, mode="r", *args, **kwargs):
            if "w" in mode and Path(file) == self.queue_file:
                raise OSError("disk full")
            return real_open(file, mode, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=failing_write_open):
            result, out = self._run_capture()

        self.assertEqual(result, -1)
        self.assertIn("Error processing queue:", out)
        self.assertIn("disk full", out)
        # Original entity remains on disk because clearing failed.
        self.assertEqual(
            json.loads(self.queue_file.read_text(encoding="utf-8")), [{"name": "stay"}]
        )

    def test_non_list_truthy_dict_iterates_keys_and_clears_file(self):
        self._write_queue(json.dumps({"alpha": 1, "beta": 2}))

        result, out = self._run_capture()
        self.assertEqual(result, 2)
        self.assertIn("Processing 2 queued entities...", out)
        self.assertEqual(json.loads(self.queue_file.read_text(encoding="utf-8")), [])

    def test_module_path_loaded_from_repo(self):
        self.assertTrue(MODULE_PATH.exists())
        self.assertEqual(Path(save_mcp_queue.__file__).resolve(), MODULE_PATH.resolve())


if __name__ == "__main__":
    unittest.main()
