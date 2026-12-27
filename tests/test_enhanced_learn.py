"""Offline stdlib unit tests for .claude/scripts/enhanced_learn.py."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / ".claude" / "scripts" / "enhanced_learn.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("enhanced_learn", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestEnhancedLearn(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.memory_dir = Path(self.tmp.name) / "claude-learning"
        self.memory_file = self.memory_dir / "learning_memory.json"
        self.dir_patcher = mock.patch.object(self.mod, "MEMORY_DIR", self.memory_dir)
        self.file_patcher = mock.patch.object(self.mod, "MEMORY_FILE", self.memory_file)
        self.dir_patcher.start()
        self.file_patcher.start()

    def tearDown(self):
        self.file_patcher.stop()
        self.dir_patcher.stop()
        self.tmp.cleanup()

    def _read_memory(self):
        with open(self.memory_file, encoding="utf-8") as fh:
            return json.load(fh)

    def test_creates_memory_dir_and_stores_general_observation(self):
        self.assertFalse(self.memory_dir.exists())
        msg = self.mod.enhanced_learn("Remember that Tuesday deploys are quiet")
        self.assertTrue(self.memory_dir.is_dir())
        self.assertTrue(self.memory_file.is_file())
        self.assertIn("Stored observation", msg)
        self.assertIn("Total corrections in memory: 0", msg)

        memory = self._read_memory()
        self.assertEqual(memory["stats"]["total_corrections"], 0)
        self.assertEqual(len(memory["entities"]), 1)
        entity = next(iter(memory["entities"].values()))
        self.assertEqual(entity["type"], "general_observation")
        self.assertEqual(entity["content"], "Remember that Tuesday deploys are quiet")
        self.assertEqual(entity["context"], ["general"])

    def test_detects_each_correction_pattern_type(self):
        cases = [
            ("dont_do_instead", "don't skip linting, run it first"),
            ("use_instead_of", "use rg instead of grep"),
            ("preference", "I prefer concise diffs"),
            ("context_behavior", "when editing hooks, verify offline"),
            ("always_rule", "always check exit codes"),
            ("never_rule", "never force push to main"),
        ]
        for expected_type, text in cases:
            with self.subTest(expected_type=expected_type):
                if self.memory_file.exists():
                    self.memory_file.unlink()
                msg = self.mod.enhanced_learn(text)
                self.assertIn("Stored 1 correction(s)", msg)
                memory = self._read_memory()
                entities = list(memory["entities"].values())
                self.assertEqual(len(entities), 1)
                self.assertEqual(entities[0]["type"], "user_correction")
                self.assertEqual(entities[0]["correction_type"], expected_type)
                self.assertEqual(entities[0]["original_text"], text)
                self.assertEqual(entities[0]["confidence"], 0.8)
                self.assertEqual(entities[0]["applied_count"], 0)
                self.assertEqual(entities[0]["success_count"], 0)

    def test_case_insensitive_pattern_matching(self):
        msg = self.mod.enhanced_learn("NEVER commit secrets")
        self.assertIn("Stored 1 correction(s)", msg)
        entity = next(iter(self._read_memory()["entities"].values()))
        self.assertEqual(entity["correction_type"], "never_rule")
        self.assertEqual(entity["pattern"], "commit secrets")

    def test_multiple_patterns_in_single_input_increment_total_corrections(self):
        text = "Always write unit tests and never skip review"
        msg = self.mod.enhanced_learn(text)
        self.assertIn("Stored 2 correction(s)", msg)
        self.assertIn("Total corrections in memory: 2", msg)
        memory = self._read_memory()
        self.assertEqual(memory["stats"]["total_corrections"], 2)
        types = {e["correction_type"] for e in memory["entities"].values()}
        self.assertEqual(types, {"always_rule", "never_rule"})
        ids = list(memory["entities"].keys())
        self.assertEqual(len(ids), len(set(ids)))

    def test_context_detection_keywords_and_general_fallback(self):
        cases = [
            ("urgent", "Need a quick note"),
            ("quality", "Be thorough on docs"),
            ("coding", "Keep the function pure"),
            ("review", "Check the PR description"),
            ("workflow", "Run this command before commit"),
            ("general", "Plain neutral note"),
        ]
        for expected_ctx, text in cases:
            with self.subTest(expected_ctx=expected_ctx):
                if self.memory_file.exists():
                    self.memory_file.unlink()
                self.mod.enhanced_learn(text)
                entity = next(iter(self._read_memory()["entities"].values()))
                self.assertIn(expected_ctx, entity["context"])

    def test_multiple_contexts_detected_together(self):
        self.mod.enhanced_learn("Quick PR review of the test code before commit")
        entity = next(iter(self._read_memory()["entities"].values()))
        self.assertEqual(
            entity["context"],
            ["urgent", "coding", "review", "workflow"],
        )

    def test_appends_to_existing_memory_and_preserves_prior_entities(self):
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        existing = {
            "entities": {
                "prior_1": {
                    "id": "prior_1",
                    "type": "general_observation",
                    "content": "existing",
                }
            },
            "relations": [{"from": "a", "to": "b"}],
            "stats": {"total_corrections": 3},
        }
        self.memory_file.write_text(json.dumps(existing), encoding="utf-8")

        msg = self.mod.enhanced_learn("always keep tests offline")
        self.assertIn("Total corrections in memory: 4", msg)
        memory = self._read_memory()
        self.assertIn("prior_1", memory["entities"])
        self.assertEqual(memory["relations"], [{"from": "a", "to": "b"}])
        self.assertEqual(memory["stats"]["total_corrections"], 4)
        self.assertEqual(len(memory["entities"]), 2)

    def test_recovers_from_corrupted_json(self):
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.memory_file.write_text("{not valid json", encoding="utf-8")

        msg = self.mod.enhanced_learn("always recover cleanly")
        self.assertIn("Stored 1 correction(s)", msg)
        self.assertIn("Total corrections in memory: 1", msg)
        memory = self._read_memory()
        self.assertEqual(memory["stats"]["total_corrections"], 1)
        self.assertEqual(memory["relations"], [])

    def test_recovers_from_missing_entities_key(self):
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.memory_file.write_text(json.dumps({"stats": {"total_corrections": 9}}), encoding="utf-8")

        msg = self.mod.enhanced_learn("never assume keys exist")
        self.assertIn("Total corrections in memory: 1", msg)
        memory = self._read_memory()
        self.assertEqual(memory["stats"]["total_corrections"], 1)
        self.assertEqual(len(memory["entities"]), 1)

    def test_recovers_from_missing_stats_key(self):
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.memory_file.write_text(
            json.dumps({"entities": {"old": {"id": "old"}}}), encoding="utf-8"
        )

        msg = self.mod.enhanced_learn("always initialize stats")
        self.assertIn("Total corrections in memory: 1", msg)
        memory = self._read_memory()
        self.assertIn("old", memory["entities"])
        self.assertEqual(memory["stats"]["total_corrections"], 1)

    def test_cli_usage_message_without_args(self):
        env = dict(os.environ, HOME=self.tmp.name)
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_PATH)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Usage: python enhanced_learn.py", proc.stdout)

    def test_cli_stores_content_in_isolated_home(self):
        env = dict(os.environ, HOME=self.tmp.name)
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "always", "isolate", "tests"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Stored 1 correction(s)", proc.stdout)
        cli_memory_file = Path(self.tmp.name) / ".cache" / "claude-learning" / "learning_memory.json"
        self.assertTrue(cli_memory_file.is_file())
        data = json.loads(cli_memory_file.read_text(encoding="utf-8"))
        self.assertEqual(data["stats"]["total_corrections"], 1)
        entity = next(iter(data["entities"].values()))
        self.assertEqual(entity["original_text"], "always isolate tests")


if __name__ == "__main__":
    unittest.main()
