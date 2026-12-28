#!/usr/bin/env python3
"""Offline unit tests for .claude/scripts/confidence_tracker.py."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / ".claude"
    / "scripts"
    / "confidence_tracker.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("confidence_tracker", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ct = _load_module()


class TestDetectFeedbackType(unittest.TestCase):
    def setUp(self):
        self.tracker = ct.ConfidenceTracker()

    def test_correction_beats_positive_and_negative(self):
        self.assertEqual(
            self.tracker.detect_feedback_type(
                "Good effort, actually you should keep this simpler"
            ),
            "correction",
        )
        self.assertEqual(
            self.tracker.detect_feedback_type("Please use rg instead of grep"),
            "correction",
        )
        self.assertEqual(
            self.tracker.detect_feedback_type("Don't do that here"),
            "correction",
        )

    def test_positive_and_case_insensitivity(self):
        self.assertEqual(self.tracker.detect_feedback_type("EXCELLENT, thanks!"), "positive")
        self.assertEqual(self.tracker.detect_feedback_type("That's right"), "positive")

    def test_negative_when_outnumbering_positive(self):
        self.assertEqual(
            self.tracker.detect_feedback_type("Good try, but wrong and error prone"),
            "negative",
        )
        self.assertEqual(
            self.tracker.detect_feedback_type("No, that is a mistake"),
            "negative",
        )

    def test_tie_favors_positive(self):
        # 1 positive ("good") vs 1 negative ("error") -> positive_count > 0 wins
        self.assertEqual(
            self.tracker.detect_feedback_type("good handling of error"),
            "positive",
        )

    def test_neutral_and_empty_input(self):
        self.assertEqual(self.tracker.detect_feedback_type(""), "neutral")
        self.assertEqual(self.tracker.detect_feedback_type("proceed to step 2"), "neutral")


class TestUpdatePatternConfidence(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.memory_path = Path(self.tmpdir.name) / "learning_memory.json"
        self.tracker = ct.ConfidenceTracker()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_memory(self, payload):
        self.memory_path.write_text(json.dumps(payload), encoding="utf-8")

    def _read_memory(self):
        return json.loads(self.memory_path.read_text(encoding="utf-8"))

    def test_missing_memory_file(self):
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            self.assertEqual(
                self.tracker.update_pattern_confidence(["p1"], "great"),
                "No memory file found",
            )

    def test_corrupt_memory_file(self):
        self.memory_path.write_text("{not valid json", encoding="utf-8")
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            self.assertEqual(
                self.tracker.update_pattern_confidence(["p1"], "great"),
                "Error reading memory file",
            )

    def test_unknown_pattern_ids_report_no_updates(self):
        self._write_memory({"entities": {"p1": {"type": "user_correction", "confidence": 0.5}}})
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            result = self.tracker.update_pattern_confidence(["missing"], "perfect")
        self.assertEqual(result, "No patterns to update for positive feedback")

    def test_upper_and_lower_clamping_and_default_confidence(self):
        self._write_memory(
            {
                "entities": {
                    "high": {"type": "user_correction", "confidence": 0.95},
                    "default": {"type": "user_correction"},
                }
            }
        )
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            report = self.tracker.update_pattern_confidence(["high", "default"], "perfect")
        self.assertIn("high: 0.95 → 1.00", report)
        self.assertIn("default: 0.50 → 0.60", report)
        self.assertIn("↗️", report)

        data = self._read_memory()
        self.assertEqual(data["entities"]["high"]["confidence"], 1.0)
        self.assertAlmostEqual(data["entities"]["default"]["confidence"], 0.6)
        self.assertEqual(data["entities"]["default"]["applied_count"], 1)
        self.assertEqual(data["entities"]["default"]["success_count"], 1)

        # Lower clamp on correction (-0.25)
        self._write_memory(
            {"entities": {"low": {"type": "user_correction", "confidence": 0.1}}}
        )
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            report = self.tracker.update_pattern_confidence(
                ["low"], "wrong, you should do something else"
            )
        self.assertIn("low: 0.10 → 0.00", report)
        self.assertIn("↘️", report)
        data = self._read_memory()
        self.assertEqual(data["entities"]["low"]["confidence"], 0.0)
        self.assertEqual(data["entities"]["low"]["applied_count"], 1)
        self.assertEqual(data["entities"]["low"].get("success_count", 0), 0)

    def test_neutral_feedback_increments_success_and_truncates_history(self):
        self._write_memory(
            {"entities": {"p1": {"type": "user_correction", "confidence": 0.5}}}
        )
        long_text = "x" * 150
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            report = ct.track_pattern_feedback(["p1"], long_text)
        self.assertIn("→ Pattern p1: 0.50 → 0.50", report)
        entry = self._read_memory()["entities"]["p1"]
        self.assertEqual(entry["applied_count"], 1)
        self.assertEqual(entry["success_count"], 1)
        self.assertEqual(len(entry["feedback_history"][0]["user_text"]), 100)


class TestHighConfidenceAndStats(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.memory_path = Path(self.tmpdir.name) / "learning_memory.json"
        self.tracker = ct.ConfidenceTracker()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_memory(self, payload):
        self.memory_path.write_text(json.dumps(payload), encoding="utf-8")

    def test_missing_and_corrupt_files_return_empty(self):
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            self.assertEqual(self.tracker.get_high_confidence_patterns(), [])
            self.assertEqual(self.tracker.get_confidence_stats(), {})

        self.memory_path.write_text("bad json", encoding="utf-8")
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            self.assertEqual(self.tracker.get_high_confidence_patterns(), [])
            self.assertEqual(self.tracker.get_confidence_stats(), {})

    def test_no_user_correction_entities(self):
        self._write_memory({"entities": {"other": {"type": "note", "confidence": 0.99}}})
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            self.assertEqual(self.tracker.get_high_confidence_patterns(), [])
            self.assertEqual(self.tracker.get_confidence_stats(), {"total_patterns": 0})

    def test_filtering_sorting_and_stats_buckets(self):
        self._write_memory(
            {
                "entities": {
                    "promo_top": {
                        "type": "user_correction",
                        "confidence": 0.95,
                        "applied_count": 4,
                        "success_count": 4,
                    },
                    "promo_second": {
                        "type": "user_correction",
                        "confidence": 0.80,
                        "applied_count": 3,
                        "success_count": 3,
                    },
                    "low_success_rate": {
                        "type": "user_correction",
                        "confidence": 0.90,
                        "applied_count": 10,
                        "success_count": 6,  # 0.6 < 0.7 threshold
                    },
                    "few_apps": {
                        "type": "user_correction",
                        "confidence": 0.85,
                        "applied_count": 2,
                        "success_count": 2,
                    },
                    "medium_bucket": {
                        "type": "user_correction",
                        "confidence": 0.60,
                        "applied_count": 0,  # safe division guard
                        "success_count": 0,
                    },
                    "low_bucket": {
                        "type": "user_correction",
                        "confidence": 0.30,
                        "applied_count": 1,
                        "success_count": 0,
                    },
                    "ignored_type": {
                        "type": "other",
                        "confidence": 1.0,
                        "applied_count": 10,
                        "success_count": 10,
                    },
                }
            }
        )
        with mock.patch.object(ct, "MEMORY_FILE", self.memory_path):
            promotable = ct.get_promotable_patterns()
            stats = self.tracker.get_confidence_stats()

        self.assertEqual([p["id"] for p in promotable], ["promo_top", "promo_second"])
        self.assertEqual(stats["total_patterns"], 6)
        self.assertEqual(stats["high_confidence"], 4)
        self.assertEqual(stats["medium_confidence"], 1)
        self.assertEqual(stats["low_confidence"], 1)
        self.assertEqual(stats["total_applications"], 20)
        self.assertEqual(stats["patterns_ready_for_promotion"], 2)
        self.assertAlmostEqual(
            stats["avg_confidence"], (0.95 + 0.80 + 0.90 + 0.85 + 0.60 + 0.30) / 6
        )


if __name__ == "__main__":
    unittest.main()
