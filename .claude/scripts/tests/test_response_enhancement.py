#!/usr/bin/env python3
"""Offline unit tests for .claude/scripts/response_enhancement.py."""

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "response_enhancement.py"


def _load_response_enhancement():
    """Load response_enhancement.py with a stubbed context_aware_memory module."""
    stub_mod = types.ModuleType("context_aware_memory")

    class _StubMemoryQueryEngine:
        def query_relevant_patterns(self, user_message: str) -> dict:
            return {
                "consultation_needed": False,
                "patterns_found": [],
                "memory_insights": [],
                "confidence_weighted_suggestions": [],
                "context_analysis": {"consultation_priority": "low"},
            }

    stub_mod.MemoryQueryEngine = _StubMemoryQueryEngine

    spec = importlib.util.spec_from_file_location(
        "response_enhancement_under_test", SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"context_aware_memory": stub_mod}):
        spec.loader.exec_module(module)
    return module


re_mod = _load_response_enhancement()


class TestResponseEnhancer(unittest.TestCase):
    def setUp(self):
        self.enhancer = re_mod.ResponseEnhancer()

    def test_no_consultation_needed_leaves_response_unchanged(self):
        self.enhancer.memory_engine = mock.Mock()
        self.enhancer.memory_engine.query_relevant_patterns.return_value = {
            "consultation_needed": False,
            "patterns_found": [],
            "memory_insights": [],
            "confidence_weighted_suggestions": [],
            "context_analysis": {"consultation_priority": "low"},
        }

        result = self.enhancer.enhance_response_with_memory("hello", "Base reply.")
        self.assertEqual(result["enhanced_response"], "Base reply.")
        self.assertFalse(result["memory_consultation_performed"])
        self.assertEqual(result["patterns_applied"], [])
        self.assertEqual(result["behavioral_modifications"], [])
        self.assertEqual(result["response_metadata"]["patterns_found"], 0)
        self.assertEqual(result["response_metadata"]["consultation_priority"], "low")

    def test_consultation_no_patterns_with_show_process(self):
        self.enhancer.memory_engine = mock.Mock()
        self.enhancer.memory_engine.query_relevant_patterns.return_value = {
            "consultation_needed": True,
            "patterns_found": [],
            "memory_insights": [],
            "confidence_weighted_suggestions": [],
            "context_analysis": {"consultation_priority": "medium"},
        }

        result = self.enhancer.enhance_response_with_memory("help me", "Base.")
        self.assertTrue(result["memory_consultation_performed"])
        self.assertIn(
            self.enhancer.response_templates["memory_consultation_header"],
            result["enhanced_response"],
        )
        self.assertIn(
            self.enhancer.response_templates["memory_insights_none"],
            result["enhanced_response"],
        )
        self.assertIn("Base.", result["enhanced_response"])

    def test_consultation_with_patterns_and_metadata_cap(self):
        patterns = [
            {
                "id": f"p{i}",
                "correction_type": "use_instead",
                "pattern": f"old{i} → new{i}",
                "confidence": 0.9,
                "relevance_score": 0.85,
            }
            for i in range(4)
        ]
        suggestions = [
            {
                "type": "use_instead",
                "recommendation": "Use new0",
                "confidence": 0.9,
                "combined_score": 0.85,
            },
            {
                "type": "preference",
                "recommendation": "Low score skipped",
                "confidence": 0.4,
                "combined_score": 0.5,
            },
        ]
        self.enhancer.memory_engine = mock.Mock()
        self.enhancer.memory_engine.query_relevant_patterns.return_value = {
            "consultation_needed": True,
            "patterns_found": patterns,
            "memory_insights": ["- Insight A"],
            "confidence_weighted_suggestions": suggestions,
            "context_analysis": {"consultation_priority": "high"},
        }

        result = self.enhancer.enhance_response_with_memory(
            "refactor code", "Answer", show_process=True
        )
        self.assertEqual(len(result["patterns_applied"]), 4)
        self.assertEqual(len(result["behavioral_modifications"]), 1)
        enhanced = result["enhanced_response"]
        self.assertIn("Insight A", enhanced)
        self.assertIn("Use: new0 (confidence: 0.9)", enhanced)
        self.assertIn("Use: new2 (confidence: 0.9)", enhanced)
        self.assertNotIn("Use: new3", enhanced)
        self.assertIn("Context Priority: high", enhanced)

    def test_consultation_with_patterns_show_process_false(self):
        self.enhancer.memory_engine = mock.Mock()
        self.enhancer.memory_engine.query_relevant_patterns.return_value = {
            "consultation_needed": True,
            "patterns_found": [
                {
                    "id": "p1",
                    "correction_type": "always_rule",
                    "pattern": "run tests",
                    "confidence": 0.88,
                    "relevance_score": 0.9,
                }
            ],
            "memory_insights": ["- Run tests"],
            "confidence_weighted_suggestions": [
                {
                    "type": "always_rule",
                    "recommendation": "Always run tests",
                    "confidence": 0.88,
                    "combined_score": 0.88,
                }
            ],
            "context_analysis": {"consultation_priority": "high"},
        }

        result = self.enhancer.enhance_response_with_memory(
            "push code", "Done.", show_process=False
        )
        self.assertEqual(result["enhanced_response"], "Done.")
        self.assertEqual(len(result["patterns_applied"]), 1)
        self.assertEqual(len(result["behavioral_modifications"]), 1)

    def test_add_memory_consultation_header_empty_and_non_empty(self):
        header = self.enhancer.response_templates["memory_consultation_header"]
        self.assertEqual(self.enhancer._add_memory_consultation_header(""), header)
        self.assertEqual(
            self.enhancer._add_memory_consultation_header("Body"),
            f"{header}\n\nBody",
        )

    def test_determine_application_rule_variants(self):
        self.assertEqual(
            self.enhancer._determine_application_rule(
                {"correction_type": "dont_do_instead", "pattern": "bad → good"}, {}
            ),
            "Avoid: bad",
        )
        self.assertEqual(
            self.enhancer._determine_application_rule(
                {"correction_type": "use_instead", "pattern": ["old", "new"]}, {}
            ),
            "Use: new",
        )
        self.assertEqual(
            self.enhancer._determine_application_rule(
                {"correction_type": "preference", "pattern": "concise"}, {}
            ),
            "Apply preference: concise",
        )
        self.assertEqual(
            self.enhancer._determine_application_rule(
                {"correction_type": "context_behavior", "pattern": "check logs"}, {}
            ),
            "Context-specific: check logs",
        )
        self.assertEqual(
            self.enhancer._determine_application_rule(
                {"correction_type": "always_rule", "pattern": "verify"}, {}
            ),
            "Always: verify",
        )
        self.assertEqual(
            self.enhancer._determine_application_rule(
                {"correction_type": "never_rule", "pattern": "force-push"}, {}
            ),
            "Never: force-push",
        )
        self.assertEqual(
            self.enhancer._determine_application_rule(
                {"correction_type": "other", "pattern": "custom"}, {}
            ),
            "Apply: custom",
        )

    def test_suggest_behavioral_change_confidence_tiers(self):
        self.assertEqual(
            self.enhancer._suggest_behavioral_change(
                {"correction_type": "always_rule", "confidence": 0.9}
            ),
            "Mandatory behavior (strongly learned)",
        )
        self.assertEqual(
            self.enhancer._suggest_behavioral_change(
                {"correction_type": "preference", "confidence": 0.7}
            ),
            "Apply user preference (moderately learned)",
        )
        self.assertEqual(
            self.enhancer._suggest_behavioral_change(
                {"correction_type": "unknown", "confidence": 0.4}
            ),
            "Apply pattern (lightly learned)",
        )

    def test_generate_behavioral_modifications_and_instructions(self):
        suggestions = [
            {
                "type": "never_rule",
                "recommendation": "No force push",
                "confidence": 0.9,
                "combined_score": 0.85,
            },
            {
                "type": "dont_do_instead",
                "recommendation": "Avoid globals",
                "confidence": 0.7,
                "combined_score": 0.7,
            },
            {
                "type": "preference",
                "recommendation": "Ignored low confidence",
                "confidence": 0.5,
                "combined_score": 0.6,
            },
        ]
        mods = self.enhancer._generate_behavioral_modifications(suggestions)
        self.assertEqual(len(mods), 2)
        self.assertEqual(mods[0]["application_priority"], "high")
        self.assertEqual(
            mods[0]["behavioral_instruction"], "Mandatory: Never violate this rule"
        )
        self.assertEqual(mods[1]["application_priority"], "medium")
        self.assertEqual(
            mods[1]["behavioral_instruction"], "Consider avoiding this pattern"
        )
        self.assertEqual(
            self.enhancer._generate_behavioral_instruction(
                {"type": "mystery", "confidence": 0.95}
            ),
            "Apply this learned pattern",
        )


