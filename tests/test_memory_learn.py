"""Offline unit tests for .claude/scripts/memory_learn.py."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parents[1] / ".claude" / "scripts" / "memory_learn.py"


def _load_memory_learn():
    spec = importlib.util.spec_from_file_location("memory_learn_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ml = _load_memory_learn()


class MemoryLearnTestBase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.mem_dir = Path(self.tmpdir.name) / "nested" / "claude-learning"
        self.mem_file = self.mem_dir / "learning_memory.json"
        self._dir_patch = mock.patch.object(ml, "MEMORY_DIR", self.mem_dir)
        self._file_patch = mock.patch.object(ml, "MEMORY_FILE", self.mem_file)
        self._dir_patch.start()
        self._file_patch.start()

    def tearDown(self):
        self._file_patch.stop()
        self._dir_patch.stop()
        self.tmpdir.cleanup()


class TestMemoryStorage(MemoryLearnTestBase):
    def test_ensure_memory_dir_creates_nested_directory(self):
        self.assertFalse(self.mem_dir.exists())
        ml.ensure_memory_dir()
        self.assertTrue(self.mem_dir.is_dir())
        # Calling again is idempotent.
        ml.ensure_memory_dir()
        self.assertTrue(self.mem_dir.is_dir())

    def test_load_memory_returns_default_structure_when_missing(self):
        data = ml.load_memory()
        self.assertEqual(data["entities"], {})
        self.assertEqual(data["relations"], [])
        self.assertEqual(data["corrections"], [])
        self.assertEqual(data["metadata"]["version"], "1.0")
        self.assertIn("created", data["metadata"])
        self.assertTrue(self.mem_dir.is_dir())

    def test_load_memory_reads_existing_valid_json(self):
        expected = {
            "entities": {"e1": {"id": "e1", "type": "general_observation"}},
            "relations": [],
            "corrections": [],
            "metadata": {"created": "2026-01-01T00:00:00", "version": "1.0"},
        }
        ml.save_memory(expected)
        self.assertEqual(ml.load_memory(), expected)

    def test_load_memory_recovers_from_corrupt_json(self):
        self.mem_dir.mkdir(parents=True, exist_ok=True)
        self.mem_file.write_text("{not valid json", encoding="utf-8")
        data = ml.load_memory()
        self.assertEqual(data["entities"], {})
        self.assertEqual(data["corrections"], [])
        self.assertEqual(data["metadata"]["version"], "1.0")

    def test_load_memory_recovers_from_oserror(self):
        self.mem_dir.mkdir(parents=True, exist_ok=True)
        self.mem_file.write_text("{}", encoding="utf-8")
        with mock.patch("builtins.open", side_effect=OSError("permission denied")):
            data = ml.load_memory()
        self.assertEqual(data["entities"], {})
        self.assertEqual(data["relations"], [])

    def test_save_memory_creates_dir_and_writes_indented_json(self):
        payload = {"entities": {}, "relations": [], "corrections": [], "metadata": {"version": "1.0"}}
        ml.save_memory(payload)
        raw = self.mem_file.read_text(encoding="utf-8")
        self.assertIn("\n  ", raw)
        self.assertEqual(json.loads(raw), payload)


class TestDetectCorrectionPatterns(unittest.TestCase):
    def test_empty_and_non_matching_text(self):
        self.assertEqual(ml.detect_correction_patterns(""), [])
        self.assertEqual(ml.detect_correction_patterns("Just a plain note about coffee."), [])

    def test_all_eight_pattern_types_detected(self):
        cases = [
            ("Don't use global imports, use module imports", "dont_do_instead", 2),
            ("Use pathlib instead of os.path", "use_instead_of", 2),
            ("I prefer concise diffs", "preference", 1),
            ("When urgent, keep fixes small", "context_behavior", 2),
            ("Always run unit tests", "always_rule", 1),
            ("Never force push main", "never_rule", 1),
            ("Actually, use UTC timestamps", "correction", 1),
            ("That was wrong, it should be 42", "mistake_fix", 1),
        ]
        for text, expected_type, expected_tuple_len in cases:
            with self.subTest(expected_type=expected_type):
                matches = ml.detect_correction_patterns(text)
                types = [m["type"] for m in matches]
                self.assertIn(expected_type, types)
                entry = next(m for m in matches if m["type"] == expected_type)
                self.assertIsInstance(entry["match"], tuple)
                self.assertEqual(len(entry["match"]), expected_tuple_len)
                self.assertEqual(entry["original_text"], text)
                self.assertEqual(entry["confidence"], 0.8)

    def test_multiple_patterns_in_single_text(self):
        text = "Always test locally and never skip code review"
        matches = ml.detect_correction_patterns(text)
        types = {m["type"] for m in matches}
        self.assertEqual(types, {"always_rule", "never_rule"})


class TestDetectContext(unittest.TestCase):
    def test_general_fallback_when_no_indicators_match(self):
        self.assertEqual(ml.detect_context("hello world"), ["general"])
        self.assertEqual(ml.detect_context(""), ["general"])

    def test_case_insensitive_single_and_multiple_contexts(self):
        self.assertEqual(ml.detect_context("Please write a README"), ["documentation"])
        # "test" appears in both coding and testing keyword lists.
        contexts = ml.detect_context("URGENT: run a thorough PR test")
        self.assertIn("urgent", contexts)
        self.assertIn("quality", contexts)
        self.assertIn("review", contexts)
        self.assertIn("coding", contexts)
        self.assertIn("testing", contexts)
        self.assertNotIn("general", contexts)

    def test_workflow_keyword(self):
        self.assertEqual(ml.detect_context("Follow this step"), ["workflow"])


class TestStoreAndQuery(MemoryLearnTestBase):
    def test_store_correction_local_persists_entity_and_relation(self):
        correction = {
            "type": "preference",
            "match": ("short replies",),
            "original_text": "I prefer short replies",
            "confidence": 0.8,
        }
        entity_id = ml.store_correction_local(correction, ["workflow"])
        self.assertTrue(entity_id.startswith("correction_"))

        memory = ml.load_memory()
        self.assertIn(entity_id, memory["entities"])
        self.assertIn(entity_id, memory["corrections"])
        entity = memory["entities"][entity_id]
        self.assertEqual(entity["type"], "user_correction")
        self.assertEqual(entity["correction_type"], "preference")
        self.assertEqual(entity["pattern"], ["short replies"])
        self.assertEqual(entity["context"], ["workflow"])
        self.assertEqual(entity["applied_count"], 0)
        self.assertEqual(entity["success_count"], 0)

        self.assertEqual(len(memory["relations"]), 1)
        rel = memory["relations"][0]
        self.assertEqual(rel["from"], "jleechan2015")
        self.assertEqual(rel["to"], entity_id)
        self.assertEqual(rel["type"], "corrected_with")

    def test_store_observation_local_does_not_add_corrections_or_relations(self):
        entity_id = ml.store_observation_local("Builds take ~2m", ["workflow"])
        self.assertTrue(entity_id.startswith("observation_"))
        memory = ml.load_memory()
        entity = memory["entities"][entity_id]
        self.assertEqual(entity["type"], "general_observation")
        self.assertEqual(entity["content"], "Builds take ~2m")
        self.assertEqual(memory["corrections"], [])
        self.assertEqual(memory["relations"], [])

    def test_query_relevant_patterns_respects_context_and_confidence_threshold(self):
        memory = {
            "entities": {
                "high": {
                    "id": "high",
                    "type": "user_correction",
                    "correction_type": "always_rule",
                    "context": ["coding", "testing"],
                    "confidence": 0.61,
                },
                "boundary": {
                    "id": "boundary",
                    "type": "user_correction",
                    "correction_type": "never_rule",
                    "context": ["coding"],
                    "confidence": 0.6,
                },
                "other_ctx": {
                    "id": "other_ctx",
                    "type": "user_correction",
                    "correction_type": "preference",
                    "context": ["documentation"],
                    "confidence": 0.95,
                },
                "obs": {
                    "id": "obs",
                    "type": "general_observation",
                    "context": ["coding"],
                    "confidence": 1.0,
                },
            },
            "relations": [],
            "corrections": ["high", "boundary", "other_ctx"],
            "metadata": {"version": "1.0"},
        }
        ml.save_memory(memory)
        results = ml.query_relevant_patterns(["coding"], _action_type="ignored")
        self.assertEqual([r["id"] for r in results], ["high"])


class TestUpdateAndApply(MemoryLearnTestBase):
    def test_update_pattern_confidence_clamps_and_tracks_counts(self):
        eid = ml.store_correction_local(
            {"type": "always_rule", "match": ("x",), "original_text": "always x", "confidence": 0.8},
            ["coding"],
        )
        # Positive adjustment clamps at 1.0 and increments both counters.
        ml.update_pattern_confidence(eid, 0.5)
        ent = ml.load_memory()["entities"][eid]
        self.assertEqual(ent["confidence"], 1.0)
        self.assertEqual(ent["success_count"], 1)
        self.assertEqual(ent["applied_count"], 1)
        self.assertIn("last_updated", ent)

        # Negative adjustment increments applied_count only.
        ml.update_pattern_confidence(eid, -0.3)
        ent = ml.load_memory()["entities"][eid]
        self.assertAlmostEqual(ent["confidence"], 0.7)
        self.assertEqual(ent["success_count"], 1)
        self.assertEqual(ent["applied_count"], 2)

        # Large negative adjustment clamps at 0.0.
        ml.update_pattern_confidence(eid, -2.0)
        ent = ml.load_memory()["entities"][eid]
        self.assertEqual(ent["confidence"], 0.0)
        self.assertEqual(ent["applied_count"], 3)

    def test_update_pattern_confidence_missing_entity_is_noop(self):
        ml.save_memory({"entities": {}, "relations": [], "corrections": [], "metadata": {}})
        ml.update_pattern_confidence("does_not_exist", 0.1)
        self.assertEqual(ml.load_memory()["entities"], {})

    def test_enhanced_learn_stores_correction_or_observation(self):
        obs_out = ml.enhanced_learn("plain observation text")
        self.assertIn("Stored observation", obs_out)
        self.assertIn("Total corrections in memory: 0", obs_out)

        corr_out = ml.enhanced_learn("Always run tests before committing")
        self.assertIn("Stored correction: always_rule", corr_out)
        self.assertIn("Total corrections in memory: 1", corr_out)

        stats = ml.get_memory_stats()
        self.assertEqual(stats["total_entities"], 2)
        self.assertEqual(stats["corrections"], 1)
        self.assertEqual(stats["observations"], 1)
        self.assertEqual(stats["relations"], 1)

    def test_apply_memory_patterns_empty_and_populated(self):
        self.assertIn("No relevant patterns found", ml.apply_memory_patterns(["coding"]))

        ml.store_correction_local(
            {"type": "never_rule", "match": ("skip",), "original_text": "never skip", "confidence": 0.8},
            ["review"],
        )
        output = ml.apply_memory_patterns(["review"])
        self.assertIn("Applying learned patterns:", output)
        self.assertIn("Type: never_rule, Confidence: 0.8", output)


if __name__ == "__main__":
    unittest.main()
