"""Offline stdlib unit tests for .claude/scripts/memory_learn.py."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parents[1] / ".claude" / "scripts" / "memory_learn.py"


def _load_memory_learn():
    spec = importlib.util.spec_from_file_location("memory_learn", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestMemoryLearn(unittest.TestCase):
    def setUp(self):
        self.ml = _load_memory_learn()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.mem_dir = Path(self.tmpdir.name) / "claude-learning"
        self.mem_file = self.mem_dir / "learning_memory.json"
        self.dir_patcher = mock.patch.object(self.ml, "MEMORY_DIR", self.mem_dir)
        self.file_patcher = mock.patch.object(self.ml, "MEMORY_FILE", self.mem_file)
        self.dir_patcher.start()
        self.file_patcher.start()

    def tearDown(self):
        self.file_patcher.stop()
        self.dir_patcher.stop()
        self.tmpdir.cleanup()

    def test_load_memory_creates_dir_and_returns_empty_schema(self):
        data = self.ml.load_memory()
        self.assertTrue(self.mem_dir.is_dir())
        self.assertEqual(data["entities"], {})
        self.assertEqual(data["relations"], [])
        self.assertEqual(data["corrections"], [])
        self.assertEqual(data["metadata"]["version"], "1.0")
        self.assertIn("created", data["metadata"])

    def test_load_memory_recovers_from_corrupt_json(self):
        self.mem_dir.mkdir(parents=True, exist_ok=True)
        self.mem_file.write_text("{not valid json", encoding="utf-8")

        data = self.ml.load_memory()
        self.assertEqual(data["entities"], {})
        self.assertEqual(data["corrections"], [])

    def test_save_and_load_memory_roundtrip(self):
        payload = {
            "entities": {"e1": {"id": "e1", "type": "general_observation"}},
            "relations": [],
            "corrections": [],
            "metadata": {"created": "2026-01-01T00:00:00", "version": "1.0"},
        }
        self.ml.save_memory(payload)
        self.assertTrue(self.mem_file.exists())
        self.assertEqual(self.ml.load_memory(), payload)

    def test_detect_correction_patterns_all_types_and_case_insensitivity(self):
        cases = [
            ("Don't use globals, use locals", "dont_do_instead"),
            ("Use pytest instead of nose", "use_instead_of"),
            ("I prefer concise diffs", "preference"),
            ("When urgent, keep fixes small", "context_behavior"),
            ("ALWAYS run unit tests", "always_rule"),
            ("Never commit secrets", "never_rule"),
            ("Actually, use stdlib unittest", "correction"),
            ("That was wrong, it should be 42", "mistake_fix"),
        ]
        for text, expected_type in cases:
            with self.subTest(expected_type=expected_type):
                matches = self.ml.detect_correction_patterns(text)
                types = [m["type"] for m in matches]
                self.assertIn(expected_type, types)
                for m in matches:
                    self.assertIsInstance(m["match"], tuple)
                    self.assertEqual(m["original_text"], text)
                    self.assertEqual(m["confidence"], 0.8)

    def test_detect_correction_patterns_returns_empty_for_plain_observation(self):
        self.assertEqual(self.ml.detect_correction_patterns("The build finished cleanly."), [])

    def test_detect_context_categories_and_general_fallback(self):
        self.assertEqual(self.ml.detect_context("Nothing matches here"), ["general"])
        # "test" matches both coding and testing categories
        detected = self.ml.detect_context("Write a quick test for the PR docs")
        self.assertIn("urgent", detected)
        self.assertIn("coding", detected)
        self.assertIn("testing", detected)
        self.assertIn("review", detected)
        self.assertIn("documentation", detected)

    def test_store_correction_and_observation_local(self):
        correction = {
            "type": "preference",
            "match": ("structured commits",),
            "original_text": "I prefer structured commits",
            "confidence": 0.8,
        }
        cid = self.ml.store_correction_local(correction, ["workflow"])
        oid = self.ml.store_observation_local("Observed slow startup", ["general"])

        data = self.ml.load_memory()
        self.assertIn(cid, data["entities"])
        self.assertIn(cid, data["corrections"])
        self.assertEqual(data["entities"][cid]["type"], "user_correction")
        self.assertEqual(data["entities"][cid]["applied_count"], 0)
        self.assertEqual(data["entities"][cid]["success_count"], 0)
        self.assertEqual(len(data["relations"]), 1)
        self.assertEqual(data["relations"][0]["from"], "jleechan2015")
        self.assertEqual(data["relations"][0]["to"], cid)
        self.assertEqual(data["relations"][0]["type"], "corrected_with")

        self.assertIn(oid, data["entities"])
        self.assertEqual(data["entities"][oid]["type"], "general_observation")
        self.assertEqual(data["entities"][oid]["content"], "Observed slow startup")

    def test_query_relevant_patterns_respects_strict_confidence_threshold(self):
        memory = self.ml.load_memory()
        memory["entities"] = {
            "high": {"id": "high", "type": "user_correction", "context": ["coding"], "confidence": 0.61},
            "boundary": {"id": "boundary", "type": "user_correction", "context": ["coding"], "confidence": 0.6},
            "other_ctx": {"id": "other_ctx", "type": "user_correction", "context": ["docs"], "confidence": 0.9},
            "obs": {"id": "obs", "type": "general_observation", "context": ["coding"], "confidence": 0.99},
        }
        self.ml.save_memory(memory)

        matches = self.ml.query_relevant_patterns(["coding"])
        self.assertEqual([m["id"] for m in matches], ["high"])

    def test_update_pattern_confidence_clamps_and_tracks_counts(self):
        memory = self.ml.load_memory()
        memory["entities"]["c1"] = {
            "id": "c1",
            "type": "user_correction",
            "confidence": 0.8,
            "applied_count": 0,
            "success_count": 0,
        }
        self.ml.save_memory(memory)

        # Positive adjustment clamps at 1.0 and increments both counters
        self.ml.update_pattern_confidence("c1", 0.5)
        ent = self.ml.load_memory()["entities"]["c1"]
        self.assertEqual(ent["confidence"], 1.0)
        self.assertEqual(ent["success_count"], 1)
        self.assertEqual(ent["applied_count"], 1)
        self.assertIn("last_updated", ent)

        # Negative adjustment clamps at 0.0 and increments only applied_count
        self.ml.update_pattern_confidence("c1", -2.0)
        ent = self.ml.load_memory()["entities"]["c1"]
        self.assertEqual(ent["confidence"], 0.0)
        self.assertEqual(ent["success_count"], 1)
        self.assertEqual(ent["applied_count"], 2)

        # Unknown entity is a no-op
        self.ml.update_pattern_confidence("missing", 0.2)
        self.assertNotIn("missing", self.ml.load_memory()["entities"])

    def test_enhanced_learn_observation_vs_correction(self):
        obs_out = self.ml.enhanced_learn("The CI pipeline runs nightly.")
        self.assertIn("Stored observation", obs_out)
        self.assertIn("Total corrections in memory: 0", obs_out)

        corr_out = self.ml.enhanced_learn("Always run pytest before pushing.")
        self.assertIn("Stored correction: always_rule", corr_out)
        self.assertIn("Total corrections in memory: 1", corr_out)

        stats = self.ml.get_memory_stats()
        self.assertEqual(stats["total_entities"], 2)
        self.assertEqual(stats["corrections"], 1)
        self.assertEqual(stats["observations"], 1)
        self.assertEqual(stats["relations"], 1)

    def test_apply_memory_patterns_empty_and_populated(self):
        self.assertIn("No relevant patterns found", self.ml.apply_memory_patterns(["coding"]))

        memory = self.ml.load_memory()
        memory["entities"]["c1"] = {
            "id": "c1",
            "type": "user_correction",
            "correction_type": "always_rule",
            "context": ["coding"],
            "confidence": 0.85,
        }
        self.ml.save_memory(memory)

        guidance = self.ml.apply_memory_patterns(["coding"])
        self.assertIn("Applying learned patterns:", guidance)
        self.assertIn("Type: always_rule, Confidence: 0.8", guidance)

    def test_load_memory_recovers_from_oserror(self):
        self.mem_dir.mkdir(parents=True, exist_ok=True)
        self.mem_file.write_text("{}", encoding="utf-8")
        with mock.patch("builtins.open", side_effect=OSError("disk error")):
            data = self.ml.load_memory()
        self.assertEqual(data["entities"], {})
        self.assertEqual(data["relations"], [])


if __name__ == "__main__":
    unittest.main()
