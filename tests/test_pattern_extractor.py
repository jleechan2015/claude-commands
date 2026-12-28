#!/usr/bin/env python3
"""Offline stdlib unit tests for .claude/scripts/pattern_extractor.py."""

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / ".claude" / "scripts" / "pattern_extractor.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("pattern_extractor", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


pe = _load_module()


class TestPatternExtractor(unittest.TestCase):
    def setUp(self):
        self.extractor = pe.PatternExtractor()

    def test_empty_and_neutral_text_returns_no_patterns(self):
        self.assertEqual(self.extractor.extract_patterns(""), [])
        self.assertEqual(
            self.extractor.extract_patterns("The weather looks calm and mild."),
            [],
        )

    def test_find_corrections_clamps_window_and_is_case_insensitive(self):
        short_text = "WRONG value here"
        matches = self.extractor._find_corrections(short_text)
        self.assertEqual(matches, [short_text])

        long_prefix = "a" * 150
        long_suffix = "b" * 150
        long_text = f"{long_prefix}PLEASE CHANGE{long_suffix}"
        matches = self.extractor._find_corrections(long_text)
        self.assertEqual(len(matches), 1)
        expected_len = 100 + len("PLEASE CHANGE") + 100
        self.assertEqual(len(matches[0]), expected_len)
        self.assertIn("PLEASE CHANGE", matches[0])

    def test_analyze_correction_precedence_and_unmatched(self):
        # Style wins over structure and error when multiple keywords appear
        both_style_and_error = self.extractor._analyze_correction(
            "please change variable name and handle error refactor"
        )
        self.assertIsNotNone(both_style_and_error)
        self.assertEqual(both_style_and_error.name, "Naming Convention")
        self.assertEqual(both_style_and_error.category, pe.PatternCategory.STYLE)
        self.assertEqual(both_style_and_error.confidence, 0.6)

        # Structure wins over error
        structure_and_error = self.extractor._analyze_correction(
            "should organize module and handle except"
        )
        self.assertIsNotNone(structure_and_error)
        self.assertEqual(structure_and_error.name, "Code Organization")
        self.assertEqual(structure_and_error.confidence, 0.5)

        # Error pattern returned when only error terms are present
        error_only = self.extractor._analyze_correction(
            "don't use bare except here"
        )
        self.assertIsNotNone(error_only)
        self.assertEqual(error_only.name, "Error Handling Style")
        self.assertEqual(error_only.category, pe.PatternCategory.STYLE)
        self.assertEqual(error_only.confidence, 0.8)

        # Correction phrase without category keywords returns None
        self.assertIsNone(
            self.extractor._analyze_correction("please change the color to blue")
        )

    def test_multiple_correction_phrases_emit_multiple_entries(self):
        text = "No, actually please change 'usr' to 'user' and rename it."
        patterns = self.extractor.extract_patterns(text)
        names = [p.name for p in patterns]
        self.assertGreaterEqual(names.count("Naming Convention"), 2)

    def test_detect_context_rush_quality_and_precedence(self):
        rush = self.extractor._detect_context("We need a quick fix asap! " + "x" * 250)
        self.assertIsNotNone(rush)
        self.assertEqual(rush.name, "Rush Mode Context")
        self.assertEqual(rush.category, pe.PatternCategory.WORKFLOW)
        self.assertTrue(rush.auto_apply)
        self.assertEqual(len(rush.evidence[0]), 200)

        quality = self.extractor._detect_context(
            "Please take your time; this is production critical code. " + "y" * 250
        )
        self.assertIsNotNone(quality)
        self.assertEqual(quality.name, "Quality Mode Context")
        self.assertEqual(quality.category, pe.PatternCategory.WORKFLOW)
        self.assertTrue(quality.auto_apply)
        self.assertEqual(len(quality.evidence[0]), 200)

        # Rush takes precedence when both indicators are present
        mixed = self.extractor._detect_context("urgent production polish needed")
        self.assertIsNotNone(mixed)
        self.assertEqual(mixed.name, "Rush Mode Context")

        # Neutral text returns None
        self.assertIsNone(self.extractor._detect_context("Just checking status."))

    def test_detect_context_substring_trigger_for_now(self):
        # Current implementation uses substring matching, so "now" inside "unknown" triggers rush mode
        ctx = self.extractor._detect_context("An unknown state occurred.")
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx.name, "Rush Mode Context")

    def test_extract_preferences_variants_and_truncation(self):
        for sample in [
            "Use an f-string here. " + "z" * 120,
            "Try f'hello {x}' instead.",
            'Try f"hello {x}" instead.',
        ]:
            prefs = self.extractor._extract_preferences(sample)
            self.assertEqual([p.name for p in prefs], ["F-String Preference"])
            self.assertLessEqual(len(prefs[0].evidence[0]), 100)

        both = self.extractor._extract_preferences(
            "Keep every import at the top and prefer f-string formatting."
        )
        self.assertEqual(
            [p.name for p in both],
            ["F-String Preference", "Import Organization"],
        )
        self.assertEqual(both[1].confidence, 0.9)

        # Having only "import" without "top" does not emit Import Organization
        self.assertEqual(self.extractor._extract_preferences("import os"), [])

    def test_update_pattern_confidence_bounds_and_unknown_noop(self):
        older = datetime.now() - timedelta(hours=1)
        pattern = pe.Pattern(
            name="Test Pattern",
            category=pe.PatternCategory.STYLE,
            description="desc",
            evidence=["ev"],
            triggers=["tr"],
            actions=["ac"],
            context="ctx",
            confidence=0.95,
            occurrences=2,
            last_seen=older,
        )
        self.extractor.patterns[pattern.name] = pattern

        # Success caps at 0.99 and increments occurrences
        self.extractor.update_pattern_confidence("Test Pattern", success=True)
        self.assertEqual(pattern.confidence, 0.99)
        self.assertEqual(pattern.occurrences, 3)
        self.assertGreater(pattern.last_seen, older)

        # Failure decrements by 0.2 and does not change occurrences
        self.extractor.update_pattern_confidence("Test Pattern", success=False)
        self.assertAlmostEqual(pattern.confidence, 0.79, places=6)
        self.assertEqual(pattern.occurrences, 3)

        # Repeated failures floor at 0.1
        for _ in range(10):
            self.extractor.update_pattern_confidence("Test Pattern", success=False)
        self.assertEqual(pattern.confidence, 0.1)
        self.assertEqual(pattern.occurrences, 3)

        # Unknown pattern name is a safe no-op
        self.extractor.update_pattern_confidence("Missing Pattern", success=True)
        self.assertEqual(list(self.extractor.patterns.keys()), ["Test Pattern"])

    def test_to_memory_entities_empty_and_populated(self):
        self.assertEqual(self.extractor.to_memory_entities([]), {"entities": []})

        pattern = pe.Pattern(
            name="Naming Convention",
            category=pe.PatternCategory.STYLE,
            description="Descriptive names",
            evidence=["ev1"],
            triggers=["tr1"],
            actions=["ac1", "ac2"],
            context="All code",
            confidence=0.6,
            occurrences=1,
            last_seen=datetime.now(),
        )
        result = self.extractor.to_memory_entities([pattern])
        self.assertEqual(len(result["entities"]), 1)
        entity = result["entities"][0]
        self.assertEqual(entity["name"], "Naming Convention")
        self.assertEqual(entity["entityType"], "Pattern")
        self.assertEqual(
            entity["observations"],
            [
                "Category: Code Style Patterns",
                "Description: Descriptive names",
                "Confidence: 0.6",
                "Auto-apply: False",
                "Evidence: ev1",
                "Trigger: tr1",
                "Action: ac1",
                "Action: ac2",
            ],
        )

    def test_merge_similar_patterns_noop_and_confidence_enum(self):
        self.assertIsNone(self.extractor.merge_similar_patterns())
        self.assertEqual(pe.Confidence.HIGH.value[1], 0.9)
        self.assertEqual(pe.Confidence.MEDIUM.value[1], 0.7)
        self.assertEqual(pe.Confidence.LOW.value[1], 0.5)


if __name__ == "__main__":
    unittest.main()
