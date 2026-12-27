#!/usr/bin/env python3
"""Offline stdlib unit tests for conversation_learning_integration.py."""

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parent.parent / "conversation_learning_integration.py"


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "conversation_learning_integration", MODULE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _make_fake_modules(corrections_detected=0, summary="", storage_success=False):
    fake_detector_mod = types.ModuleType("auto_correction_detector")

    class FakeCorrectionDetector:
        def __init__(self):
            pass

        def detect_corrections(self, message):
            return []

    fake_detector_mod.CorrectionDetector = FakeCorrectionDetector

    fake_mem_mod = types.ModuleType("memory_auto_integration")
    captured_calls = []

    class FakeAutoCorrectionProcessor:
        def process_message_for_learning(self, message, conversation_context=None):
            captured_calls.append((message, conversation_context))
            return {
                "corrections_detected": corrections_detected,
                "summary": summary,
                "storage_success": storage_success,
            }

    fake_mem_mod.AutoCorrectionProcessor = FakeAutoCorrectionProcessor
    return fake_detector_mod, fake_mem_mod, captured_calls


class TestConversationLearningSystem(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.home_patcher = mock.patch.object(
            Path, "home", return_value=Path(self.tmpdir.name)
        )
        self.home_patcher.start()
        self.session_file = (
            Path(self.tmpdir.name)
            / ".cache"
            / "claude-learning"
            / "current_session.json"
        )

    def tearDown(self):
        self.home_patcher.stop()
        self.tmpdir.cleanup()

    def test_init_creates_cache_dir_and_default_session(self):
        system = self.mod.ConversationLearningSystem()
        self.assertTrue(self.session_file.parent.exists())
        self.assertEqual(system.session_data["messages_processed"], 0)
        self.assertEqual(system.session_data["corrections_detected"], 0)
        self.assertEqual(system.session_data["corrections_confirmed"], 0)
        self.assertTrue(system.session_data["learning_enabled"])
        self.assertFalse(system.session_data["baseline_measured"])
        self.assertEqual(system.session_data["conversation_log"], [])
        # session_start should be valid ISO timestamp
        datetime.fromisoformat(system.session_data["session_start"])

    def test_load_session_reads_existing_valid_json(self):
        self.session_file.parent.mkdir(parents=True, exist_ok=True)
        existing = {
            "session_start": "2026-01-01T10:00:00",
            "messages_processed": 7,
            "corrections_detected": 3,
            "corrections_confirmed": 2,
            "learning_enabled": True,
            "baseline_measured": False,
            "conversation_log": [{"timestamp": "2026-01-01T10:01:00", "message": "hi", "context": {}}],
        }
        self.session_file.write_text(json.dumps(existing), encoding="utf-8")

        system = self.mod.ConversationLearningSystem()
        self.assertEqual(system.session_data["messages_processed"], 7)
        self.assertEqual(system.session_data["corrections_detected"], 3)
        self.assertEqual(len(system.session_data["conversation_log"]), 1)

    def test_load_session_falls_back_on_corrupt_json(self):
        self.session_file.parent.mkdir(parents=True, exist_ok=True)
        self.session_file.write_text("{not valid json", encoding="utf-8")

        system = self.mod.ConversationLearningSystem()
        self.assertEqual(system.session_data["messages_processed"], 0)
        self.assertEqual(system.session_data["conversation_log"], [])

    def test_save_session_silently_ignores_os_error(self):
        system = self.mod.ConversationLearningSystem()
        with mock.patch("builtins.open", side_effect=OSError("disk full")):
            system._save_session()  # must not raise

    def test_process_user_message_no_corrections(self):
        system = self.mod.ConversationLearningSystem()
        det_mod, mem_mod, calls = _make_fake_modules(
            corrections_detected=0, summary="", storage_success=False
        )
        with mock.patch.dict(
            sys.modules,
            {
                "auto_correction_detector": det_mod,
                "memory_auto_integration": mem_mod,
            },
        ):
            result = system.process_user_message("looks great")

        self.assertEqual(
            result,
            {
                "learning_detected": False,
                "correction_count": 0,
                "summary": "",
                "confirmation_needed": False,
                "auto_stored": False,
            },
        )
        self.assertEqual(system.session_data["messages_processed"], 1)
        self.assertEqual(system.session_data["corrections_detected"], 0)
        self.assertEqual(system.session_data["conversation_log"][0]["message"], "looks great")
        self.assertEqual(system.session_data["conversation_log"][0]["context"], {})
        self.assertEqual(calls, [("looks great", None)])
        self.assertTrue(self.session_file.exists())

    def test_process_user_message_with_corrections_and_truncation(self):
        system = self.mod.ConversationLearningSystem()
        long_msg = "x" * 120
        det_mod, mem_mod, calls = _make_fake_modules(
            corrections_detected=2, summary="Prefer concise output", storage_success=True
        )
        with mock.patch.dict(
            sys.modules,
            {
                "auto_correction_detector": det_mod,
                "memory_auto_integration": mem_mod,
            },
        ):
            result = system.process_user_message(long_msg, {"turn": 3})

        self.assertEqual(
            result,
            {
                "learning_detected": True,
                "correction_count": 2,
                "summary": "Prefer concise output",
                "confirmation_needed": True,
                "auto_stored": True,
            },
        )
        self.assertEqual(system.session_data["messages_processed"], 1)
        self.assertEqual(system.session_data["corrections_detected"], 2)
        logged = system.session_data["conversation_log"][0]
        self.assertEqual(logged["message"], "x" * 100 + "...")
        self.assertEqual(logged["context"], {"turn": 3})
        self.assertEqual(calls, [(long_msg, {"turn": 3})])

        persisted = json.loads(self.session_file.read_text(encoding="utf-8"))
        self.assertEqual(persisted["corrections_detected"], 2)

    def test_process_user_message_exact_100_chars_not_truncated(self):
        system = self.mod.ConversationLearningSystem()
        exact_msg = "a" * 100
        det_mod, mem_mod, _ = _make_fake_modules(corrections_detected=0)
        with mock.patch.dict(
            sys.modules,
            {
                "auto_correction_detector": det_mod,
                "memory_auto_integration": mem_mod,
            },
        ):
            system.process_user_message(exact_msg)

        self.assertEqual(system.session_data["conversation_log"][0]["message"], exact_msg)

    def test_confirm_learning_true_and_false(self):
        system = self.mod.ConversationLearningSystem()
        rejected = system.confirm_learning(False, ["c1"])
        self.assertIn("rejected", rejected.lower())
        self.assertEqual(system.session_data["corrections_confirmed"], 0)
        self.assertFalse(self.session_file.exists())

        confirmed = system.confirm_learning(True, ["c1"])
        self.assertIn("confirmed", confirmed.lower())
        self.assertEqual(system.session_data["corrections_confirmed"], 1)
        persisted = json.loads(self.session_file.read_text(encoding="utf-8"))
        self.assertEqual(persisted["corrections_confirmed"], 1)

    def test_calculate_learning_rate_and_duration_edge_cases(self):
        system = self.mod.ConversationLearningSystem()
        # 0 messages -> max(1, 0) prevents ZeroDivisionError
        self.assertEqual(system._calculate_learning_rate(), 0.0)

        system.session_data["messages_processed"] = 3
        system.session_data["corrections_detected"] = 1
        self.assertEqual(system._calculate_learning_rate(), 0.333)

        system.session_data["session_start"] = (
            datetime.now() - timedelta(minutes=5, seconds=10)
        ).isoformat()
        self.assertEqual(system._get_session_duration(), "5 minutes")

        system.session_data["session_start"] = "invalid-timestamp"
        self.assertEqual(system._get_session_duration(), "unknown")

    def test_get_session_stats_reflects_state(self):
        system = self.mod.ConversationLearningSystem()
        system.session_data.update(
            {
                "messages_processed": 4,
                "corrections_detected": 2,
                "corrections_confirmed": 1,
                "baseline_measured": True,
            }
        )
        stats = system.get_session_stats()
        self.assertEqual(stats["messages_processed"], 4)
        self.assertEqual(stats["corrections_detected"], 2)
        self.assertEqual(stats["corrections_confirmed"], 1)
        self.assertEqual(stats["learning_rate"], 0.5)
        self.assertTrue(stats["baseline_measured"])
        self.assertIn("session_duration", stats)

    def test_measure_baseline_empty_and_populated(self):
        system = self.mod.ConversationLearningSystem()

        class FakeDetector:
            def detect_corrections(self, msg):
                return ["c"] * msg.count("fix")

        with mock.patch.object(
            self.mod, "CorrectionDetector", FakeDetector, create=True
        ):
            empty_res = system.measure_baseline([])
            self.assertEqual(
                empty_res,
                {
                    "baseline_corrections": 0,
                    "baseline_messages": 0,
                    "baseline_rate": 0.0,
                },
            )
            pop_res = system.measure_baseline(["fix one", "ok", "fix two fix"])
            self.assertEqual(pop_res["baseline_corrections"], 3)
            self.assertEqual(pop_res["baseline_messages"], 3)
            self.assertEqual(pop_res["baseline_rate"], 1.0)
            self.assertTrue(system.session_data["baseline_measured"])

    def test_generate_learning_report_with_improvement_and_recent_cap(self):
        system = self.mod.ConversationLearningSystem()
        system.session_data.update(
            {
                "messages_processed": 10,
                "corrections_detected": 2,
                "corrections_confirmed": 1,
                "baseline_measured": True,
                "baseline_rate": 0.5,
                "conversation_log": [
                    {
                        "timestamp": f"2026-12-27T12:00:0{i}.123456",
                        "message": f"msg-{i}",
                        "context": {},
                    }
                    for i in range(7)
                ],
            }
        )
        report = system.generate_learning_report()
        self.assertIn("**Messages Processed**: 10", report)
        self.assertIn("**Learning Rate**: 0.2 corrections/message", report)
        self.assertIn("**Baseline Rate**: 0.500 corrections/message", report)
        self.assertIn("**Improvement**: 60.0% reduction in corrections needed", report)
        self.assertNotIn("msg-0", report)
        self.assertNotIn("msg-1", report)
        for i in range(2, 7):
            self.assertIn(f"2026-12-27 12:00:0{i}: msg-{i}", report)

    def test_generate_learning_report_omits_improvement_when_not_improved(self):
        system = self.mod.ConversationLearningSystem()
        system.session_data.update(
            {
                "messages_processed": 2,
                "corrections_detected": 2,
                "baseline_measured": True,
                "baseline_rate": 0.5,
            }
        )
        report = system.generate_learning_report()
        self.assertNotIn("Improvement", report)
        self.assertNotIn("Recent Activity", report)

    def test_create_memory_enhanced_response_template_placeholders(self):
        template = self.mod.create_memory_enhanced_response_template()
        self.assertIn("{memory_insights}", template)
        self.assertIn("{main_response}", template)
        self.assertIn("{learning_detection}", template)


if __name__ == "__main__":
    unittest.main()
