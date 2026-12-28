"""Offline stdlib unit tests for .claude/scripts/conversation_learning_integration.py."""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / ".claude"
    / "scripts"
    / "conversation_learning_integration.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "conversation_learning_integration", MODULE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _make_fake_modules(detect_fn=None, process_fn=None):
    """Build fake auto_correction_detector and memory_auto_integration modules."""
    acd = types.ModuleType("auto_correction_detector")

    class FakeCorrectionDetector:
        def detect_corrections(self, message):
            if detect_fn is None:
                return []
            return detect_fn(message)

    acd.CorrectionDetector = FakeCorrectionDetector

    mai = types.ModuleType("memory_auto_integration")

    class FakeAutoCorrectionProcessor:
        def process_message_for_learning(self, message, context=None):
            if process_fn is None:
                return {
                    "corrections_detected": 0,
                    "summary": "",
                    "storage_success": False,
                }
            return process_fn(message, context)

    mai.AutoCorrectionProcessor = FakeAutoCorrectionProcessor
    return {
        "auto_correction_detector": acd,
        "memory_auto_integration": mai,
    }


class TestConversationLearningSystem(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.fake_home = Path(self.tmpdir.name)
        self.home_patcher = mock.patch.object(
            Path, "home", return_value=self.fake_home
        )
        self.home_patcher.start()
        self.mod = _load_module()

    def tearDown(self):
        self.home_patcher.stop()
        self.tmpdir.cleanup()

    def test_init_creates_session_dir_and_defaults(self):
        system = self.mod.ConversationLearningSystem()
        expected_file = (
            self.fake_home / ".cache" / "claude-learning" / "current_session.json"
        )
        self.assertEqual(system.session_file, expected_file)
        self.assertTrue(expected_file.parent.is_dir())
        self.assertEqual(system.baseline_corrections, [])
        self.assertEqual(system.session_data["messages_processed"], 0)
        self.assertEqual(system.session_data["corrections_detected"], 0)
        self.assertEqual(system.session_data["corrections_confirmed"], 0)
        self.assertTrue(system.session_data["learning_enabled"])
        self.assertFalse(system.session_data["baseline_measured"])
        self.assertEqual(system.session_data["conversation_log"], [])
        datetime.fromisoformat(system.session_data["session_start"])

    def test_load_session_reads_existing_valid_json(self):
        session_file = (
            self.fake_home / ".cache" / "claude-learning" / "current_session.json"
        )
        session_file.parent.mkdir(parents=True, exist_ok=True)
        existing = {
            "session_start": "2026-12-28T05:00:00",
            "messages_processed": 7,
            "corrections_detected": 3,
            "corrections_confirmed": 2,
            "learning_enabled": True,
            "baseline_measured": True,
            "baseline_rate": 0.5,
            "conversation_log": [],
        }
        session_file.write_text(json.dumps(existing), encoding="utf-8")

        system = self.mod.ConversationLearningSystem()
        self.assertEqual(system.session_data, existing)

    def test_load_session_falls_back_on_corrupt_json(self):
        session_file = (
            self.fake_home / ".cache" / "claude-learning" / "current_session.json"
        )
        session_file.parent.mkdir(parents=True, exist_ok=True)
        session_file.write_text("{not valid json", encoding="utf-8")

        system = self.mod.ConversationLearningSystem()
        self.assertEqual(system.session_data["messages_processed"], 0)
        self.assertEqual(system.session_data["conversation_log"], [])

    def test_save_session_writes_json_and_handles_errors_silently(self):
        system = self.mod.ConversationLearningSystem()
        system.session_data["messages_processed"] = 4
        system._save_session()

        saved = json.loads(system.session_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["messages_processed"], 4)

        with mock.patch("builtins.open", side_effect=OSError("disk full")):
            system._save_session()  # must not raise

    def test_process_user_message_with_correction_detected(self):
        seen = {}

        def fake_process(msg, ctx):
            seen["msg"] = msg
            seen["ctx"] = ctx
            return {
                "corrections_detected": 2,
                "summary": "Avoid inline imports",
                "storage_success": True,
            }

        fakes = _make_fake_modules(process_fn=fake_process)
        system = self.mod.ConversationLearningSystem()
        with mock.patch.dict(sys.modules, fakes):
            res = system.process_user_message("Always use top-level imports", {"k": 1})

        self.assertEqual(seen["msg"], "Always use top-level imports")
        self.assertEqual(seen["ctx"], {"k": 1})
        self.assertEqual(
            res,
            {
                "learning_detected": True,
                "correction_count": 2,
                "summary": "Avoid inline imports",
                "confirmation_needed": True,
                "auto_stored": True,
            },
        )
        self.assertEqual(system.session_data["messages_processed"], 1)
        self.assertEqual(system.session_data["corrections_detected"], 2)
        saved = json.loads(system.session_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["corrections_detected"], 2)
        self.assertEqual(saved["conversation_log"][0]["context"], {"k": 1})

    def test_process_user_message_no_correction_and_default_context(self):
        fakes = _make_fake_modules()
        system = self.mod.ConversationLearningSystem()
        with mock.patch.dict(sys.modules, fakes):
            res = system.process_user_message("Looks great!", None)

        self.assertEqual(
            res,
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
        self.assertEqual(system.session_data["conversation_log"][0]["context"], {})
        self.assertTrue(system.session_file.exists())

    def test_process_user_message_truncates_long_messages(self):
        fakes = _make_fake_modules()
        system = self.mod.ConversationLearningSystem()
        exact_100 = "a" * 100
        long_101 = "b" * 101

        with mock.patch.dict(sys.modules, fakes):
            system.process_user_message(exact_100)
            system.process_user_message(long_101)

        log = system.session_data["conversation_log"]
        self.assertEqual(log[0]["message"], exact_100)
        self.assertEqual(log[1]["message"], "b" * 100 + "...")

    def test_confirm_learning_true_and_false(self):
        system = self.mod.ConversationLearningSystem()

        rejected = system.confirm_learning(False, correction_ids=["c1"])
        self.assertIn("rejected", rejected.lower())
        self.assertEqual(system.session_data["corrections_confirmed"], 0)
        self.assertFalse(system.session_file.exists())

        confirmed = system.confirm_learning(True, correction_ids=["c1", "c2"])
        self.assertIn("confirmed", confirmed.lower())
        self.assertEqual(system.session_data["corrections_confirmed"], 1)
        saved = json.loads(system.session_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["corrections_confirmed"], 1)

    def test_calculate_learning_rate_edges(self):
        system = self.mod.ConversationLearningSystem()
        self.assertEqual(system._calculate_learning_rate(), 0.0)

        system.session_data["messages_processed"] = 3
        system.session_data["corrections_detected"] = 1
        self.assertEqual(system._calculate_learning_rate(), 0.333)

        system.session_data["messages_processed"] = 4
        system.session_data["corrections_detected"] = 2
        self.assertEqual(system._calculate_learning_rate(), 0.5)

    def test_get_session_duration_valid_and_invalid(self):
        system = self.mod.ConversationLearningSystem()
        five_mins_ago = datetime.now() - timedelta(minutes=5, seconds=10)
        system.session_data["session_start"] = five_mins_ago.isoformat()
        self.assertEqual(system._get_session_duration(), "5 minutes")

        system.session_data["session_start"] = "not-a-timestamp"
        self.assertEqual(system._get_session_duration(), "unknown")

    def test_get_session_stats_reflects_current_state(self):
        system = self.mod.ConversationLearningSystem()
        system.session_data["messages_processed"] = 4
        system.session_data["corrections_detected"] = 1
        system.session_data["corrections_confirmed"] = 1
        system.session_data["baseline_measured"] = True

        stats = system.get_session_stats()
        self.assertEqual(
            set(stats.keys()),
            {
                "session_duration",
                "messages_processed",
                "corrections_detected",
                "corrections_confirmed",
                "learning_rate",
                "baseline_measured",
            },
        )
        self.assertEqual(stats["messages_processed"], 4)
        self.assertEqual(stats["corrections_detected"], 1)
        self.assertEqual(stats["corrections_confirmed"], 1)
        self.assertEqual(stats["learning_rate"], 0.25)
        self.assertTrue(stats["baseline_measured"])

    def test_measure_baseline_missing_module_import_raises_name_error(self):
        # Current module code calls CorrectionDetector() without importing it at top level.
        system = self.mod.ConversationLearningSystem()
        with self.assertRaises(NameError):
            system.measure_baseline(["hello"])

    def test_measure_baseline_with_detector_injected(self):
        fakes = _make_fake_modules(
            detect_fn=lambda msg: ["c"] if "always" in msg.lower() else []
        )
        system = self.mod.ConversationLearningSystem()
        with mock.patch.object(
            self.mod,
            "CorrectionDetector",
            fakes["auto_correction_detector"].CorrectionDetector,
            create=True,
        ):
            empty = system.measure_baseline([])
            self.assertEqual(
                empty,
                {
                    "baseline_corrections": 0,
                    "baseline_messages": 0,
                    "baseline_rate": 0.0,
                },
            )

            res = system.measure_baseline(
                ["Always run tests", "Looks good", "Always check git diff", "Fine"]
            )

        self.assertEqual(
            res,
            {
                "baseline_corrections": 2,
                "baseline_messages": 4,
                "baseline_rate": 0.5,
            },
        )
        self.assertTrue(system.session_data["baseline_measured"])
        saved = json.loads(system.session_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["baseline_rate"], 0.5)

    def test_generate_learning_report_without_and_with_baseline(self):
        system = self.mod.ConversationLearningSystem()
        report_no_baseline = system.generate_learning_report()
        self.assertIn("**Automatic Learning Report**", report_no_baseline)
        self.assertNotIn("**Baseline Rate**", report_no_baseline)
        self.assertNotIn("**Recent Activity**", report_no_baseline)

        system.session_data["messages_processed"] = 4
        system.session_data["corrections_detected"] = 1
        system.session_data["baseline_measured"] = True
        system.session_data["baseline_rate"] = 0.5
        system.session_data["conversation_log"] = [
            {
                "timestamp": f"2026-12-28T06:0{i}:00.123456",
                "message": f"msg-{i}",
                "context": {},
            }
            for i in range(7)
        ]

        report = system.generate_learning_report()
        self.assertIn("**Baseline Rate**: 0.500 corrections/message", report)
        self.assertIn("**Improvement**: 50.0% reduction in corrections needed", report)
        self.assertIn("**Recent Activity**:", report)
        # Only last 5 entries included (msg-2..msg-6)
        self.assertNotIn("msg-0", report)
        self.assertNotIn("msg-1", report)
        self.assertIn("2026-12-28 06:02:00: msg-2", report)
        self.assertIn("2026-12-28 06:06:00: msg-6", report)

    def test_generate_learning_report_no_improvement_omits_baseline_block(self):
        system = self.mod.ConversationLearningSystem()
        system.session_data["messages_processed"] = 2
        system.session_data["corrections_detected"] = 2
        system.session_data["baseline_measured"] = True
        system.session_data["baseline_rate"] = 0.5

        report = system.generate_learning_report()
        self.assertNotIn("**Improvement**", report)
        self.assertNotIn("**Baseline Rate**", report)

    def test_create_memory_enhanced_response_template(self):
        tmpl = self.mod.create_memory_enhanced_response_template()
        rendered = tmpl.format(
            memory_insights="Insight A",
            main_response="Answer B",
            learning_detection="Detected C",
        )
        self.assertIn("Memory Consultation", rendered)
        self.assertIn("Insight A", rendered)
        self.assertIn("Answer B", rendered)
        self.assertIn("Detected C", rendered)

    def test_demo_conversation_integration_runs_end_to_end(self):
        def fake_process(msg, ctx):
            if "Always" in msg:
                return {
                    "corrections_detected": 1,
                    "summary": "Rule captured",
                    "storage_success": True,
                }
            return {
                "corrections_detected": 0,
                "summary": "",
                "storage_success": False,
            }

        fakes = _make_fake_modules(process_fn=fake_process)
        buf = io.StringIO()
        with mock.patch.dict(sys.modules, fakes), contextlib.redirect_stdout(buf):
            self.mod.demo_conversation_integration()

        output = buf.getvalue()
        self.assertIn("Conversation Learning Integration Demo", output)
        self.assertIn("Learning detected: 1 correction(s)", output)
        self.assertIn("No learning detected in this message.", output)
        self.assertIn("Final Stats:", output)


if __name__ == "__main__":
    unittest.main()
