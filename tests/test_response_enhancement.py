"""Offline stdlib unit tests for .claude/scripts/response_enhancement.py."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / ".claude" / "scripts" / "response_enhancement.py"


def _load_module(mock_engine_cls: type):
    """Load response_enhancement.py with a stubbed context_aware_memory module."""
    stub_mod = types.ModuleType("context_aware_memory")
    stub_mod.MemoryQueryEngine = mock_engine_cls

    spec = importlib.util.spec_from_file_location("response_enhancement", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"context_aware_memory": stub_mod}):
        spec.loader.exec_module(module)
    return module


class _FakeEngine:
    def __init__(self, result: dict | None = None):
        self.result = result or {
            "consultation_needed": False,
            "context_analysis": {"consultation_priority": "low"},
            "patterns_found": [],
            "memory_insights": [],
            "confidence_weighted_suggestions": [],
        }
        self.calls: list[str] = []

    def query_relevant_patterns(self, user_message: str) -> dict:
        self.calls.append(user_message)
        return self.result


def _make_memory_result(
    *,
    consultation_needed: bool = True,
    priority: str = "high",
    patterns: list[dict] | None = None,
    insights: list[str] | None = None,
    suggestions: list[dict] | None = None,
) -> dict:
    return {
        "consultation_needed": consultation_needed,
        "context_analysis": {"consultation_priority": priority},
        "patterns_found": patterns if patterns is not None else [],
        "memory_insights": insights if insights is not None else [],
        "confidence_weighted_suggestions": suggestions if suggestions is not None else [],
    }


class TestResponseEnhancer(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module(_FakeEngine)
        self.enhancer = self.mod.ResponseEnhancer()

    def test_no_consultation_needed_returns_base_response_unchanged(self):
        self.enhancer.memory_engine = _FakeEngine(
            _make_memory_result(consultation_needed=False, priority="low")
        )
        res = self.enhancer.enhance_response_with_memory("hello", "Base reply")
        self.assertFalse(res["memory_consultation_performed"])
        self.assertEqual(res["enhanced_response"], "Base reply")
        self.assertEqual(res["patterns_applied"], [])
        self.assertEqual(res["behavioral_modifications"], [])
        self.assertEqual(res["response_metadata"]["patterns_found"], 0)
        self.assertEqual(res["response_metadata"]["consultation_priority"], "low")

    def test_consultation_needed_no_patterns_show_process_true(self):
        self.enhancer.memory_engine = _FakeEngine(
            _make_memory_result(consultation_needed=True, priority="medium")
        )
        res = self.enhancer.enhance_response_with_memory("review code", "Looks fine")
        self.assertTrue(res["memory_consultation_performed"])
        self.assertIn(
            self.enhancer.response_templates["memory_consultation_header"],
            res["enhanced_response"],
        )
        self.assertIn("Looks fine", res["enhanced_response"])
        self.assertIn(
            self.enhancer.response_templates["memory_insights_none"],
            res["enhanced_response"],
        )
        self.assertNotIn("Response Enhancement Metadata", res["enhanced_response"])

    def test_consultation_needed_no_patterns_show_process_false(self):
        self.enhancer.memory_engine = _FakeEngine(
            _make_memory_result(consultation_needed=True, priority="medium")
        )
        res = self.enhancer.enhance_response_with_memory(
            "review code", "Looks fine", show_process=False
        )
        self.assertTrue(res["memory_consultation_performed"])
        self.assertEqual(res["enhanced_response"], "Looks fine")

    def test_consultation_with_patterns_and_metadata_show_process_true(self):
        patterns = [
            {
                "id": "p1",
                "correction_type": "use_instead",
                "pattern": ["os.path", "pathlib"],
                "confidence": 0.9,
                "relevance_score": 0.85,
            },
            {
                "id": "p2",
                "correction_type": "dont_do_instead",
                "pattern": "global state → local state",
                "confidence": 0.75,
                "relevance_score": 0.7,
            },
            {
                "id": "p3",
                "correction_type": "preference",
                "pattern": "concise diffs",
                "confidence": 0.65,
                "relevance_score": 0.6,
            },
            {
                "id": "p4",
                "correction_type": "always_rule",
                "pattern": "run tests",
                "confidence": 0.95,
                "relevance_score": 0.9,
            },
        ]
        suggestions = [
            {"type": "use_instead", "recommendation": "Use pathlib", "confidence": 0.9, "combined_score": 0.85},
            {"type": "preference", "recommendation": "Keep diffs small", "confidence": 0.7, "combined_score": 0.65},
            {"type": "always_rule", "recommendation": "Low score ignored", "confidence": 0.5, "combined_score": 0.6},
        ]
        self.enhancer.memory_engine = _FakeEngine(
            _make_memory_result(
                consultation_needed=True,
                priority="high",
                patterns=patterns,
                insights=["- Insight 1", "- Insight 2"],
                suggestions=suggestions,
            )
        )
        res = self.enhancer.enhance_response_with_memory("refactor", "Done.")
        self.assertEqual(len(res["patterns_applied"]), 4)
        self.assertEqual(len(res["behavioral_modifications"]), 2)
        text = res["enhanced_response"]
        self.assertIn("- Insight 1", text)
        self.assertIn("- Patterns Applied: 4", text)
        self.assertIn("- Behavioral Modifications: 2", text)
        # Metadata caps shown applied patterns at top 3
        self.assertIn("Use: pathlib", text)
        self.assertIn("Avoid: global state", text)
        self.assertIn("Apply preference: concise diffs", text)
        self.assertNotIn("Always: run tests", text)

    def test_consultation_with_patterns_show_process_false_still_applies_mods(self):
        patterns = [{"id": "p1", "correction_type": "always_rule", "pattern": "verify", "confidence": 0.9}]
        suggestions = [
            {"type": "always_rule", "recommendation": "Always verify", "confidence": 0.9, "combined_score": 0.9}
        ]
        self.enhancer.memory_engine = _FakeEngine(
            _make_memory_result(patterns=patterns, suggestions=suggestions)
        )
        res = self.enhancer.enhance_response_with_memory(
            "deploy", "Ready", show_process=False
        )
        self.assertEqual(res["enhanced_response"], "Ready")
        self.assertEqual(len(res["patterns_applied"]), 1)
        self.assertEqual(len(res["behavioral_modifications"]), 1)

    def test_default_priority_when_missing_from_context_analysis(self):
        self.enhancer.memory_engine = _FakeEngine(
            {
                "consultation_needed": False,
                "context_analysis": {},
                "patterns_found": [],
                "memory_insights": [],
                "confidence_weighted_suggestions": [],
            }
        )
        res = self.enhancer.enhance_response_with_memory("hi", "")
        self.assertEqual(res["response_metadata"]["consultation_priority"], "low")

    def test_add_memory_consultation_header_empty_and_nonempty(self):
        header = self.enhancer.response_templates["memory_consultation_header"]
        self.assertEqual(self.enhancer._add_memory_consultation_header(""), header)
        self.assertEqual(
            self.enhancer._add_memory_consultation_header("Body"),
            f"{header}\n\nBody",
        )

    def test_generate_insights_section_empty_and_nonempty(self):
        found = self.enhancer.response_templates["memory_insights_found"]
        self.assertEqual(
            self.enhancer._generate_insights_section({"memory_insights": []}),
            found,
        )
        self.assertEqual(
            self.enhancer._generate_insights_section({"memory_insights": ["a", "b"]}),
            f"{found}\na\nb",
        )

    def test_determine_application_rule_all_types_and_list_variants(self):
        cases = [
            ({"correction_type": "dont_do_instead", "pattern": "foo → bar"}, "Avoid: foo"),
            ({"correction_type": "dont_do_instead", "pattern": "foo"}, "Avoid: foo"),
            ({"correction_type": "use_instead", "pattern": ["old", "new"]}, "Use: new"),
            ({"correction_type": "use_instead", "pattern": "only_new"}, "Use: only_new"),
            ({"correction_type": "preference", "pattern": "short"}, "Apply preference: short"),
            ({"correction_type": "context_behavior", "pattern": "urgent"}, "Context-specific: urgent"),
            ({"correction_type": "always_rule", "pattern": "test"}, "Always: test"),
            ({"correction_type": "never_rule", "pattern": "force push"}, "Never: force push"),
            ({"correction_type": "custom", "pattern": "x"}, "Apply: x"),
            ({}, "Apply: "),
        ]
        for pattern, expected in cases:
            with self.subTest(pattern=pattern):
                self.assertEqual(
                    self.enhancer._determine_application_rule(pattern, {}),
                    expected,
                )

    def test_suggest_behavioral_change_confidence_boundaries_and_types(self):
        self.assertIn(
            "(strongly learned)",
            self.enhancer._suggest_behavioral_change({"correction_type": "always_rule", "confidence": 0.81}),
        )
        self.assertIn(
            "(moderately learned)",
            self.enhancer._suggest_behavioral_change({"correction_type": "always_rule", "confidence": 0.8}),
        )
        self.assertIn(
            "(moderately learned)",
            self.enhancer._suggest_behavioral_change({"correction_type": "never_rule", "confidence": 0.61}),
        )
        self.assertIn(
            "(lightly learned)",
            self.enhancer._suggest_behavioral_change({"correction_type": "never_rule", "confidence": 0.6}),
        )
        self.assertEqual(
            self.enhancer._suggest_behavioral_change({"correction_type": "other", "confidence": 0.2}),
            "Apply pattern (lightly learned)",
        )

    def test_generate_behavioral_modifications_priority_thresholds(self):
        suggestions = [
            {"type": "preference", "recommendation": "r1", "confidence": 0.5, "combined_score": 0.6},
            {"type": "preference", "recommendation": "r2", "confidence": 0.75, "combined_score": 0.8},
            {"type": "always_rule", "recommendation": "r3", "confidence": 0.9, "combined_score": 0.81},
        ]
        mods = self.enhancer._generate_behavioral_modifications(suggestions)
        self.assertEqual(len(mods), 2)
        self.assertEqual(mods[0]["application_priority"], "medium")
        self.assertEqual(mods[0]["description"], "r2")
        self.assertEqual(mods[1]["application_priority"], "high")
        self.assertEqual(mods[1]["description"], "r3")

    def test_generate_behavioral_instruction_high_vs_low_confidence(self):
        high = self.enhancer._generate_behavioral_instruction(
            {"type": "dont_do_instead", "confidence": 0.85}
        )
        low = self.enhancer._generate_behavioral_instruction(
            {"type": "dont_do_instead", "confidence": 0.8}
        )
        unknown = self.enhancer._generate_behavioral_instruction(
            {"type": "unrecognized", "confidence": 0.95}
        )
        self.assertIn("Immediately check", high)
        self.assertIn("Consider avoiding", low)
        self.assertEqual(unknown, "Apply this learned pattern")


class TestConversationMemoryIntegrator(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.home_patcher = mock.patch.object(
            Path, "home", return_value=Path(self.tmpdir.name)
        )
        self.home_patcher.start()
        self.addCleanup(self.home_patcher.stop)
        self.mod = _load_module(_FakeEngine)

    def test_load_session_creates_default_when_missing(self):
        integrator = self.mod.ConversationMemoryIntegrator()
        self.assertEqual(integrator.session_data["memory_consultations"], 0)
        self.assertEqual(integrator.session_data["patterns_applied"], 0)
        self.assertEqual(integrator.session_data["behavioral_modifications"], 0)
        self.assertEqual(integrator.session_data["consultation_log"], [])
        self.assertTrue(integrator.session_file.parent.exists())

    def test_load_session_reads_existing_valid_json(self):
        session_dir = Path(self.tmpdir.name) / ".cache" / "claude-learning"
        session_dir.mkdir(parents=True, exist_ok=True)
        session_file = session_dir / "memory_integration_session.json"
        saved = {
            "session_start": datetime.now().isoformat(),
            "memory_consultations": 3,
            "patterns_applied": 5,
            "behavioral_modifications": 2,
            "consultation_log": [],
        }
        session_file.write_text(json.dumps(saved))

        integrator = self.mod.ConversationMemoryIntegrator()
        self.assertEqual(integrator.session_data["memory_consultations"], 3)
        self.assertEqual(integrator.session_data["patterns_applied"], 5)

    def test_load_session_recovers_from_corrupt_json(self):
        session_dir = Path(self.tmpdir.name) / ".cache" / "claude-learning"
        session_dir.mkdir(parents=True, exist_ok=True)
        session_file = session_dir / "memory_integration_session.json"
        session_file.write_text("{not valid json")

        integrator = self.mod.ConversationMemoryIntegrator()
        self.assertEqual(integrator.session_data["memory_consultations"], 0)
        self.assertEqual(integrator.session_data["consultation_log"], [])

    def test_save_session_silently_ignores_oserror(self):
        integrator = self.mod.ConversationMemoryIntegrator()
        with mock.patch("builtins.open", side_effect=OSError("disk full")):
            integrator._save_session()  # must not raise

    def test_process_conversation_turn_truncates_and_caps_log_at_10(self):
        integrator = self.mod.ConversationMemoryIntegrator()
        integrator.response_enhancer.memory_engine = _FakeEngine(
            _make_memory_result(
                consultation_needed=True,
                priority="high",
                patterns=[{"id": "p1", "correction_type": "always_rule", "pattern": "test", "confidence": 0.9}],
                suggestions=[{"type": "always_rule", "recommendation": "Run tests", "confidence": 0.9, "combined_score": 0.9}],
            )
        )

        long_msg = "x" * 150
        for i in range(12):
            res = integrator.process_conversation_turn(
                long_msg if i == 11 else f"msg-{i}", "reply"
            )

        self.assertTrue(res["memory_applied"])
        self.assertEqual(integrator.session_data["memory_consultations"], 12)
        self.assertEqual(integrator.session_data["patterns_applied"], 12)
        self.assertEqual(integrator.session_data["behavioral_modifications"], 12)
        self.assertEqual(len(integrator.session_data["consultation_log"]), 10)
        last_entry = integrator.session_data["consultation_log"][-1]
        self.assertEqual(last_entry["user_message"], ("x" * 100) + "...")
        self.assertEqual(last_entry["user_message"].__len__(), 103)
        # First two messages (msg-0, msg-1) should have been evicted
        self.assertEqual(integrator.session_data["consultation_log"][0]["user_message"], "msg-2")
        # Verify persisted to disk
        persisted = json.loads(integrator.session_file.read_text())
        self.assertEqual(persisted["memory_consultations"], 12)

    def test_calculate_session_duration_valid_and_invalid(self):
        integrator = self.mod.ConversationMemoryIntegrator()
        integrator.session_data["session_start"] = (
            datetime.now() - timedelta(minutes=5, seconds=10)
        ).isoformat()
        self.assertEqual(integrator._calculate_session_duration(), "5 minutes")

        integrator.session_data["session_start"] = "invalid-timestamp"
        self.assertEqual(integrator._calculate_session_duration(), "unknown")

    def test_generate_report_empty_and_populated_shows_last_5(self):
        integrator = self.mod.ConversationMemoryIntegrator()
        empty_report = integrator.generate_memory_consultation_report()
        self.assertIn("Memory Integration Session Report", empty_report)
        self.assertNotIn("Recent Consultations", empty_report)

        for i in range(7):
            integrator.session_data["consultation_log"].append(
                {
                    "timestamp": f"2026-12-28T03:0{i}:00",
                    "user_message": f"turn-{i}",
                    "consultation_performed": (i % 2 == 0),
                    "patterns_found": i,
                    "priority": "high" if i % 2 == 0 else "low",
                }
            )
        report = integrator.generate_memory_consultation_report()
        self.assertIn("Recent Consultations", report)
        self.assertNotIn("turn-0", report)
        self.assertNotIn("turn-1", report)
        for i in range(2, 7):
            self.assertIn(f"turn-{i}", report)
        self.assertIn("✅", report)
        self.assertIn("❌", report)


if __name__ == "__main__":
    unittest.main()
