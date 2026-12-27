#!/usr/bin/env python3
"""Offline stdlib unit tests for .claude/scripts/claude_md_updater.py."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / ".claude" / "scripts" / "claude_md_updater.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("claude_md_updater", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["claude_md_updater"] = module
    spec.loader.exec_module(module)
    return module


def _make_pattern(
    *,
    ptype="user_correction",
    confidence=0.95,
    applied_count=6,
    success_count=6,
    correction_type="always_rule",
    pattern="run unit tests",
    context=None,
):
    return {
        "type": ptype,
        "confidence": confidence,
        "applied_count": applied_count,
        "success_count": success_count,
        "correction_type": correction_type,
        "pattern": pattern,
        "context": context if context is not None else ["python"],
    }


class TestClaudeMdUpdater(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.memory_file = self.root / "learning_memory.json"
        self.claude_md = self.root / "CLAUDE.md"
        self.backup_dir = self.root / "backups"

        self.patches = [
            mock.patch.object(self.mod, "MEMORY_FILE", self.memory_file),
            mock.patch.object(self.mod, "CLAUDE_MD_PATH", self.claude_md),
            mock.patch.object(self.mod, "BACKUP_DIR", self.backup_dir),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _write_memory(self, entities):
        self.memory_file.write_text(json.dumps({"entities": entities}))

    def test_init_creates_backup_dir(self):
        self.assertFalse(self.backup_dir.exists())
        updater = self.mod.ClaudeMdUpdater()
        self.assertTrue(self.backup_dir.is_dir())
        self.assertEqual(updater.backup_dir, self.backup_dir)

    def test_create_backup_missing_and_existing(self):
        updater = self.mod.ClaudeMdUpdater()
        self.assertIsNone(updater.create_backup())

        self.claude_md.write_text("# Project\nInitial content\n")
        backup_path = updater.create_backup()
        self.assertIsNotNone(backup_path)
        self.assertTrue(backup_path.exists())
        self.assertEqual(backup_path.read_text(), "# Project\nInitial content\n")

    def test_get_promotable_patterns_missing_and_invalid_json(self):
        updater = self.mod.ClaudeMdUpdater()
        self.assertEqual(updater.get_promotable_patterns(), [])

        self.memory_file.write_text("{not valid json")
        self.assertEqual(updater.get_promotable_patterns(), [])

    def test_get_promotable_patterns_filters_thresholds_and_sorts(self):
        self._write_memory(
            {
                "low_conf": _make_pattern(confidence=0.89, applied_count=10, success_count=10),
                "low_apps": _make_pattern(confidence=0.99, applied_count=4, success_count=4),
                "low_rate": _make_pattern(confidence=0.99, applied_count=10, success_count=7),
                "wrong_type": _make_pattern(ptype="other", confidence=0.99, applied_count=10, success_count=10),
                "zero_apps": _make_pattern(confidence=0.99, applied_count=0, success_count=0),
                "pass_boundary": _make_pattern(confidence=0.9, applied_count=5, success_count=4),
                "pass_top": _make_pattern(confidence=0.98, applied_count=10, success_count=10),
            }
        )
        updater = self.mod.ClaudeMdUpdater()
        result = updater.get_promotable_patterns()
        self.assertEqual([item["id"] for item in result], ["pass_top", "pass_boundary"])
        self.assertAlmostEqual(result[1]["success_rate"], 0.8)

    def test_format_pattern_as_rule_all_variants(self):
        updater = self.mod.ClaudeMdUpdater()

        cases = [
            (
                _make_pattern(correction_type="dont_do_instead", pattern=["use print", "use logging"]),
                "❌ NEVER use print | ✅ ALWAYS use logging",
            ),
            (
                _make_pattern(correction_type="dont_do_instead", pattern=["only one"]),
                "📝 LEARNED RULE: ['only one'] (context: python)",
            ),
            (
                _make_pattern(correction_type="preference", pattern="concise diffs"),
                "✅ USER PREFERENCE: concise diffs",
            ),
            (
                _make_pattern(correction_type="context_behavior", pattern=["debugging", "show trace"]),
                "⚠️ CONTEXT RULE: When debugging, show trace",
            ),
            (
                _make_pattern(correction_type="context_behavior", pattern="not a list"),
                "📝 LEARNED RULE: not a list (context: python)",
            ),
            (
                _make_pattern(correction_type="always_rule", pattern="verify tests"),
                "✅ ALWAYS: verify tests",
            ),
            (
                _make_pattern(correction_type="never_rule", pattern="force push"),
                "❌ NEVER: force push",
            ),
            (
                _make_pattern(correction_type="custom", pattern="check env", context=["cli", "git"]),
                "📝 LEARNED RULE: check env (context: cli, git)",
            ),
        ]
        for pattern, expected in cases:
            with self.subTest(correction_type=pattern["correction_type"], pattern=pattern["pattern"]):
                self.assertEqual(updater.format_pattern_as_rule({"pattern": pattern}), expected)

    def test_find_insertion_point_sections_and_fallback(self):
        updater = self.mod.ClaudeMdUpdater()

        content = "# Title\n\n## Code Standards\nold standards\n\n## Testing\nold tests\n"
        start, end, section = updater.find_insertion_point(content)
        self.assertEqual(section, "coding")
        self.assertEqual(content[:start], "# Title\n\n## Code Standards")
        self.assertEqual(content[end:], "\n## Testing\nold tests\n")

        dev_content = "# Title\n\n## Development Guidelines\nbody\n"
        start, end, section = updater.find_insertion_point(dev_content)
        self.assertEqual(section, "development")
        self.assertEqual(end, len(dev_content))

        plain = "# Title\nNo matching sections.\n"
        start, end, section = updater.find_insertion_point(plain)
        self.assertEqual(section, "end")
        self.assertEqual((start, end), (len(plain), len(plain)))

    def test_update_claude_md_no_patterns_and_missing_file(self):
        updater = self.mod.ClaudeMdUpdater()
        res = updater.update_claude_md(dry_run=True)
        self.assertEqual(res["status"], "no_patterns")

        self._write_memory({"p1": _make_pattern()})
        res = updater.update_claude_md(dry_run=False)
        self.assertEqual(res["status"], "error")
        self.assertIn("not found", res["message"].lower())

    def test_update_claude_md_dry_run_leaves_files_unchanged(self):
        original = "# Doc\n\n## Testing\nkeep me\n"
        self.claude_md.write_text(original)
        self._write_memory({"p1": _make_pattern(confidence=0.95, applied_count=5, success_count=5)})

        updater = self.mod.ClaudeMdUpdater()
        res = updater.update_claude_md(dry_run=True)

        self.assertEqual(res["status"], "dry_run")
        self.assertIn("testing section", res["message"])
        self.assertEqual(len(res["new_rules"]), 1)
        self.assertTrue(Path(res["backup_path"]).exists())
        self.assertEqual(self.claude_md.read_text(), original)

        stored = json.loads(self.memory_file.read_text())
        self.assertNotIn("promoted_to_claude_md", stored["entities"]["p1"])

    def test_update_claude_md_promote_writes_rule_and_marks_memory(self):
        self.claude_md.write_text("# Doc\n\n## Testing\nold body\n\n## Next\nkeep\n")
        self._write_memory({"p1": _make_pattern(confidence=0.96, applied_count=8, success_count=8)})

        updater = self.mod.ClaudeMdUpdater()
        res = updater.update_claude_md(dry_run=False)

        self.assertEqual(res["status"], "success")
        self.assertEqual(res["rules_added"], 1)
        self.assertTrue(Path(res["backup_path"]).exists())

        updated = self.claude_md.read_text()
        self.assertIn("Learned Rules (Auto-Generated from Experience)", updated)
        self.assertIn("run unit tests", updated)
        self.assertIn("(learned: 0.96 confidence, 8 applications)", updated)
        self.assertIn("## Next\nkeep", updated)

        stored = json.loads(self.memory_file.read_text())
        p1 = stored["entities"]["p1"]
        self.assertTrue(p1["promoted_to_claude_md"])
        self.assertEqual(p1["promotion_confidence"], 0.96)
        self.assertIn("promotion_date", p1)

    def test_mark_patterns_promoted_missing_and_corrupt_memory(self):
        updater = self.mod.ClaudeMdUpdater()
        updater._mark_patterns_promoted([{"id": "p1", "confidence": 0.95}])
        self.assertFalse(self.memory_file.exists())

        self.memory_file.write_text("{corrupt")
        updater._mark_patterns_promoted([{"id": "p1", "confidence": 0.95}])
        self.assertEqual(self.memory_file.read_text(), "{corrupt")

    def test_rollback_and_list_backups(self):
        updater = self.mod.ClaudeMdUpdater()
        missing = updater.rollback_to_backup(self.root / "nonexistent.md")
        self.assertEqual(missing["status"], "error")

        b1 = self.backup_dir / "CLAUDE_md_backup_20260101_000001.md"
        b2 = self.backup_dir / "CLAUDE_md_backup_20260101_000002.md"
        ignored = self.backup_dir / "notes.txt"
        b1.write_text("old version")
        b2.write_text("newer version")
        ignored.write_text("ignore me")

        backups = updater.list_backups()
        self.assertEqual([b["timestamp"] for b in backups], ["20260101_000002", "20260101_000001"])
        self.assertEqual(backups[0]["size"], len("newer version"))

        self.claude_md.write_text("broken content")
        rb = updater.rollback_to_backup(b1)
        self.assertEqual(rb["status"], "success")
        self.assertEqual(self.claude_md.read_text(), "old version")

    def test_promote_patterns_wrapper_delegates_dry_run(self):
        res = self.mod.promote_patterns_to_claude_md(dry_run=True)
        self.assertEqual(res["status"], "no_patterns")


if __name__ == "__main__":
    unittest.main()
