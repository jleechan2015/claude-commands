#!/usr/bin/env python3
"""Offline unit tests for .claude/scripts/confidence_tracker.py."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".claude" / "scripts" / "confidence_tracker.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("confidence_tracker", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


ct = _load_module()


class TestDetectFeedbackType(unittest.TestCase):
    def setUp(self):
        self.tracker = ct.ConfidenceTracker()

    def test_correction_takes_precedence(self):
        self.assertEqual(
            self.tracker.detect_feedback_type("Good try, wrong approach should use foo"),
            "correction",
        )
        self.assertEqual(
            self.tracker.detect_feedback_type("Please use pytest instead of manual checks"),
            "correction",
        )
        self.assertEqual(
            self.tracker.detect_feedback_type("Don't ever do that again"),
            "correction",
        )

    def test_positive_feedback(self):
        self.assertEqual(
            self.tracker.detect_feedback_type("That's perfect, thanks!"),
            "positive",
        )

    def test_negative_feedback(self):
        self.assertEqual(
            self.tracker.detect_feedback_type("No, there is an error here"),
            "negative",
        )

    def test_neutral_feedback(self):
        self.assertEqual(
            self.tracker.detect_feedback_type("Proceed with step two"),
            "neutral",
        )

    def test_tie_favors_positive(self):
        # 1 positive ("great") vs 1 negative ("actually") -> positive_count == negative_count
        self.assertEqual(
            self.tracker.detect_feedback_type("Actually that's great"),
            "positive",
        )


class TestConfidenceTrackerStorage(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.memory_path = Path(self._tmpdir.name) / "learning_memory.json"
        self.tracker = ct.ConfidenceTracker()

    def tearDown(self):
        self._tmpdir.cleanup()

    def _write_memory(self, data):
        self.memory_path.write_text(json.dumps(data), encoding="utf-8")

    def _read_memory(self):
        return json.loads(self.memory_path.read_text(encoding="utf-8"))

    def test_missing_memory_file(self):
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            self.assertEqual(
                self.tracker.update_pattern_confidence(["p1"], "great"),
                "No memory file found",
            )
            self.assertEqual(self.tracker.get_high_confidence_patterns(), [])
            self.assertEqual(self.tracker.get_confidence_stats(), {})

    def test_corrupt_memory_file(self):
        self.memory_path.write_text("{not valid json", encoding="utf-8")
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            self.assertEqual(
                self.tracker.update_pattern_confidence(["p1"], "great"),
                "Error reading memory file",
            )
            self.assertEqual(self.tracker.get_high_confidence_patterns(), [])
            self.assertEqual(self.tracker.get_confidence_stats(), {})

    def test_update_no_matching_patterns(self):
        self._write_memory({"entities": {"other": {"confidence": 0.5}}})
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            report = self.tracker.update_pattern_confidence(["missing"], "perfect")
        self.assertEqual(report, "No patterns to update for positive feedback")

    def test_update_clamps_confidence_and_truncates_history(self):
        self._write_memory(
            {
                "entities": {
                    "high": {"type": "user_correction", "confidence": 0.95, "applied_count": 2, "success_count": 2},
                    "low": {"type": "user_correction", "confidence": 0.05, "applied_count": 1, "success_count": 0},
                }
            }
        )
        long_positive = "great " + ("x" * 150)
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            pos_report = self.tracker.update_pattern_confidence(["high"], long_positive)
            neg_report = self.tracker.update_pattern_confidence(["low"], "wrong mistake error")

        saved = self._read_memory()["entities"]
        self.assertEqual(saved["high"]["confidence"], 1.0)
        self.assertEqual(saved["high"]["applied_count"], 3)
        self.assertEqual(saved["high"]["success_count"], 3)
        self.assertEqual(len(saved["high"]["feedback_history"][0]["user_text"]), 100)
        self.assertIn("0.95 → 1.00", pos_report)

        self.assertEqual(saved["low"]["confidence"], 0.0)
        self.assertEqual(saved["low"]["applied_count"], 2)
        self.assertEqual(saved["low"]["success_count"], 0)
        self.assertIn("0.05 → 0.00", neg_report)

    def test_neutral_update_increments_success_count(self):
        self._write_memory(
            {"entities": {"p1": {"type": "user_correction", "confidence": 0.5, "applied_count": 0, "success_count": 0}}}
        )
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            report = self.tracker.update_pattern_confidence(["p1"], "ok moving on")
        saved = self._read_memory()["entities"]["p1"]
        self.assertEqual(saved["confidence"], 0.5)
        self.assertEqual(saved["applied_count"], 1)
        self.assertEqual(saved["success_count"], 1)
        self.assertIn("→", report)

    def test_correction_update_subtracts_quarter(self):
        self._write_memory(
            {"entities": {"p1": {"type": "user_correction", "confidence": 0.75, "applied_count": 2, "success_count": 2}}}
        )
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            report = ct.track_pattern_feedback(["p1"], "Wrong, should use ruff instead")
        saved = self._read_memory()["entities"]["p1"]
        self.assertAlmostEqual(saved["confidence"], 0.5)
        self.assertEqual(saved["applied_count"], 3)
        self.assertEqual(saved["success_count"], 2)
        self.assertIn("correction feedback", report)

    def test_high_confidence_patterns_filtering_and_sort(self):
        self._write_memory(
            {
                "entities": {
                    "top": {"type": "user_correction", "confidence": 0.95, "applied_count": 4, "success_count": 4},
                    "eligible": {"type": "user_correction", "confidence": 0.85, "applied_count": 3, "success_count": 3},
                    "low_success": {"type": "user_correction", "confidence": 0.9, "applied_count": 10, "success_count": 6},
                    "low_apps": {"type": "user_correction", "confidence": 0.9, "applied_count": 2, "success_count": 2},
                    "other_type": {"type": "note", "confidence": 1.0, "applied_count": 5, "success_count": 5},
                }
            }
        )
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            promotable = ct.get_promotable_patterns()
        self.assertEqual([p["id"] for p in promotable], ["top", "eligible"])

    def test_confidence_stats_empty_and_populated(self):
        self._write_memory({"entities": {"note_only": {"type": "note", "confidence": 0.9}}})
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            self.assertEqual(self.tracker.get_confidence_stats(), {"total_patterns": 0})

        self._write_memory(
            {
                "entities": {
                    "hi": {"type": "user_correction", "confidence": 0.9, "applied_count": 4, "success_count": 4},
                    "med": {"type": "user_correction", "confidence": 0.6, "applied_count": 2, "success_count": 1},
                    "lo": {"type": "user_correction", "confidence": 0.3, "applied_count": 1, "success_count": 0},
                    "ignored": {"type": "note", "confidence": 1.0, "applied_count": 9},
                }
            }
        )
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            stats = self.tracker.get_confidence_stats()
        self.assertEqual(stats["total_patterns"], 3)
        self.assertAlmostEqual(stats["avg_confidence"], 0.6)
        self.assertEqual(stats["high_confidence"], 1)
        self.assertEqual(stats["medium_confidence"], 1)
        self.assertEqual(stats["low_confidence"], 1)
        self.assertEqual(stats["total_applications"], 7)
        self.assertEqual(stats["patterns_ready_for_promotion"], 1)


if __name__ == "__main__":
    unittest.main()
