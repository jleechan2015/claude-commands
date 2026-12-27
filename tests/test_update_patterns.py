"""Offline edge-case unit tests for .claude/scripts/update_patterns.py."""

import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / ".claude" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from pattern_extractor import Pattern, PatternCategory  # noqa: E402
from update_patterns import PatternDocUpdater  # noqa: E402


def make_pattern(
    name: str = "Use f-strings",
    category: PatternCategory = PatternCategory.STYLE,
    description: str = "Prefer f-strings over .format()",
    evidence: list[str] | None = None,
    triggers: list[str] | None = None,
    actions: list[str] | None = None,
    context: str | None = None,
    confidence: float = 0.85,
    occurrences: int = 3,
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
        last_seen=last_seen or datetime(2026, 12, 27, 15, 43),
        auto_apply=auto_apply,
    )


class TestPatternDocUpdater(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.patterns_path = Path(self._tmp.name) / "PATTERNS.md"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_missing_file_uses_template_and_save_persists(self) -> None:
        updater = PatternDocUpdater(str(self.patterns_path))
        self.assertIn("# User Patterns & Preferences", updater.content)
        self.assertIn("## Code Style Patterns", updater.content)
        self.assertFalse(self.patterns_path.exists())

        updater.save()
        self.assertTrue(self.patterns_path.exists())
        self.assertEqual(self.patterns_path.read_text(encoding="utf-8"), updater.content)

    def test_existing_file_is_loaded_verbatim(self) -> None:
        custom = "# Custom\n\n## Code Style Patterns\n\n<!-- Auto-populated -->\n"
        self.patterns_path.write_text(custom, encoding="utf-8")
        updater = PatternDocUpdater(str(self.patterns_path))
        self.assertEqual(updater.content, custom)

    def test_confidence_icon_boundaries(self) -> None:
        updater = PatternDocUpdater(str(self.patterns_path))
        self.assertEqual(updater._get_confidence_icon(1.0), "🟢")
        self.assertEqual(updater._get_confidence_icon(0.9), "🟢")
        self.assertEqual(updater._get_confidence_icon(0.899), "🟡")
        self.assertEqual(updater._get_confidence_icon(0.7), "🟡")
        self.assertEqual(updater._get_confidence_icon(0.699), "🔴")
        self.assertEqual(updater._get_confidence_icon(0.0), "🔴")

    def test_find_section_returns_none_when_category_missing(self) -> None:
        self.patterns_path.write_text("# Minimal\n\n## Other\nBody\n", encoding="utf-8")
        updater = PatternDocUpdater(str(self.patterns_path))
        self.assertIsNone(updater._find_section(PatternCategory.STYLE))
        self.assertFalse(updater.add_pattern(make_pattern()))

    def test_find_section_stops_at_next_section_or_hr_or_eof(self) -> None:
        self.patterns_path.write_text(
            "## Code Style Patterns\nstyle body\n---\ntrailing\n", encoding="utf-8"
        )
        updater = PatternDocUpdater(str(self.patterns_path))
        section = updater._find_section(PatternCategory.STYLE)
        self.assertIsNotNone(section)
        assert section is not None
        self.assertIn("style body", section["content"])
        self.assertNotIn("trailing", section["content"])

        self.patterns_path.write_text(
            "## Code Style Patterns\nonly section", encoding="utf-8"
        )
        updater_eof = PatternDocUpdater(str(self.patterns_path))
        section_eof = updater_eof._find_section(PatternCategory.STYLE)
        self.assertIsNotNone(section_eof)
        assert section_eof is not None
        self.assertEqual(section_eof["end"], len(updater_eof.content))

    def test_format_pattern_evidence_caps_and_truncates_at_100_chars(self) -> None:
        updater = PatternDocUpdater(str(self.patterns_path))
        exact_100 = "a" * 100
        over_100 = "b" * 101
        pattern = make_pattern(
            evidence=[exact_100, over_100, "third", "fourth-should-be-dropped"],
            triggers=["save", "review"],
            actions=["replace .format()"],
            context="python files",
            confidence=0.92,
            occurrences=6,
            auto_apply=True,
        )
        formatted = updater._format_pattern(pattern)
        self.assertIn(f"- {exact_100}\n", formatted)
        self.assertIn(f"- {'b' * 100}...\n", formatted)
        self.assertIn("- third\n", formatted)
        self.assertNotIn("fourth-should-be-dropped", formatted)
        self.assertIn("**Triggers**: save, review\n", formatted)
        self.assertIn("**Actions**:\n- replace .format()\n", formatted)
        self.assertIn("**Context**: python files\n", formatted)
        self.assertIn("**Auto-Apply**: ✅ Enabled\n", formatted)
        self.assertIn("**Confidence**: 🟢 92% (seen 6x)\n", formatted)
        self.assertIn("**Last Seen**: 2026-12-27 15:43\n", formatted)

    def test_format_pattern_omits_optional_fields_when_empty(self) -> None:
        updater = PatternDocUpdater(str(self.patterns_path))
        formatted = updater._format_pattern(make_pattern(confidence=0.5, occurrences=1))
        self.assertIn("**Confidence**: 🔴 50% (seen 1x)\n", formatted)
        for header in (
            "**Evidence**:",
            "**Triggers**:",
            "**Actions**:",
            "**Context**:",
            "**Auto-Apply**:",
        ):
            self.assertNotIn(header, formatted)

    def test_add_pattern_inserts_before_comment_and_before_existing_heading(self) -> None:
        updater = PatternDocUpdater(str(self.patterns_path))
        self.assertTrue(updater.add_pattern(make_pattern(name="First pattern")))
        self.assertTrue(updater.add_pattern(make_pattern(name="Second pattern")))

        first_idx = updater.content.index("### First pattern")
        second_idx = updater.content.index("### Second pattern")
        self.assertLess(second_idx, first_idx)

    def test_update_existing_pattern_escapes_regex_metacharacters_in_name(self) -> None:
        updater = PatternDocUpdater(str(self.patterns_path))
        special_name = "Avoid foo() [bar]+ (v1.0)?"
        self.assertTrue(
            updater.add_pattern(
                make_pattern(
                    name=special_name,
                    description="old desc",
                    occurrences=1,
                    confidence=0.5,
                )
            )
        )
        self.assertTrue(
            updater.add_pattern(
                make_pattern(
                    name=special_name,
                    description="new desc",
                    occurrences=5,
                    confidence=0.95,
                )
            )
        )

        self.assertEqual(updater.content.count(f"### {special_name}"), 1)
        self.assertNotIn("old desc", updater.content)
        self.assertIn("new desc", updater.content)
        self.assertIn("🟢 95% (seen 5x)", updater.content)

    def test_update_existing_pattern_preserves_following_sibling_pattern(self) -> None:
        updater = PatternDocUpdater(str(self.patterns_path))
        self.assertTrue(updater.add_pattern(make_pattern(name="Alpha", description="alpha v1")))
        self.assertTrue(updater.add_pattern(make_pattern(name="Beta", description="beta v1")))
        self.assertTrue(updater.add_pattern(make_pattern(name="Beta", description="beta v2")))

        self.assertIn("### Alpha", updater.content)
        self.assertIn("alpha v1", updater.content)
        self.assertIn("beta v2", updater.content)
        self.assertNotIn("beta v1", updater.content)

    def test_recently_added_keeps_only_last_five_and_updates_metadata(self) -> None:
        updater = PatternDocUpdater(str(self.patterns_path))
        for i in range(7):
            updater.add_pattern(
                make_pattern(name=f"Pattern {i}", category=PatternCategory.WORKFLOW)
            )

        recently_start = updater.content.index("### Recently Added")
        recently_end = updater.content.index("### Recently Updated")
        recent_block = updater.content[recently_start:recently_end]
        bullet_lines = [line for line in recent_block.splitlines() if line.startswith("- ")]

        self.assertEqual(len(bullet_lines), 5)
        self.assertIn("Pattern 6", bullet_lines[0])
        self.assertIn("Pattern 2", bullet_lines[-1])
        self.assertNotIn("Pattern 0", recent_block)
        self.assertNotIn("Pattern 1", recent_block)
        self.assertNotIn("<!-- Auto-timestamp -->", updater.content)
        self.assertNotIn("<!-- Count -->", updater.content)
        self.assertRegex(updater.content, r"\*Last Updated: \d{4}-\d{2}-\d{2} \d{2}:\d{2}\*")
        # 7 added + 5 template ### headings (3 in Pattern History, 2 in Meta-Patterns)
        self.assertIn("*Total Patterns: 12*", updater.content)

    def test_get_statistics_counts_headings_categories_and_confidence_icons(self) -> None:
        updater = PatternDocUpdater(str(self.patterns_path))
        updater.add_pattern(make_pattern(name="High pat", confidence=0.95))
        updater.add_pattern(make_pattern(name="Med pat", confidence=0.75))
        updater.add_pattern(make_pattern(name="Low pat", confidence=0.4))

        stats = updater.get_statistics()
        # 3 added + 5 template ### headings (3 in Pattern History, 2 in Meta-Patterns)
        self.assertEqual(stats["total"], 8)
        self.assertEqual(stats["by_category"][PatternCategory.STYLE.value], 1)
        # Template legend has 1 of each emoji + 1 each from the 3 added patterns
        self.assertEqual(stats["by_confidence"], {"high": 2, "medium": 2, "low": 2})


if __name__ == "__main__":
    unittest.main()
