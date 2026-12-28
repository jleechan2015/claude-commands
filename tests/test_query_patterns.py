"""Offline edge-case unit tests for .claude/scripts/query_patterns.py."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parents[1] / ".claude" / "scripts" / "query_patterns.py"


def _load_query_patterns():
    spec = importlib.util.spec_from_file_location("query_patterns", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


qp = _load_query_patterns()


class TestQueryPatterns(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.memory_path = Path(self._tmpdir.name) / "learning_memory.json"
        self._patcher = mock.patch.object(qp, "MEMORY_FILE", self.memory_path)
        self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def _write_memory(self, payload):
        self.memory_path.write_text(json.dumps(payload), encoding="utf-8")

    def test_missing_memory_file(self):
        result = qp.query_patterns()
        self.assertEqual(result, "No memory file found. Use /learn to start building memory.")

    def test_corrupt_json_memory_file(self):
        self.memory_path.write_text("{not valid json", encoding="utf-8")
        self.assertEqual(qp.query_patterns(), "Error reading memory file.")

    def test_empty_entities_returns_no_corrections(self):
        self._write_memory({"entities": {}})
        self.assertEqual(qp.query_patterns(), "No corrections found in memory.")

    def test_only_non_correction_entities_returns_no_corrections(self):
        self._write_memory(
            {
                "entities": {
                    "obs1": {"type": "general_observation", "pattern": "ignore me"},
                    "other": {"type": "note", "pattern": "also ignored"},
                }
            }
        )
        self.assertEqual(qp.query_patterns(), "No corrections found in memory.")

    def test_context_keyword_filter_is_case_insensitive(self):
        self._write_memory(
            {
                "entities": {
                    "c1": {
                        "type": "user_correction",
                        "pattern": "Use unittest",
                        "correction_type": "style",
                        "confidence": 0.9,
                        "context": ["Python", "Testing"],
                    },
                    "c2": {
                        "type": "user_correction",
                        "pattern": "Unrelated rule",
                        "correction_type": "workflow",
                        "confidence": 1.0,
                        "context": ["rust"],
                    },
                }
            }
        )
        result = qp.query_patterns(context_keywords=["tEsTiNg"])
        self.assertIn("Found 1 relevant pattern(s):", result)
        self.assertIn("1. Use unittest", result)
        self.assertNotIn("Unrelated rule", result)

    def test_context_and_type_combined_filter(self):
        self._write_memory(
            {
                "entities": {
                    "c1": {
                        "type": "user_correction",
                        "pattern": "Match both",
                        "correction_type": "naming",
                        "confidence": 0.8,
                        "context": ["cli"],
                    },
                    "c2": {
                        "type": "user_correction",
                        "pattern": "Wrong type",
                        "correction_type": "style",
                        "confidence": 0.9,
                        "context": ["cli"],
                    },
                }
            }
        )
        result = qp.query_patterns(context_keywords=["cli"], correction_type="naming")
        self.assertIn("Found 1 relevant pattern(s):", result)
        self.assertIn("Match both", result)
        self.assertNotIn("Wrong type", result)

    def test_no_matches_reports_filters(self):
        self._write_memory(
            {
                "entities": {
                    "c1": {
                        "type": "user_correction",
                        "pattern": "Only one",
                        "correction_type": "style",
                        "confidence": 0.5,
                        "context": ["docs"],
                    }
                }
            }
        )
        result = qp.query_patterns(context_keywords=["SQL"], correction_type="perf")
        self.assertEqual(
            result,
            "No matching patterns found for context: ['sql'], type: perf",
        )

    def test_sorts_by_confidence_desc_and_caps_display_at_five(self):
        entities = {}
        for idx in range(7):
            entities[f"c{idx}"] = {
                "type": "user_correction",
                "pattern": f"Pattern {idx}",
                "correction_type": "workflow",
                "confidence": idx * 0.1,
                "context": ["ops"],
            }
        self._write_memory({"entities": entities})
        result = qp.query_patterns()
        self.assertIn("Found 7 relevant pattern(s):", result)
        self.assertIn("1. Pattern 6", result)
        self.assertIn("5. Pattern 2", result)
        self.assertNotIn("Pattern 1", result)
        self.assertNotIn("Pattern 0", result)

    def test_list_pattern_joined_with_arrow_and_missing_defaults(self):
        self._write_memory(
            {
                "entities": {
                    "c1": {
                        "type": "user_correction",
                        "pattern": ["do not guess", "verify with tests"],
                    }
                }
            }
        )
        result = qp.query_patterns()
        self.assertIn("1. do not guess → verify with tests", result)
        self.assertIn("Type: unknown, Confidence: 0.0, Context: ", result)

    def test_summary_missing_file(self):
        self.assertEqual(qp.get_memory_summary(), "No memory file found.")

    def test_summary_corrupt_json(self):
        self.memory_path.write_text("[]not-json", encoding="utf-8")
        self.assertEqual(qp.get_memory_summary(), "Error reading memory file.")

    def test_summary_counts_types_and_sorted_contexts(self):
        self._write_memory(
            {
                "entities": {
                    "c1": {
                        "type": "user_correction",
                        "correction_type": "workflow",
                        "context": ["git", "ci"],
                    },
                    "c2": {
                        "type": "user_correction",
                        "context": ["ci", "alpha"],
                    },
                    "o1": {"type": "general_observation"},
                    "o2": {"type": "general_observation"},
                    "x1": {"type": "unrelated"},
                }
            }
        )
        result = qp.get_memory_summary()
        self.assertIn("Total corrections: 2", result)
        self.assertIn("Total observations: 2", result)
        self.assertIn("  unknown: 1\n  workflow: 1", result)
        self.assertIn("  alpha: 1\n  ci: 2\n  git: 1", result)


if __name__ == "__main__":
    unittest.main()
