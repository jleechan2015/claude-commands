#!/usr/bin/env python3
"""Offline stdlib unittest edge-case coverage for .claude/commands/composition_hook.py."""

import contextlib
import importlib.util
import io
import pathlib
import unittest


REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / ".claude" / "commands" / "composition_hook.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("composition_hook", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


ch = _load_module()


class TestIsCompositionCommand(unittest.TestCase):
    def test_empty_and_whitespace_are_false(self):
        self.assertFalse(ch.is_composition_command(""))
        self.assertFalse(ch.is_composition_command("   \t\n  "))

    def test_plain_text_and_single_slash_are_false(self):
        self.assertFalse(ch.is_composition_command("hello world"))
        self.assertFalse(ch.is_composition_command("/test"))
        self.assertFalse(ch.is_composition_command("/deploy production"))

    def test_multiple_slash_commands_are_true(self):
        self.assertTrue(ch.is_composition_command("/debug /test"))
        self.assertTrue(ch.is_composition_command("/debug /paranoid /test src/"))

    def test_single_command_with_path_slash_triggers_slash_count(self):
        # Documents current behavior: count('/') > 1 matches path slashes too.
        self.assertTrue(ch.is_composition_command("/test src/"))


class TestGetAvailableCommands(unittest.TestCase):
    def test_returns_expected_keys_and_core_commands(self):
        ctx = ch.get_available_commands()
        self.assertEqual(
            set(ctx.keys()),
            {"protocol_commands", "natural_modifiers", "command_descriptions"},
        )
        self.assertIn("/test", ctx["protocol_commands"])
        self.assertIn("/debug", ctx["natural_modifiers"])
        self.assertIn("/test", ctx["command_descriptions"])

    def test_returns_fresh_dict_per_call(self):
        first = ch.get_available_commands()
        first["protocol_commands"].append("/custom")
        second = ch.get_available_commands()
        self.assertNotIn("/custom", second["protocol_commands"])


class TestSimulateClaudeInterpretation(unittest.TestCase):
    def setUp(self):
        self.ctx = ch.get_available_commands()

    def test_no_protocol_command_fails_cleanly(self):
        result = ch.simulate_claude_interpretation("/debug /paranoid src/", self.ctx)
        self.assertFalse(result["success"])
        self.assertIsNone(result["protocol_command"])
        self.assertEqual(result["arguments"], ["src/"])
        self.assertEqual(
            result["context_flags"],
            {"debug": True, "verbose": True, "paranoid": True, "strict": True},
        )
        self.assertEqual(result["execution_plan"], "No clear protocol command found")

    def test_empty_input_fails_cleanly(self):
        result = ch.simulate_claude_interpretation("   ", self.ctx)
        self.assertFalse(result["success"])
        self.assertIsNone(result["protocol_command"])
        self.assertEqual(result["arguments"], [])
        self.assertEqual(result["context_flags"], {})

    def test_protocol_only_without_args_or_modifiers(self):
        result = ch.simulate_claude_interpretation("/deploy", self.ctx)
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/deploy")
        self.assertEqual(result["arguments"], [])
        self.assertEqual(result["context_flags"], {})
        self.assertEqual(result["execution_plan"], "Execute /deploy")

    def test_all_mapped_modifiers_combine_in_order(self):
        result = ch.simulate_claude_interpretation(
            "/think /minimal /paranoid /debug /test a/ b/",
            self.ctx,
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/test")
        self.assertEqual(result["arguments"], ["a/", "b/"])
        self.assertEqual(
            result["context_flags"],
            {
                "thinking": True,
                "analytical": True,
                "minimal": True,
                "quick": True,
                "paranoid": True,
                "strict": True,
                "debug": True,
                "verbose": True,
            },
        )
        self.assertEqual(
            result["execution_plan"],
            "Execute /test on a/ b/ with debug verbose output and paranoid validation checks "
            "and minimal quick execution and analytical thinking mode",
        )

    def test_unmapped_natural_modifier_leaves_flags_empty(self):
        result = ch.simulate_claude_interpretation("/complete /coverage integration/", self.ctx)
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/coverage")
        self.assertEqual(result["arguments"], ["integration/"])
        self.assertEqual(result["context_flags"], {})
        self.assertEqual(result["execution_plan"], "Execute /coverage on integration/")

    def test_multiple_protocol_commands_last_wins(self):
        result = ch.simulate_claude_interpretation("/test /deploy staging", self.ctx)
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/deploy")
        self.assertEqual(result["arguments"], ["staging"])

    def test_unknown_slash_token_is_ignored(self):
        result = ch.simulate_claude_interpretation("/unknown /arch codebase", self.ctx)
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/arch")
        self.assertEqual(result["arguments"], ["codebase"])


class TestHandleCompositionCommand(unittest.TestCase):
    def test_single_command_returns_none_without_output(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = ch.handle_composition_command("/deploy production")
        self.assertIsNone(result)
        self.assertEqual(buf.getvalue(), "")

    def test_valid_composition_returns_result_and_logs_plan(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = ch.handle_composition_command("/debug /test src/")
        self.assertIsNotNone(result)
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/test")
        output = buf.getvalue()
        self.assertIn("Interpreting composition:", output)
        self.assertIn("Plan: Execute /test on src/ with debug verbose output", output)

    def test_uninterpretable_composition_returns_none_and_logs_error(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = ch.handle_composition_command("/debug /paranoid")
        self.assertIsNone(result)
        self.assertIn("Could not interpret: No clear protocol command found", buf.getvalue())

    def test_interpret_composition_with_claude_delegates_to_simulator(self):
        result = ch.interpret_composition_with_claude("/paranoid /deploy production")
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/deploy")
        self.assertEqual(result["arguments"], ["production"])
        self.assertEqual(result["context_flags"], {"paranoid": True, "strict": True})


if __name__ == "__main__":
    unittest.main()
