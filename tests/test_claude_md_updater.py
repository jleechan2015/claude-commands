"""Offline stdlib unit tests for .claude/scripts/claude_md_updater.py."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / ".claude" / "scripts" / "claude_md_updater.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("claude_md_updater", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestClaudeMdUpdater(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.memory_file = self.root / "learning_memory.json"
        self.claude_md = self.root / "CLAUDE.md"
        self.backup_dir = self.root / "backups"

        self.patchers = [
            mock.patch.object(self.mod, "MEMORY_FILE", self.memory_file),
            mock.patch.object(self.mod, "CLAUDE_MD_PATH", self.claude_md),
            mock.patch.object(self.mod, "BACKUP_DIR", self.backup_dir),
        ]
        for p in self.patchers:
            p.start()

        self.updater = self.mod.ClaudeMdUpdater()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def _write_memory(self, entities):
        self.memory_file.write_text(json.dumps({"entities": entities}))

    def test_create_backup_missing_claude_md_returns_none(self):
        self.assertIsNone(self.updater.create_backup())
        self.assertEqual(list(self.backup_dir.glob("*")), [])

    def test_create_backup_copies_existing_content(self):
        self.claude_md.write_text("# Original\nRule 1\n")
        backup_path = self.updater.create_backup()
        self.assertIsNotNone(backup_path)
        self.assertTrue(backup_path.exists())
        self.assertEqual(backup_path.parent, self.backup_dir)
        self.assertTrue(backup_path.name.startswith("CLAUDE_md_backup_"))
        self.assertEqual(backup_path.read_text(), "# Original\nRule 1\n")

    def test_get_promotable_patterns_missing_or_invalid_memory(self):
        self.assertEqual(self.updater.get_promotable_patterns(), [])
        self.memory_file.write_text("{not valid json")
        self.assertEqual(self.updater.get_promotable_patterns(), [])

    def test_get_promotable_patterns_filters_and_sorts(self):
        self._write_memory(
            {
                "boundary_pass": {
                    "type": "user_correction",
                    "confidence": 0.9,
                    "applied_count": 5,
                    "success_count": 4,
                    "correction_type": "always_rule",
                    "pattern": "use ruff",
                },
                "high_conf": {
                    "type": "user_correction",
                    "confidence": 0.98,
                    "applied_count": 10,
                    "success_count": 10,
                    "correction_type": "never_rule",
                    "pattern": "skip tests",
                },
                "wrong_type": {
                    "type": "observation",
                    "confidence": 0.99,
                    "applied_count": 10,
                    "success_count": 10,
                },
                "low_conf": {
                    "type": "user_correction",
                    "confidence": 0.89,
                    "applied_count": 10,
                    "success_count": 10,
                },
                "low_apps": {
                    "type": "user_correction",
                    "confidence": 0.99,
                    "applied_count": 4,
                    "success_count": 4,
                },
                "low_rate": {
                    "type": "user_correction",
                    "confidence": 0.95,
                    "applied_count": 5,
                    "success_count": 3,
                },
                "zero_apps": {
                    "type": "user_correction",
                    "confidence": 0.99,
                    "applied_count": 0,
                    "success_count": 0,
                },
            }
        )
        results = self.updater.get_promotable_patterns()
        self.assertEqual([r["id"] for r in results], ["high_conf", "boundary_pass"])
        self.assertAlmostEqual(results[1]["success_rate"], 0.8)

    def test_format_pattern_as_rule_all_types_and_fallbacks(self):
        cases = [
            (
                {"correction_type": "dont_do_instead", "pattern": ["sleep", "wait"]},
                "❌ NEVER sleep | ✅ ALWAYS wait",
            ),
            (
                {"correction_type": "dont_do_instead", "pattern": ["only_one"], "context": ["ci"]},
                "📝 LEARNED RULE: ['only_one'] (context: ci)",
            ),
            (
                {"correction_type": "preference", "pattern": "concise diffs"},
                "✅ USER PREFERENCE: concise diffs",
            ),
            (
                {"correction_type": "context_behavior", "pattern": ["editing hooks", "run tests"]},
                "⚠️ CONTEXT RULE: When editing hooks, run tests",
            ),
            (
                {"correction_type": "context_behavior", "pattern": "not a list", "context": ["a", "b"]},
                "📝 LEARNED RULE: not a list (context: a, b)",
            ),
            (
                {"correction_type": "always_rule", "pattern": "use stdlib"},
                "✅ ALWAYS: use stdlib",
            ),
            (
                {"correction_type": "never_rule", "pattern": "force push"},
                "❌ NEVER: force push",
            ),
            (
                {"correction_type": "unknown", "pattern": "check logs", "context": ["debug"]},
                "📝 LEARNED RULE: check logs (context: debug)",
            ),
        ]
        for pattern, expected in cases:
            with self.subTest(pattern=pattern):
                self.assertEqual(
                    self.updater.format_pattern_as_rule({"pattern": pattern}),
                    expected,
                )

    def test_find_insertion_point_sections_priority_and_fallback(self):
        doc_multi = "# Title\n\n## Testing\nold test\n\n## Development Guidelines\nold dev\n\n## Notes\nkeep\n"
        start, end, section = self.updater.find_insertion_point(doc_multi)
        self.assertEqual(section, "development")
        self.assertEqual(doc_multi[start:end], "\nold dev\n")

        doc_eof = "# Title\n\n## Critical Lessons\nlesson 1"
        start, end, section = self.updater.find_insertion_point(doc_eof)
        self.assertEqual(section, "lessons")
        self.assertEqual(end, len(doc_eof))
        self.assertEqual(doc_eof[start:end], "\nlesson 1")

        doc_none = "# Title\nPlain body"
        start, end, section = self.updater.find_insertion_point(doc_none)
        self.assertEqual((start, end, section), (len(doc_none), len(doc_none), "end"))

    def test_update_claude_md_no_patterns_and_missing_file(self):
        self.assertEqual(self.updater.update_claude_md(dry_run=True)["status"], "no_patterns")

        self._write_memory(
            {
                "p1": {
                    "type": "user_correction",
                    "confidence": 0.95,
                    "applied_count": 6,
                    "success_count": 6,
                    "correction_type": "always_rule",
                    "pattern": "stay offline",
                }
            }
        )
        self.assertEqual(self.updater.update_claude_md(dry_run=True)["status"], "error")

    def test_update_claude_md_dry_run_does_not_mutate_files(self):
        original = "# Guide\n\n## Testing\nold\n\n## Footer\nkeep\n"
        self.claude_md.write_text(original)
        self._write_memory(
            {
                "p1": {
                    "type": "user_correction",
                    "confidence": 0.92,
                    "applied_count": 5,
                    "success_count": 5,
                    "correction_type": "always_rule",
                    "pattern": "run unittest",
                }
            }
        )

        result = self.updater.update_claude_md(dry_run=True)
        self.assertEqual(result["status"], "dry_run")
        self.assertIn("testing section", result["message"])
        self.assertEqual(len(result["new_rules"]), 1)
        self.assertIn("✅ ALWAYS: run unittest", result["preview"])
        self.assertTrue(Path(result["backup_path"]).exists())
        self.assertEqual(self.claude_md.read_text(), original)
        saved = json.loads(self.memory_file.read_text())
        self.assertNotIn("promoted_to_claude_md", saved["entities"]["p1"])

    def test_update_claude_md_promote_writes_and_marks_promoted(self):
        self.claude_md.write_text("# Guide\n\n## Testing\nold\n\n## Footer\nkeep\n")
        self._write_memory(
            {
                "p1": {
                    "type": "user_correction",
                    "confidence": 0.96,
                    "applied_count": 8,
                    "success_count": 8,
                    "correction_type": "never_rule",
                    "pattern": "touch main",
                }
            }
        )

        result = self.mod.promote_patterns_to_claude_md(dry_run=False)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["rules_added"], 1)

        updated = self.claude_md.read_text()
        self.assertIn("### 🧠 Learned Rules", updated)
        self.assertIn("❌ NEVER: touch main", updated)
        self.assertIn("## Footer\nkeep\n", updated)

        saved = json.loads(self.memory_file.read_text())
        self.assertTrue(saved["entities"]["p1"]["promoted_to_claude_md"])
        self.assertEqual(saved["entities"]["p1"]["promotion_confidence"], 0.96)
        self.assertIn("promotion_date", saved["entities"]["p1"])

    def test_mark_patterns_promoted_handles_missing_invalid_and_unknown_id(self):
        self.updater._mark_patterns_promoted([{"id": "missing", "confidence": 0.9}])
        self.memory_file.write_text("bad json")
        self.updater._mark_patterns_promoted([{"id": "missing", "confidence": 0.9}])

        self._write_memory({"existing": {"type": "user_correction"}})
        self.updater._mark_patterns_promoted([{"id": "unknown", "confidence": 0.95}])
        saved = json.loads(self.memory_file.read_text())
        self.assertNotIn("promoted_to_claude_md", saved["entities"]["existing"])

    def test_rollback_and_list_backups(self):
        self.assertEqual(
            self.updater.rollback_to_backup(self.backup_dir / "nope.md")["status"],
            "error",
        )
        self.assertEqual(self.updater.list_backups(), [])

        self.backup_dir.mkdir(parents=True, exist_ok=True)
        (self.backup_dir / "ignore_me.txt").write_text("nope")
        b1 = self.backup_dir / "CLAUDE_md_backup_20261201_000001.md"
        b2 = self.backup_dir / "CLAUDE_md_backup_20261202_000002.md"
        b1.write_text("version 1")
        b2.write_text("version 2")

        backups = self.updater.list_backups()
        self.assertEqual(
            [b["timestamp"] for b in backups],
            ["20261202_000002", "20261201_000001"],
        )
        self.assertEqual(backups[0]["size"], len("version 2"))

        self.claude_md.write_text("corrupted")
        res = self.updater.rollback_to_backup(b1)
        self.assertEqual(res["status"], "success")
        self.assertEqual(self.claude_md.read_text(), "version 1")


if __name__ == "__main__":
    unittest.main()