class TestConversationMemoryIntegrator(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.home_patcher = mock.patch.object(
            Path, "home", return_value=Path(self.tmpdir.name)
        )
        self.home_patcher.start()

    def tearDown(self):
        self.home_patcher.stop()
        self.tmpdir.cleanup()

    def test_fresh_session_creation_and_persistence(self):
        integrator = re_mod.ConversationMemoryIntegrator()
        self.assertTrue(integrator.session_file.parent.exists())
        self.assertEqual(integrator.session_data["memory_consultations"], 0)
        self.assertEqual(integrator.session_data["consultation_log"], [])

    def test_load_existing_and_corrupt_session(self):
        cache_dir = Path(self.tmpdir.name) / ".cache" / "claude-learning"
        cache_dir.mkdir(parents=True, exist_ok=True)
        session_file = cache_dir / "memory_integration_session.json"

        saved = {
            "session_start": (datetime.now() - timedelta(minutes=5)).isoformat(),
            "memory_consultations": 3,
            "patterns_applied": 4,
            "behavioral_modifications": 2,
            "consultation_log": [],
        }
        session_file.write_text(json.dumps(saved), encoding="utf-8")

        loaded = re_mod.ConversationMemoryIntegrator()
        stats = loaded.get_session_stats()
        self.assertEqual(stats["memory_consultations"], 3)
        self.assertEqual(stats["patterns_applied"], 4)
        self.assertEqual(stats["behavioral_modifications"], 2)
        self.assertEqual(stats["session_duration"], "5 minutes")

        session_file.write_text("{not valid json", encoding="utf-8")
        recovered = re_mod.ConversationMemoryIntegrator()
        self.assertEqual(recovered.session_data["memory_consultations"], 0)

    def test_process_conversation_turn_tracks_stats_truncates_and_caps_log(self):
        integrator = re_mod.ConversationMemoryIntegrator()
        integrator.response_enhancer = mock.Mock()
        integrator.response_enhancer.enhance_response_with_memory.return_value = {
            "enhanced_response": "enhanced",
            "memory_consultation_performed": True,
            "patterns_applied": [{"id": "p1"}],
            "behavioral_modifications": [{"modification_type": "always_rule"}],
            "response_metadata": {
                "patterns_found": 1,
                "consultation_priority": "high",
            },
        }

        long_msg = "x" * 120
        for _ in range(12):
            out = integrator.process_conversation_turn(long_msg, "reply")

        self.assertTrue(out["memory_applied"])
        self.assertEqual(out["enhanced_response"], "enhanced")
        self.assertEqual(integrator.session_data["memory_consultations"], 12)
        self.assertEqual(integrator.session_data["patterns_applied"], 12)
        self.assertEqual(integrator.session_data["behavioral_modifications"], 12)
        self.assertEqual(len(integrator.session_data["consultation_log"]), 10)
        self.assertEqual(
            integrator.session_data["consultation_log"][-1]["user_message"],
            ("x" * 100) + "...",
        )
        self.assertTrue(integrator.session_file.exists())

    def test_calculate_session_duration_invalid_timestamp(self):
        integrator = re_mod.ConversationMemoryIntegrator()
        integrator.session_data["session_start"] = "invalid-iso"
        self.assertEqual(integrator._calculate_session_duration(), "unknown")

    def test_generate_memory_consultation_report(self):
        integrator = re_mod.ConversationMemoryIntegrator()
        empty_report = integrator.generate_memory_consultation_report()
        self.assertIn("Memory Integration Session Report", empty_report)
        self.assertNotIn("Recent Consultations", empty_report)

        for i in range(6):
            integrator.session_data["consultation_log"].append(
                {
                    "timestamp": f"2026-12-27T10:0{i}:00",
                    "user_message": f"msg-{i}",
                    "consultation_performed": i % 2 == 0,
                    "patterns_found": i,
                    "priority": "medium",
                }
            )
        report = integrator.generate_memory_consultation_report()
        self.assertIn("Recent Consultations", report)
        self.assertNotIn("msg-0", report)
        self.assertIn("msg-5", report)
        self.assertIn("✅", report)
        self.assertIn("❌", report)


if __name__ == "__main__":
    unittest.main()
