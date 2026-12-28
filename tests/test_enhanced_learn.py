"""Offline stdlib unit tests for .claude/scripts/enhanced_learn.py."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / ".claude" / "scripts" / "enhanced_learn.py"


def load_module():
    spec = importlib.util.spec_from_file_location("enhanced_learn", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestEnhancedLearn(unittest.TestCase):
    def setUp(self):
        self.mod = load_module()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.memory_dir = Path(self.tmpdir.name) / "claude-learning"
        self.memory_file = self.memory_dir / "learning_memory.json"
        self._dir_patch = mock.patch.object(self.mod, "MEMORY_DIR", self.memory_dir)
        self._file_patch = mock.patch.object(self.mod, "MEMORY_FILE", self.memory_file)
        self._dir_patch.start()
        self._file_patch.start()

    def tearDown(self):
        self._file_patch.stop()
        self._dir_patch.stop()
        self.tmpdir.cleanup()

    def _read_memory(self):
        return json.loads(self.memory_file.read_text(encoding="utf-8"))

    def test_creates_memory_dir_and_stores_observation_when_no_pattern(self):
        self.assertFalse(self.memory_dir.exists())
        result = self.mod.enhanced_learn("plain note with no trigger words")
        self.assertEqual(result, "✅ Stored observation. Total corrections in memory: 0")
        self.assertTrue(self.memory_file.exists())

        data = self._read_memory()
        self.assertEqual(data["stats"]["total_corrections"], 0)
        self.assertEqual(len(data["entities"]), 1)
        entity = next(iter(data["entities"].values()))
        self.assertEqual(entity["type"], "general_observation")
        self.assertEqual(entity["content"], "plain note with no trigger words")
        self.assertEqual(entity["context"], ["general"])
        self.assertTrue(entity["id"].startswith("observation_"))

    def test_detects_dont_do_instead_pattern_case_insensitive(self):
        result = self.mod.enhanced_learn("DON'T skip checks, run the suite")
        self.assertEqual(result, "✅ Stored 1 correction(s). Total corrections in memory: 1")

        data = self._read_memory()
        entity = next(iter(data["entities"].values()))
        self.assertEqual(entity["type"], "user_correction")
        self.assertEqual(entity["correction_type"], "dont_do_instead")
        self.assertEqual(entity["pattern"], ["skip checks", "run the suite"])
        self.assertEqual(entity["confidence"], 0.8)
        self.assertEqual(entity["applied_count"], 0)
        self.assertEqual(entity["success_count"], 0)

    def test_detects_use_instead_of_pattern(self):
        # The trailing (.*?) in the regex is non-greedy, so the second capture group is empty.
        result = self.mod.enhanced_learn("use unittest instead of pytest")
        self.assertEqual(result, "✅ Stored 1 correction(s). Total corrections in memory: 1")

        data = self._read_memory()
        entity = next(iter(data["entities"].values()))
        self.assertEqual(entity["correction_type"], "use_instead_of")
        self.assertEqual(entity["pattern"], ["unittest", ""])
        self.assertIn("coding", entity["context"])

    def test_detects_preference_always_and_never_rules(self):
        cases = [
            ("I prefer short replies", "preference", "short replies"),
            ("Always run tests before commit", "always_rule", "run tests before commit"),
            ("Never force push to main", "never_rule", "force push to main"),
            ("When reviewing a PR, check diffs carefully", "context_behavior", ["reviewing a PR", "check diffs carefully"]),
        ]
        expected_total = 0
        for text, expected_type, expected_match in cases:
            expected_total += 1
            result = self.mod.enhanced_learn(text)
            self.assertEqual(
                result,
                f"✅ Stored 1 correction(s). Total corrections in memory: {expected_total}",
            )
            data = self._read_memory()
            matched = [
                e for e in data["entities"].values() if e.get("original_text") == text
            ]
            self.assertEqual(len(matched), 1)
            self.assertEqual(matched[0]["correction_type"], expected_type)
            self.assertEqual(matched[0]["pattern"], expected_match)

    def test_detects_multiple_corrections_in_single_input(self):
        text = "Always write thorough tests and never ignore quick PR review comments"
        result = self.mod.enhanced_learn(text)
        self.assertEqual(result, "✅ Stored 2 correction(s). Total corrections in memory: 2")

        data = self._read_memory()
        types = sorted(e["correction_type"] for e in data["entities"].values())
        self.assertEqual(types, ["always_rule", "never_rule"])

        contexts = next(iter(data["entities"].values()))["context"]
        self.assertEqual(set(contexts), {"urgent", "quality", "coding", "review"})

    def test_detects_all_context_categories(self):
        text = "quick thorough test PR commit"
        self.mod.enhanced_learn(text)
        data = self._read_memory()
        entity = next(iter(data["entities"].values()))
        self.assertEqual(
            entity["context"],
            ["urgent", "quality", "coding", "review", "workflow"],
        )

    def test_recovers_from_corrupt_json_memory_file(self):
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.memory_file.write_text("{not valid json", encoding="utf-8")

        result = self.mod.enhanced_learn("Always validate inputs")
        self.assertEqual(result, "✅ Stored 1 correction(s). Total corrections in memory: 1")

        data = self._read_memory()
        self.assertEqual(data["relations"], [])
        self.assertEqual(data["stats"]["total_corrections"], 1)
        self.assertEqual(len(data["entities"]), 1)

    def test_resets_when_entities_key_missing(self):
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.memory_file.write_text(json.dumps({"unexpected": True}), encoding="utf-8")

        result = self.mod.enhanced_learn("Never swallow errors")
        self.assertEqual(result, "✅ Stored 1 correction(s). Total corrections in memory: 1")
        data = self._read_memory()
        self.assertNotIn("unexpected", data)
        self.assertEqual(data["stats"]["total_corrections"], 1)

    def test_backfills_missing_stats_key(self):
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        existing = {"entities": {"obs_1": {"id": "obs_1", "type": "general_observation"}}}
        self.memory_file.write_text(json.dumps(existing), encoding="utf-8")

        result = self.mod.enhanced_learn("Always keep stats")
        self.assertEqual(result, "✅ Stored 1 correction(s). Total corrections in memory: 1")
        data = self._read_memory()
        self.assertIn("obs_1", data["entities"])
        self.assertEqual(data["stats"]["total_corrections"], 1)

    def test_cli_prints_usage_without_args(self):
        proc = subprocess.run(
            [sys.executable, str(MODULE_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Usage: python enhanced_learn.py 'learning content'", proc.stdout)


if __name__ == "__main__":
    unittest.main()
