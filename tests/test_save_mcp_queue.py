"""Offline stdlib unit tests for .claude/commands/save_mcp_queue.py."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parent.parent / ".claude" / "commands" / "save_mcp_queue.py"
SPEC = importlib.util.spec_from_file_location("save_mcp_queue", MODULE_PATH)
save_mcp_queue = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(save_mcp_queue)


class TestSaveMcpQueue(unittest.TestCase):
    def _queue_path(self, home: Path) -> Path:
        return home / ".cache" / "claude-learning" / "mcp_queue.json"

    def _run_with_home(self, home: Path) -> tuple[int, str]:
        buf = io.StringIO()
        with mock.patch("pathlib.Path.home", return_value=home):
            with contextlib.redirect_stdout(buf):
                result = save_mcp_queue.process_mcp_queue()
        return result, buf.getvalue()

    def test_missing_queue_file_returns_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            result, out = self._run_with_home(home)
            self.assertEqual(result, 0)
            self.assertIn("No queued entities found.", out)
            self.assertFalse(self._queue_path(home).exists())

    def test_empty_queue_returns_zero_and_leaves_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            queue_file = self._queue_path(home)
            queue_file.parent.mkdir(parents=True)
            queue_file.write_text("[]", encoding="utf-8")

            result, out = self._run_with_home(home)
            self.assertEqual(result, 0)
            self.assertIn("Queue is empty.", out)
            self.assertEqual(json.loads(queue_file.read_text(encoding="utf-8")), [])

    def test_processes_single_entity_and_clears_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            queue_file = self._queue_path(home)
            queue_file.parent.mkdir(parents=True)
            payload = [{"name": "entity-1", "entityType": "note", "observations": ["alpha"]}]
            queue_file.write_text(json.dumps(payload), encoding="utf-8")

            result, out = self._run_with_home(home)
            self.assertEqual(result, 1)
            self.assertIn("Processing 1 queued entities...", out)
            self.assertIn("Processed 1 entities", out)
            self.assertEqual(json.loads(queue_file.read_text(encoding="utf-8")), [])

    def test_processes_multiple_entities_and_clears_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            queue_file = self._queue_path(home)
            queue_file.parent.mkdir(parents=True)
            payload = [
                {"name": "first", "entityType": "pattern"},
                {"name": "second", "entityType": "fact"},
                {"name": "third", "entityType": "preference"},
            ]
            queue_file.write_text(json.dumps(payload), encoding="utf-8")

            result, out = self._run_with_home(home)
            self.assertEqual(result, 3)
            self.assertIn("Processing 3 queued entities...", out)
            self.assertIn("Processed 3 entities", out)
            self.assertEqual(json.loads(queue_file.read_text(encoding="utf-8")), [])

    def test_output_formats_entity_fields_as_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            queue_file = self._queue_path(home)
            queue_file.parent.mkdir(parents=True)
            entity = {"name": "repo-rule", "observations": ["keep diffs minimal"]}
            queue_file.write_text(json.dumps([entity]), encoding="utf-8")

            result, out = self._run_with_home(home)
            self.assertEqual(result, 1)
            self.assertIn("Would save to Memory MCP:", out)
            self.assertIn(json.dumps(entity, indent=2), out)

    def test_invalid_json_returns_negative_one_and_preserves_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            queue_file = self._queue_path(home)
            queue_file.parent.mkdir(parents=True)
            corrupt = "{not valid json"
            queue_file.write_text(corrupt, encoding="utf-8")

            result, out = self._run_with_home(home)
            self.assertEqual(result, -1)
            self.assertIn("Error processing queue:", out)
            self.assertEqual(queue_file.read_text(encoding="utf-8"), corrupt)

    def test_directory_as_queue_file_returns_negative_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self._queue_path(home).mkdir(parents=True)

            result, out = self._run_with_home(home)
            self.assertEqual(result, -1)
            self.assertIn("Error processing queue:", out)

    def test_non_iterable_json_payload_returns_negative_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            queue_file = self._queue_path(home)
            queue_file.parent.mkdir(parents=True)
            queue_file.write_text("42", encoding="utf-8")

            result, out = self._run_with_home(home)
            self.assertEqual(result, -1)
            self.assertIn("Error processing queue:", out)
            self.assertEqual(queue_file.read_text(encoding="utf-8"), "42")


if __name__ == "__main__":
    unittest.main()
