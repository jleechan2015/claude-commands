"""Offline unit tests for .claude/scripts/query_patterns.py."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_PATH = (
    Path(__file__).resolve().parents[1] / ".claude" / "scripts" / "query_patterns.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("query_patterns", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


qp = _load_module()


class QueryPatternsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.memory_file = self.tmp_path / "learning_memory.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _write_memory(self, data):
        self.memory_file.write_text(json.dumps(data), encoding="utf-8")

    def test_query_missing_memory_file(self):
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.query_patterns()
        self.assertIn("No memory file found", result)

    def test_query_corrupt_json_returns_error(self):
        self.memory_file.write_text("{not valid json", encoding="utf-8")
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.query_patterns()
        self.assertEqual(result, "Error reading memory file.")

    def test_query_no_corrections_in_memory(self):
        self._write_memory(
            {
                "entities": {
                    "obs1": {"type": "general_observation", "pattern": "note only"}
                }
            }
        )
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.query_patterns()
        self.assertEqual(result, "No corrections found in memory.")

    def test_query_filters_by_context_case_insensitively(self):
        self._write_memory(
            {
                "entities": {
                    "c1": {
                        "type": "user_correction",
                        "pattern": "Use unittest",
                        "correction_type": "testing",
                        "confidence": 0.9,
                        "context": ["Coding", "Python"],
                    },
                    "c2": {
                        "type": "user_correction",
                        "pattern": "Keep replies brief",
                        "correction_type": "style",
                        "confidence": 0.8,
                        "context": ["Writing"],
                    },
                }
            }
        )
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.query_patterns(context_keywords=["python"])
        self.assertIn("Found 1 relevant pattern(s)", result)
        self.assertIn("Use unittest", result)
        self.assertNotIn("Keep replies brief", result)

    def test_query_filters_by_correction_type(self):
        self._write_memory(
            {
                "entities": {
                    "c1": {
                        "type": "user_correction",
                        "pattern": "Prefer shallow clones",
                        "correction_type": "workflow",
                        "confidence": 0.7,
                        "context": ["git"],
                    },
                    "c2": {
                        "type": "user_correction",
                        "pattern": "Avoid force push",
                        "correction_type": "safety",
                        "confidence": 0.95,
                        "context": ["git"],
                    },
                }
            }
        )
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.query_patterns(
                context_keywords=["git"], correction_type="workflow"
            )
        self.assertIn("Prefer shallow clones", result)
        self.assertNotIn("Avoid force push", result)

    def test_query_no_matching_filters_message(self):
        self._write_memory(
            {
                "entities": {
                    "c1": {
                        "type": "user_correction",
                        "pattern": "Sample",
                        "correction_type": "workflow",
                        "confidence": 0.5,
                        "context": ["cli"],
                    }
                }
            }
        )
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.query_patterns(
                context_keywords=["UI"], correction_type="style"
            )
        self.assertEqual(
            result,
            "No matching patterns found for context: ['ui'], type: style",
        )

    def test_query_sorts_by_confidence_and_caps_at_five(self):
        entities = {}
        for idx in range(7):
            entities[f"c{idx}"] = {
                "type": "user_correction",
                "pattern": f"Pattern {idx}",
                "correction_type": "rule",
                "confidence": idx * 0.1,
                "context": ["all"],
            }
        self._write_memory({"entities": entities})
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.query_patterns()
        self.assertIn("Found 7 relevant pattern(s)", result)
        self.assertIn("1. Pattern 6", result)
        self.assertIn("5. Pattern 2", result)
        self.assertNotIn("Pattern 1", result)
        self.assertNotIn("Pattern 0", result)

    def test_query_formats_list_pattern_and_defaults(self):
        self._write_memory(
            {
                "entities": {
                    "c1": {
                        "type": "user_correction",
                        "pattern": ["Old habit", "New habit"],
                    }
                }
            }
        )
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.query_patterns()
        self.assertIn("1. Old habit → New habit", result)
        self.assertIn("Type: unknown, Confidence: 0.0, Context: ", result)

    def test_summary_missing_memory_file(self):
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.get_memory_summary()
        self.assertEqual(result, "No memory file found.")

    def test_summary_corrupt_json_returns_error(self):
        self.memory_file.write_text("[]bad", encoding="utf-8")
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.get_memory_summary()
        self.assertEqual(result, "Error reading memory file.")

    def test_summary_counts_and_sorts_types_and_contexts(self):
        self._write_memory(
            {
                "entities": {
                    "c1": {
                        "type": "user_correction",
                        "correction_type": "workflow",
                        "context": ["git", "coding"],
                    },
                    "c2": {
                        "type": "user_correction",
                        "context": ["coding"],
                    },
                    "o1": {"type": "general_observation"},
                    "other": {"type": "ignored_type"},
                }
            }
        )
        with mock.patch.object(qp, "MEMORY_FILE", self.memory_file):
            result = qp.get_memory_summary()
        expected = "\n".join(
            [
                "📊 Memory Summary:",
                "Total corrections: 2",
                "Total observations: 1",
                "",
                "Correction types:",
                "  unknown: 1",
                "  workflow: 1",
                "",
                "Contexts:",
                "  coding: 2",
                "  git: 1",
            ]
        )
        self.assertEqual(result, expected)

    def test_cli_usage_when_no_args(self):
        env = {**os.environ, "HOME": str(self.tmp_path)}
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_PATH)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Usage:", proc.stdout)
        self.assertIn("query_patterns.py summary", proc.stdout)

    def test_cli_summary_and_keyword_modes(self):
        cache_dir = self.tmp_path / ".cache" / "claude-learning"
        cache_dir.mkdir(parents=True)
        (cache_dir / "learning_memory.json").write_text(
            json.dumps(
                {
                    "entities": {
                        "c1": {
                            "type": "user_correction",
                            "pattern": "Check remote SHA",
                            "correction_type": "git",
                            "confidence": 1.0,
                            "context": ["workflow"],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        env = {**os.environ, "HOME": str(self.tmp_path)}

        summary = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "summary"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(summary.returncode, 0)
        self.assertIn("Total corrections: 1", summary.stdout)

        query = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "workflow"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(query.returncode, 0)
        self.assertIn("Check remote SHA", query.stdout)


if __name__ == "__main__":
    unittest.main()
