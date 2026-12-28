#!/usr/bin/env python3
"""Offline stdlib unit tests for .claude/scripts/auto_correction_detector.py."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def _load_module():
    repo_root = Path(__file__).resolve().parent.parent
    module_path = repo_root / ".claude" / "scripts" / "auto_correction_detector.py"
    spec = importlib.util.spec_from_file_location("auto_correction_detector", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load module spec from {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


acd = _load_module()


class TestCorrectionDetector(unittest.TestCase):
    def setUp(self) -> None:
        self.detector = acd.CorrectionDetector()

    def test_empty_and_whitespace_messages_return_no_corrections(self) -> None:
        self.assertEqual(self.detector.detect_corrections(""), [])
        self.assertEqual(self.detector.detect_corrections("   \n\t  "), [])

    def test_neutral_message_returns_no_corrections(self) -> None:
        self.assertEqual(
            self.detector.detect_corrections("Hello world, this is a status update."),
            [],
        )

    def test_detects_dont_do_instead_and_preserves_original_text(self) -> None:
        msg = "Don't use inline imports, use module-level imports instead."
        results = self.detector.detect_corrections(msg)
        types = [r["type"] for r in results]
        self.assertIn("dont_do_instead", types)
        match = next(r for r in results if r["type"] == "dont_do_instead")
        self.assertEqual(match["original_text"], msg)
        self.assertEqual(len(match["pattern"]), 2)
        self.assertFalse(match["processed"])
        self.assertIn("T", match["timestamp"])

    def test_detects_use_instead_patterns(self) -> None:
        for msg in (
            "Use enhanced_learn.py instead of manual learning.",
            "Prefer dataclasses over raw dicts.",
            "Choose pytest not nose.",
        ):
            with self.subTest(msg=msg):
                results = self.detector.detect_corrections(msg)
                self.assertIn("use_instead", [r["type"] for r in results])

    def test_detects_preference_always_never_correction_context_and_mistake_fix(self) -> None:
        cases = [
            ("I prefer structured commit messages.", "preference"),
            ("Always run tests before merging.", "always_rule"),
            ("Never hardcode tokens.", "never_rule"),
            ("Actually, that approach fails.", "correction"),
            ("When urgent, apply a surgical fix.", "context_behavior"),
            ("That's wrong, it should be zero.", "mistake_fix"),
        ]
        for msg, expected_type in cases:
            with self.subTest(expected_type=expected_type):
                results = self.detector.detect_corrections(msg)
                self.assertIn(expected_type, [r["type"] for r in results])

    def test_calculate_confidence_boosts_and_caps_at_one(self) -> None:
        # Base 0.7 for unknown type without explicit words or punctuation
        self.assertAlmostEqual(
            self.detector._calculate_confidence("preference", "i like cats"), 0.7
        )
        # Punctuation adds +0.05
        self.assertAlmostEqual(
            self.detector._calculate_confidence("preference", "i like cats."), 0.75
        )
        # Explicit language ("must") adds +0.1
        self.assertAlmostEqual(
            self.detector._calculate_confidence("preference", "you must do this"), 0.8
        )
        # Boosted type + explicit word + punctuation caps at 1.0 (0.7 + 0.2 + 0.1 + 0.05)
        self.assertEqual(
            self.detector._calculate_confidence(
                "dont_do_instead", "don't always fail, fix it."
            ),
            1.0,
        )

    def test_detect_context_keywords_and_general_fallback(self) -> None:
        self.assertEqual(self.detector._detect_context("hello there"), ["general"])
        # "test" appears in both coding and testing keywords
        contexts = self.detector._detect_context("run a quick git commit test for the pr")
        for expected in ("urgent", "coding", "testing", "review", "git"):
            self.assertIn(expected, contexts)

    def test_deduplicate_corrections_sorts_by_confidence_and_keeps_highest(self) -> None:
        self.assertEqual(self.detector._deduplicate_corrections([]), [])
        items = [
            {"type": "preference", "pattern": ("alpha",), "confidence": 0.7},
            {"type": "dont_do_instead", "pattern": ("alpha",), "confidence": 0.95},
            {"type": "always_rule", "pattern": ("beta",), "confidence": 0.8},
        ]
        deduped = self.detector._deduplicate_corrections(items)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0]["type"], "dont_do_instead")
        self.assertEqual(deduped[0]["confidence"], 0.95)
        self.assertEqual(deduped[1]["type"], "always_rule")

    def test_format_correction_summary_empty_single_and_pair_patterns(self) -> None:
        self.assertEqual(
            self.detector.format_correction_summary([]), "No corrections detected."
        )
        summary = self.detector.format_correction_summary(
            [
                {
                    "type": "dont_do_instead",
                    "pattern": ("inline imports", "module imports"),
                    "confidence": 0.95,
                    "context": ["coding", "git"],
                },
                {
                    "type": "always_rule",
                    "pattern": ("run tests",),
                    "confidence": 0.9,
                    "context": ["testing"],
                },
            ]
        )
        self.assertIn("Detected 2 correction(s):", summary)
        self.assertIn("1. [dont_do_instead] inline imports → module imports", summary)
        self.assertIn("(confidence: 0.95, context: coding, git)", summary)
        self.assertIn("2. [always_rule] run tests", summary)
        self.assertIn("(confidence: 0.90, context: testing)", summary)


class TestAutoCorrectionPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.fake_home = Path(self._tmpdir.name)
        self.home_patcher = mock.patch.object(Path, "home", return_value=self.fake_home)
        self.home_patcher.start()
        self.pipeline = acd.AutoCorrectionPipeline()

    def tearDown(self) -> None:
        self.home_patcher.stop()
        self._tmpdir.cleanup()

    def test_init_creates_cache_directory_under_home(self) -> None:
        expected = self.fake_home / ".cache" / "claude-learning" / "auto_corrections.json"
        self.assertEqual(self.pipeline.memory_file, expected)
        self.assertTrue(expected.parent.is_dir())
        self.assertFalse(expected.exists())

    def test_process_message_without_corrections_does_not_write_file(self) -> None:
        result = self.pipeline.process_user_message("Just saying hi.")
        self.assertEqual(result["corrections_detected"], [])
        self.assertFalse(result["storage_success"])
        self.assertFalse(result["user_confirmation_needed"])
        self.assertEqual(result["summary"], "")
        self.assertFalse(self.pipeline.memory_file.exists())

    def test_process_message_persists_and_appends_entries(self) -> None:
        first = self.pipeline.process_user_message(
            "Always run tests before committing.",
            conversation_context={"turn": 1},
        )
        self.assertTrue(first["storage_success"])
        self.assertTrue(first["user_confirmation_needed"])
        self.assertTrue(first["summary"].startswith("🧠 Detected"))

        second = self.pipeline.process_user_message("Never hardcode secrets.")
        self.assertTrue(second["storage_success"])

        data = json.loads(self.pipeline.memory_file.read_text())
        self.assertIn("metadata", data)
        self.assertGreaterEqual(len(data["corrections"]), 2)
        self.assertEqual(data["corrections"][0]["conversation_context"], {"turn": 1})
        self.assertEqual(data["corrections"][-1]["conversation_context"], {})
        ids = [entry["id"] for entry in data["corrections"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_unprocessed_and_mark_processed_lifecycle(self) -> None:
        self.assertEqual(self.pipeline.get_unprocessed_corrections(), [])
        self.assertFalse(self.pipeline.mark_corrections_processed(["missing_id"]))

        self.pipeline.process_user_message("Always validate inputs.")
        self.pipeline.process_user_message("Never swallow errors.")
        unprocessed = self.pipeline.get_unprocessed_corrections()
        self.assertGreaterEqual(len(unprocessed), 2)

        target_id = unprocessed[0]["id"]
        self.assertTrue(self.pipeline.mark_corrections_processed([target_id]))

        remaining = self.pipeline.get_unprocessed_corrections()
        remaining_ids = {entry["id"] for entry in remaining}
        self.assertNotIn(target_id, remaining_ids)
        self.assertEqual(len(remaining), len(unprocessed) - 1)

        data = json.loads(self.pipeline.memory_file.read_text())
        marked = next(e for e in data["corrections"] if e["id"] == target_id)
        self.assertTrue(marked["processed"])
        self.assertIn("processed_at", marked)

    def test_corrupt_json_fails_closed(self) -> None:
        self.pipeline.memory_file.write_text("{not valid json")
        self.assertEqual(self.pipeline.get_unprocessed_corrections(), [])
        self.assertFalse(self.pipeline.mark_corrections_processed(["auto_1"]))
        stored = self.pipeline._store_corrections(
            [{"type": "always_rule", "pattern": ("x",)}]
        )
        self.assertFalse(stored)


if __name__ == "__main__":
    unittest.main()
