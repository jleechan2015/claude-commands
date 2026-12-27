#!/usr/bin/env python3
"""Offline unit tests for .claude/scripts/pattern_extractor.py."""

import importlib.util
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / ".claude" / "scripts" / "pattern_extractor.py"

SPEC = importlib.util.spec_from_file_location("pattern_extractor", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
pe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pe)


class TestPatternExtractor(unittest.TestCase):
    def setUp(self):
        self.extractor = pe.PatternExtractor()

    def test_enums_and_pattern_defaults(self):
        self.assertEqual(pe.PatternCategory.STYLE.value, "Code Style Patterns")
        self.assertEqual(pe.PatternCategory.WORKFLOW.value, "Workflow Patterns")
        self.assertEqual(pe.Confidence.HIGH.value[1], 0.9)
        self.assertEqual(pe.Confidence.MEDIUM.value[1], 0.7)
        self.assertEqual(pe.Confidence.LOW.value[1], 0.5)

        pattern = pe.Pattern(
            name="Sample",
            category=pe.PatternCategory.STYLE,
            description="Sample desc",
            evidence=[],
            triggers=[],
            actions=[],
            context=None,
            confidence=0.5,
            occurrences=1,
            last_seen=datetime(2026, 1, 1),
        )
        self.assertFalse(pattern.auto_apply)

    def test_find_corrections_case_insensitive_and_clamped(self):
        text = "No, actually this is WRONG and should be checked."
        corrections = self.extractor._find_corrections(text)
        self.assertGreaterEqual(len(corrections), 3)
        for snippet in corrections:
            self.assertIn(snippet, text)

        self.assertEqual(self.extractor._find_corrections("All good here."), [])

    def test_analyze_correction_categories_and_precedence(self):
        style = self.extractor._analyze_correction("Please rename the variable foo.")
        self.assertIsNotNone(style)
        self.assertEqual(style.name, "Naming Convention")
        self.assertEqual(style.category, pe.PatternCategory.STYLE)
        self.assertEqual(style.confidence, 0.6)

        structure = self.extractor._analyze_correction("Please refactor and organize this.")
        self.assertIsNotNone(structure)
        self.assertEqual(structure.name, "Code Organization")
        self.assertEqual(structure.confidence, 0.5)

        error = self.extractor._analyze_correction("Use a specific except handler for this error.")
        self.assertIsNotNone(error)
        self.assertEqual(error.name, "Error Handling Style")
        self.assertEqual(error.confidence, 0.8)

        # Style takes precedence when multiple keywords appear
        combined = self.extractor._analyze_correction("Rename variable and refactor error handling.")
        self.assertEqual(combined.name, "Naming Convention")

        self.assertIsNone(self.extractor._analyze_correction("Change the color to blue."))

    def test_detect_context_rush_quality_precedence_and_truncation(self):
        rush_text = "x" * 250 + " ship it asap"
        rush = self.extractor._detect_context(rush_text)
        self.assertIsNotNone(rush)
        self.assertEqual(rush.name, "Rush Mode Context")
        self.assertEqual(rush.category, pe.PatternCategory.WORKFLOW)
        self.assertTrue(rush.auto_apply)
        self.assertEqual(len(rush.evidence[0]), 200)

        quality = self.extractor._detect_context("Please be thorough, this is production code.")
        self.assertIsNotNone(quality)
        self.assertEqual(quality.name, "Quality Mode Context")
        self.assertTrue(quality.auto_apply)

        both = self.extractor._detect_context("Urgent production fix, ship it carefully.")
        self.assertEqual(both.name, "Rush Mode Context")

        self.assertIsNone(self.extractor._detect_context("Standard update for the docs."))

    def test_extract_preferences(self):
        self.assertEqual(self.extractor._extract_preferences("Use regular concatenation."), [])

        fstr = self.extractor._extract_preferences("Always prefer f-string syntax here.")
        self.assertEqual([p.name for p in fstr], ["F-String Preference"])

        fquote_single = self.extractor._extract_preferences("Example: f'{name}'")
        self.assertEqual([p.name for p in fquote_single], ["F-String Preference"])

        fquote_double = self.extractor._extract_preferences('Example: f"{name}"')
        self.assertEqual([p.name for p in fquote_double], ["F-String Preference"])

        imp = self.extractor._extract_preferences("Move the import statement to the top.")
        self.assertEqual([p.name for p in imp], ["Import Organization"])
        self.assertEqual(imp[0].confidence, 0.9)

        both = self.extractor._extract_preferences('Keep import at top and use f"{x}".')
        self.assertEqual([p.name for p in both], ["F-String Preference", "Import Organization"])

    def test_extract_patterns_end_to_end(self):
        self.assertEqual(self.extractor.extract_patterns("Hello world."), [])

        text = (
            "No, actually please rename usr to user. "
            "Keep imports at the top and use an f-string. "
            "Need this today, just make it work."
        )
        patterns = self.extractor.extract_patterns(text)
        names = {p.name for p in patterns}
        self.assertIn("Naming Convention", names)
        self.assertIn("Rush Mode Context", names)
        self.assertIn("F-String Preference", names)
        self.assertIn("Import Organization", names)

    def test_update_pattern_confidence_bounds_and_missing(self):
        initial_time = datetime(2025, 1, 1)
        pattern = pe.Pattern(
            name="Naming Convention",
            category=pe.PatternCategory.STYLE,
            description="desc",
            evidence=[],
            triggers=[],
            actions=[],
            context=None,
            confidence=0.95,
            occurrences=1,
            last_seen=initial_time,
        )
        self.extractor.patterns[pattern.name] = pattern

        self.extractor.update_pattern_confidence("Naming Convention", success=True)
        self.assertEqual(pattern.confidence, 0.99)
        self.assertEqual(pattern.occurrences, 2)
        self.assertGreater(pattern.last_seen, initial_time)

        pattern.confidence = 0.2
        self.extractor.update_pattern_confidence("Naming Convention", success=False)
        self.assertEqual(pattern.confidence, 0.1)
        self.assertEqual(pattern.occurrences, 2)

        # Missing pattern is a no-op
        self.extractor.update_pattern_confidence("Nonexistent", success=True)
        self.assertNotIn("Nonexistent", self.extractor.patterns)

    def test_to_memory_entities(self):
        self.assertEqual(self.extractor.to_memory_entities([]), {"entities": []})

        pattern = pe.Pattern(
            name="Error Handling Style",
            category=pe.PatternCategory.STYLE,
            description="Specific exception handling required",
            evidence=["avoid bare except"],
            triggers=["error catching"],
            actions=["Use specific exceptions"],
            context="Error handling",
            confidence=0.8,
            occurrences=1,
            last_seen=datetime(2026, 1, 1),
            auto_apply=True,
        )
        result = self.extractor.to_memory_entities([pattern])
        self.assertEqual(len(result["entities"]), 1)
        entity = result["entities"][0]
        self.assertEqual(entity["name"], "Error Handling Style")
        self.assertEqual(entity["entityType"], "Pattern")
        self.assertIn("Category: Code Style Patterns", entity["observations"])
        self.assertIn("Confidence: 0.8", entity["observations"])
        self.assertIn("Auto-apply: True", entity["observations"])
        self.assertIn("Evidence: avoid bare except", entity["observations"])
        self.assertIn("Trigger: error catching", entity["observations"])
        self.assertIn("Action: Use specific exceptions", entity["observations"])

    def test_main_prints_extracted_patterns(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            pe.main()
        output = buf.getvalue()
        self.assertIn("Extracted Patterns:", output)
        self.assertIn("Naming Convention", output)
        self.assertIn("Rush Mode Context", output)


if __name__ == "__main__":
    unittest.main()
