"""Offline unit tests for .claude/commands/composition_hook.py."""

import contextlib
import importlib.util
import io
import unittest
from pathlib import Path

MODULE_PATH = (
    Path(__file__).resolve().parent.parent
    / ".claude"
    / "commands"
    / "composition_hook.py"
)


def _load_composition_hook():
    spec = importlib.util.spec_from_file_location("composition_hook", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


hook = _load_composition_hook()


class TestCompositionHook(unittest.TestCase):
    def test_is_composition_command_empty_and_whitespace(self):
        self.assertFalse(hook.is_composition_command(""))
        self.assertFalse(hook.is_composition_command("   \t\n  "))

    def test_is_composition_command_single_slash(self):
        self.assertFalse(hook.is_composition_command("/test"))
        self.assertFalse(hook.is_composition_command("/deploy production"))

    def test_is_composition_command_multiple_slashes(self):
        self.assertTrue(hook.is_composition_command("/debug /test src/"))
        # Current implementation counts all '/' characters, including path slashes.
        self.assertTrue(hook.is_composition_command("/test src/"))

    def test_get_available_commands_structure(self):
        ctx = hook.get_available_commands()
        self.assertIn("protocol_commands", ctx)
        self.assertIn("natural_modifiers", ctx)
        self.assertIn("command_descriptions", ctx)
        self.assertIn("/test", ctx["protocol_commands"])
        self.assertIn("/debug", ctx["natural_modifiers"])
        self.assertIn("/test", ctx["command_descriptions"])

    def test_simulate_interpretation_debug_and_args(self):
        ctx = hook.get_available_commands()
        result = hook.simulate_claude_interpretation("/debug /test src/", ctx)
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/test")
        self.assertEqual(result["arguments"], ["src/"])
        self.assertEqual(result["context_flags"], {"debug": True, "verbose": True})
        self.assertEqual(
            result["execution_plan"],
            "Execute /test on src/ with debug verbose output",
        )

    def test_simulate_interpretation_all_mapped_modifiers(self):
        ctx = hook.get_available_commands()
        result = hook.simulate_claude_interpretation(
            "/debug /paranoid /minimal /think /deploy prod", ctx
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/deploy")
        self.assertEqual(result["arguments"], ["prod"])
        self.assertEqual(
            result["context_flags"],
            {
                "debug": True,
                "verbose": True,
                "paranoid": True,
                "strict": True,
                "minimal": True,
                "quick": True,
                "thinking": True,
                "analytical": True,
            },
        )
        self.assertIn("debug verbose output", result["execution_plan"])
        self.assertIn("paranoid validation checks", result["execution_plan"])
        self.assertIn("minimal quick execution", result["execution_plan"])
        self.assertIn("analytical thinking mode", result["execution_plan"])

    def test_simulate_interpretation_no_protocol_command(self):
        ctx = hook.get_available_commands()
        result = hook.simulate_claude_interpretation("/debug some_arg", ctx)
        self.assertFalse(result["success"])
        self.assertIsNone(result["protocol_command"])
        self.assertEqual(result["arguments"], ["some_arg"])
        self.assertEqual(result["context_flags"], {"debug": True, "verbose": True})
        self.assertEqual(result["execution_plan"], "No clear protocol command found")

    def test_simulate_interpretation_unmapped_modifier(self):
        ctx = hook.get_available_commands()
        result = hook.simulate_claude_interpretation("/complete /coverage integration/", ctx)
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/coverage")
        self.assertEqual(result["arguments"], ["integration/"])
        self.assertEqual(result["context_flags"], {})
        self.assertEqual(result["execution_plan"], "Execute /coverage on integration/")

    def test_simulate_interpretation_unknown_slash_token_ignored(self):
        ctx = hook.get_available_commands()
        result = hook.simulate_claude_interpretation("/unknown /arch codebase", ctx)
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/arch")
        self.assertEqual(result["arguments"], ["codebase"])
        self.assertEqual(result["context_flags"], {})

    def test_simulate_interpretation_multiple_protocols_last_wins(self):
        ctx = hook.get_available_commands()
        result = hook.simulate_claude_interpretation("/test /deploy prod", ctx)
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/deploy")
        self.assertEqual(result["arguments"], ["prod"])

    def test_interpret_composition_with_claude_matches_simulation(self):
        result = hook.interpret_composition_with_claude("/paranoid /deploy production")
        expected = hook.simulate_claude_interpretation(
            "/paranoid /deploy production", hook.get_available_commands()
        )
        self.assertEqual(result, expected)

    def test_handle_composition_command_single_returns_none(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = hook.handle_composition_command("/test")
        self.assertIsNone(result)
        self.assertEqual(buf.getvalue(), "")

    def test_handle_composition_command_valid_returns_result(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = hook.handle_composition_command("/paranoid /deploy production")
        self.assertIsNotNone(result)
        self.assertTrue(result["success"])
        self.assertEqual(result["protocol_command"], "/deploy")
        self.assertIn("Execute /deploy on production", buf.getvalue())

    def test_handle_composition_command_unrecognized_returns_none(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = hook.handle_composition_command("/debug /unknown target")
        self.assertIsNone(result)
        self.assertIn("No clear protocol command found", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
