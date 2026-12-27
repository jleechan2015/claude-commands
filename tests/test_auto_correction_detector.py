"""Offline unit tests for .claude/scripts/auto_correction_detector.py."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_PATH = (
    Path(__file__).resolve().parents[1]
    / ".claude"
    / "scripts"
    / "auto_correction_detector.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("auto_correction_detector", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


acd = _load_module()


class TestCorrectionDetector(unittest.TestCase):
    def setUp(self):
        self.detector = acd.CorrectionDetector()

    def test_detect_dont_do_instead(self):
        msg = "Don't use inline imports, use module-level imports instead."
        results = self.detector.detect_corrections(msg)
        types = {r["type"] for r in results}
        self.assertIn("dont_do_instead", types)
        match = next(r for r in results if r["type"] == "dont_do_instead")
        self.assertEqual(match["original_text"], msg)
        self.assertIsInstance(match["pattern"], tuple)
        self.assertEqual(len(match["pattern"]), 2)
        self.assertFalse(match["processed"])

    def test_detect_use_instead(self):
        msg = "Use pytest instead of manual scripts."
        results = self.detector.detect_corrections(msg)
        types = {r["type"] for r in results}
        self.assertIn("use_instead", types)
        match = next(r for r in results if r["type"] == "use_instead")
        self.assertEqual(match["pattern"], ("pytest", "manual scripts"))

    def test_detect_preference_and_rules(self):
        cases = [
            ("I prefer concise commit messages.", "preference"),
            ("Always run unit tests before pushing.", "always_rule"),
            ("Never commit credentials to git.", "never_rule"),
            ("Actually, that endpoint is deprecated.", "correction"),
            ("That's wrong, it should be UTC.", "mistake_fix"),
            ("When reviewing a PR, check test coverage.", "context_behavior"),
        ]
        for msg, expected_type in cases:
            with self.subTest(expected_type=expected_type):
                results = self.detector.detect_corrections(msg)
                types = {r["type"] for r in results}
                self.assertIn(expected_type, types)

    def test_no_corrections_for_neutral_message(self):
        results = self.detector.detect_corrections("Hello there, how is the weather?")
        self.assertEqual(results, [])

    def test_calculate_confidence_boosts_and_cap(self):
        # dont_do_instead (0.7 + 0.2) + explicit word (+0.1) + punctuation (+0.05) -> capped at 1.0
        capped = self.detector._calculate_confidence(
            "dont_do_instead", "always do this, never that."
        )
        self.assertEqual(capped, 1.0)

        # Unknown type, no explicit keyword, no punctuation -> base 0.7
        base = self.detector._calculate_confidence("preference", "i like tabs")
        self.assertAlmostEqual(base, 0.7)

        # Explicit keyword without punctuation -> +0.1
        kw_only = self.detector._calculate_confidence("always_rule", "always check")
        self.assertAlmostEqual(kw_only, 0.9)

    def test_detect_context_keywords_and_general_fallback(self):
        self.assertEqual(
            self.detector._detect_context("hello world"),
            ["general"],
        )
        contexts = self.detector._detect_context(
            "quick git push after running the test suite"
        )
        self.assertIn("urgent", contexts)
        self.assertIn("git", contexts)
        self.assertIn("testing", contexts)
        self.assertIn("coding", contexts)

    def test_deduplicate_corrections_keeps_highest_confidence(self):
        self.assertEqual(self.detector._deduplicate_corrections([]), [])
        items = [
            {"pattern": ("foo",), "confidence": 0.7, "type": "preference"},
            {"pattern": ("foo",), "confidence": 0.95, "type": "dont_do_instead"},
            {"pattern": ("bar",), "confidence": 0.8, "type": "always_rule"},
        ]
        deduped = self.detector._deduplicate_corrections(items)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0]["confidence"], 0.95)
        self.assertEqual(deduped[0]["pattern"], ("foo",))
        self.assertEqual(deduped[1]["pattern"], ("bar",))

    def test_format_correction_summary(self):
        self.assertEqual(
            self.detector.format_correction_summary([]),
            "No corrections detected.",
        )
        corrections = [
            {
                "type": "use_instead",
                "pattern": ("ruff", "flake8"),
                "confidence": 0.95,
                "context": ["coding", "testing"],
            },
            {
                "type": "always_rule",
                "pattern": ("format code",),
                "confidence": 0.9,
                "context": ["coding"],
            },
        ]
        summary = self.detector.format_correction_summary(corrections)
        self.assertIn("Detected 2 correction(s):", summary)
        self.assertIn("[use_instead] ruff → flake8 (confidence: 0.95, context: coding, testing)", summary)
        self.assertIn("[always_rule] format code (confidence: 0.90, context: coding)", summary)


class TestAutoCorrectionPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home_patcher = mock.patch.object(
            acd.Path, "home", return_value=Path(self.tmp.name)
        )
        self.home_patcher.start()
        self.addCleanup(self.home_patcher.stop)
        self.pipeline = acd.AutoCorrectionPipeline()

    def test_memory_file_created_under_patched_home(self):
        expected = Path(self.tmp.name) / ".cache" / "claude-learning" / "auto_corrections.json"
        self.assertEqual(self.pipeline.memory_file, expected)
        self.assertTrue(expected.parent.is_dir())

    def test_process_neutral_message_does_not_store(self):
        result = self.pipeline.process_user_message("Just checking in.")
        self.assertEqual(result["corrections_detected"], [])
        self.assertFalse(result["storage_success"])
        self.assertFalse(result["user_confirmation_needed"])
        self.assertEqual(result["summary"], "")
        self.assertFalse(self.pipeline.memory_file.exists())

    def test_process_store_get_and_mark_processed_lifecycle(self):
        ctx = {"turn": 3, "channel": "cli"}
        result = self.pipeline.process_user_message(
            "Use rg instead of grep.", conversation_context=ctx
        )
        self.assertTrue(result["storage_success"])
        self.assertTrue(result["user_confirmation_needed"])
        self.assertTrue(result["summary"].startswith("🧠 Detected"))

        unprocessed = self.pipeline.get_unprocessed_corrections()
        self.assertEqual(len(unprocessed), len(result["corrections_detected"]))
        self.assertEqual(unprocessed[0]["conversation_context"], ctx)

        target_id = unprocessed[0]["id"]
        self.assertTrue(self.pipeline.mark_corrections_processed([target_id]))

        remaining = self.pipeline.get_unprocessed_corrections()
        remaining_ids = {item["id"] for item in remaining}
        self.assertNotIn(target_id, remaining_ids)

        saved = json.loads(self.pipeline.memory_file.read_text())
        marked = next(c for c in saved["corrections"] if c["id"] == target_id)
        self.assertTrue(marked["processed"])
        self.assertIn("processed_at", marked)

    def test_missing_and_corrupt_storage_handling(self):
        # Missing file
        self.assertEqual(self.pipeline.get_unprocessed_corrections(), [])
        self.assertFalse(self.pipeline.mark_corrections_processed(["missing"]))

        # Corrupt JSON
        self.pipeline.memory_file.write_text("{not-valid-json")
        self.assertEqual(self.pipeline.get_unprocessed_corrections(), [])
        self.assertFalse(self.pipeline.mark_corrections_processed(["any"]))
        self.assertFalse(
            self.pipeline._store_corrections([{"type": "preference"}])
        )


if __name__ == "__main__":
    unittest.main()
