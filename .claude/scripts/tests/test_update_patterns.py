#!/usr/bin/env python3
"""Offline unit tests for .claude/scripts/update_patterns.py."""

import os
import sys
import tempfile
import unittest
from datetime import datetime

SCRIPTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from pattern_extractor import Pattern, PatternCategory  # noqa: E402
from update_patterns import PatternDocUpdater  # noqa: E402


def _make_pattern(
    name: str = "Use f-strings",
    category: PatternCategory = PatternCategory.STYLE,
    description: str = "Prefer f-strings over .format().",
    evidence: list[str] | None = None,
    triggers: list[str] | None = None,
    actions: list[str] | None = None,
    context: str | None = None,
    confidence: float = 0.9,
    occurrences: int = 5,
    last_seen: datetime | None = None,
    auto_apply: bool = False,
) -> Pattern:
    return Pattern(
        name=name,
        category=category,
        description=description,
        evidence=[] if evidence is None else evidence,
        triggers=[] if triggers is None else triggers,
        actions=[] if actions is None else actions,
        context=context,
        confidence=confidence,
        occurrences=occurrences,
        last_seen=datetime(2026, 12, 27, 8, 0) if last_seen is None else last_seen,
        auto_apply=auto_apply,
    )


class TestPatternDocUpdater(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.patterns_path = os.path.join(self.tmpdir.name, "PATTERNS.md")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_missing_file_uses_template_with_all_categories(self):
        updater = PatternDocUpdater(self.patterns_path)
        self.assertIn("# User Patterns & Preferences", updater.content)
        for category in PatternCategory:
            self.assertIn(f"## {category.value}", updater.content)

    def test_existing_file_is_read_verbatim(self):
        raw = "# Custom\n\n## Code Style Patterns\n\n<!-- Auto-populated by /learn -->\n"
        with open(self.patterns_path, "w") as f:
            f.write(raw)

        updater = PatternDocUpdater(self.patterns_path)
        self.assertEqual(updater.content, raw)

    def test_confidence_icon_thresholds(self):
        updater = PatternDocUpdater(self.patterns_path)
        self.assertEqual(updater._get_confidence_icon(0.9), "🟢")
        self.assertEqual(updater._get_confidence_icon(0.99), "🟢")
        self.assertEqual(updater._get_confidence_icon(0.89), "🟡")
        self.assertEqual(updater._get_confidence_icon(0.7), "🟡")
        self.assertEqual(updater._get_confidence_icon(0.69), "🔴")
        self.assertEqual(updater._get_confidence_icon(0.0), "🔴")

    def test_find_section_returns_none_when_missing(self):
        with open(self.patterns_path, "w") as f:
            f.write("# Empty Doc\n")

        updater = PatternDocUpdater(self.patterns_path)
        self.assertIsNone(updater._find_section(PatternCategory.STYLE))

    def test_find_existing_pattern_escapes_regex_chars(self):
        special_name = "Use (a+b) [fast]?"
        updater = PatternDocUpdater(self.patterns_path)
        self.assertTrue(updater.add_pattern(_make_pattern(name=special_name)))
        section = updater._find_section(PatternCategory.STYLE)
        self.assertIsNotNone(section)
        match = updater._find_existing_pattern(special_name, section)
        self.assertIsNotNone(match)

    def test_format_pattern_evidence_limit_and_truncation(self):
        updater = PatternDocUpdater(self.patterns_path)
        long_ev = "x" * 120
        pattern = _make_pattern(
            evidence=["short one", long_ev, "third one", "fourth ignored"],
            triggers=["*.py"],
            actions=["replace .format()"],
            context="Python 3.12+",
            auto_apply=True,
        )
        rendered = updater._format_pattern(pattern)

        self.assertIn("### Use f-strings", rendered)
        self.assertIn("**Confidence**: 🟢 90% (seen 5x)", rendered)
        self.assertIn("- short one\n", rendered)
        self.assertIn(f"- {'x' * 100}...\n", rendered)
        self.assertIn("- third one\n", rendered)
        self.assertNotIn("fourth ignored", rendered)
        self.assertIn("**Triggers**: *.py", rendered)
        self.assertIn("**Actions**:\n- replace .format()", rendered)
        self.assertIn("**Context**: Python 3.12+", rendered)
        self.assertIn("**Auto-Apply**: ✅ Enabled", rendered)
        self.assertIn("**Last Seen**: 2026-12-27 08:00", rendered)

    def test_format_pattern_omits_optional_sections_when_empty(self):
        updater = PatternDocUpdater(self.patterns_path)
        rendered = updater._format_pattern(_make_pattern(confidence=0.6, occurrences=1))

        self.assertIn("**Confidence**: 🔴 60% (seen 1x)", rendered)
        self.assertNotIn("**Evidence**:", rendered)
        self.assertNotIn("**Triggers**:", rendered)
        self.assertNotIn("**Actions**:", rendered)
        self.assertNotIn("**Context**:", rendered)
        self.assertNotIn("**Auto-Apply**:", rendered)

    def test_add_pattern_returns_false_when_section_missing(self):
        raw = "# Minimal\n"
        with open(self.patterns_path, "w") as f:
            f.write(raw)

        updater = PatternDocUpdater(self.patterns_path)
        result = updater.add_pattern(_make_pattern())
        self.assertFalse(result)
        self.assertEqual(updater.content, raw)

    def test_add_new_pattern_updates_section_and_metadata(self):
        updater = PatternDocUpdater(self.patterns_path)
        added = updater.add_pattern(_make_pattern(name="Use f-strings"))

        self.assertTrue(added)
        self.assertIn("### Use f-strings", updater.content)
        self.assertNotIn("<!-- Auto-timestamp -->", updater.content)
        self.assertIn("*Last Updated: ", updater.content)
        self.assertIn("- Use f-strings (Code Style Patterns) - ", updater.content)
        self.assertNotIn("*Total Patterns: <!-- Count -->*", updater.content)

    def test_add_second_pattern_in_same_section(self):
        updater = PatternDocUpdater(self.patterns_path)
        updater.add_pattern(_make_pattern(name="First Style"))
        updater.add_pattern(_make_pattern(name="Second Style", confidence=0.75))

        self.assertEqual(updater.content.count("### First Style\n"), 1)
        self.assertEqual(updater.content.count("### Second Style\n"), 1)
        self.assertIn("🟡 75%", updater.content)

    def test_add_existing_pattern_updates_in_place_without_duplicating(self):
        updater = PatternDocUpdater(self.patterns_path)
        updater.add_pattern(
            _make_pattern(
                name="Concise diffs",
                category=PatternCategory.REVIEW,
                confidence=0.5,
                occurrences=1,
            )
        )
        updater.add_pattern(
            _make_pattern(
                name="Concise diffs",
                category=PatternCategory.REVIEW,
                confidence=0.95,
                occurrences=6,
                auto_apply=True,
            )
        )

        self.assertEqual(updater.content.count("### Concise diffs\n"), 1)
        self.assertIn("🟢 95% (seen 6x)", updater.content)
        self.assertIn("**Auto-Apply**: ✅ Enabled", updater.content)
        self.assertNotIn("50% (seen 1x)", updater.content)

    def test_recently_added_keeps_only_last_five_newest_first(self):
        updater = PatternDocUpdater(self.patterns_path)
        for i in range(7):
            updater.add_pattern(
                _make_pattern(
                    name=f"Pattern {i}",
                    category=PatternCategory.WORKFLOW,
                )
            )

        start = updater.content.index("### Recently Added")
        end = updater.content.index("### Recently Updated")
        block = updater.content[start:end]
        entries = [line for line in block.splitlines() if line.startswith("- ")]

        self.assertEqual(len(entries), 5)
        self.assertTrue(entries[0].startswith("- Pattern 6 "))
        self.assertTrue(entries[4].startswith("- Pattern 2 "))
        self.assertNotIn("Pattern 0", block)
        self.assertNotIn("Pattern 1", block)

    def test_save_persists_content_to_disk(self):
        updater = PatternDocUpdater(self.patterns_path)
        updater.add_pattern(_make_pattern(name="Persisted Pattern"))
        updater.save()

        self.assertTrue(os.path.exists(self.patterns_path))
        reloaded = PatternDocUpdater(self.patterns_path)
        self.assertIn("### Persisted Pattern", reloaded.content)

    def test_get_statistics_counts_totals_and_confidence_icons(self):
        updater = PatternDocUpdater(self.patterns_path)
        updater.add_pattern(_make_pattern(name="High Pattern", confidence=0.95))
        updater.add_pattern(_make_pattern(name="Med Pattern", confidence=0.75))
        updater.add_pattern(_make_pattern(name="Low Pattern", confidence=0.55))

        stats = updater.get_statistics()
        # Includes the template's 5 built-in ### headings plus the 3 added patterns.
        self.assertEqual(stats["total"], 8)
        self.assertEqual(len(stats["by_category"]), len(PatternCategory))
        # Template itself contains 1 legend occurrence of each icon.
        self.assertEqual(stats["by_confidence"]["high"], 2)
        self.assertEqual(stats["by_confidence"]["medium"], 2)
        self.assertEqual(stats["by_confidence"]["low"], 2)


if __name__ == "__main__":
    unittest.main()
