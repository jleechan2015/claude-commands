"""Offline unit tests for .claude/commands/memory_enhancement_hook.py."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parent.parent
    / ".claude"
    / "commands"
    / "memory_enhancement_hook.py"
)


def _load_hook_module(memory_integration_obj=None):
    """Load memory_enhancement_hook with offline stubs for external modules."""
    stub_logging = types.ModuleType("logging_util")
    stub_logger = mock.MagicMock()
    stub_logging.getLogger = mock.MagicMock(return_value=stub_logger)

    stub_mem_mod = types.ModuleType("memory_integration")
    if memory_integration_obj is None:
        memory_integration_obj = mock.MagicMock()
        memory_integration_obj.get_enhanced_response_context.return_value = ""
    stub_mem_mod.memory_integration = memory_integration_obj

    spec = importlib.util.spec_from_file_location(
        "memory_enhancement_hook_under_test", MODULE_PATH
    )
    module = importlib.util.module_from_spec(spec)

    orig_path = list(sys.path)
    try:
        with mock.patch.dict(
            sys.modules,
            {
                "logging_util": stub_logging,
                "memory_integration": stub_mem_mod,
            },
        ):
            spec.loader.exec_module(module)
    finally:
        sys.path[:] = orig_path

    return module, memory_integration_obj, stub_logger


class TestMemoryEnhancementHook(unittest.TestCase):
    def setUp(self):
        self.mod, self.mem, self.logger = _load_hook_module()

    def test_should_enhance_command_matches_supported_commands(self):
        for cmd in [
            "/learn git workflow",
            "/debug failure",
            "/think design",
            "/analyze latency",
            "/fix bug",
            "/troubleshoot auth",
            "/investigate spike",
            "/research api",
            "/review pr",
            "/replicate issue",
            "/understand module",
            "/explain error",
        ]:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.mod.should_enhance_command(cmd))

    def test_should_enhance_command_rejects_unlisted_commands(self):
        for cmd in ["/test src/", "/status", "/push", "plain text", ""]:
            with self.subTest(cmd=cmd):
                self.assertFalse(self.mod.should_enhance_command(cmd))

    def test_enhance_command_non_enhanced_returns_empty_without_calling_memory(self):
        result = self.mod.enhance_command_with_memory("/test src/")
        self.assertEqual(result, "")
        self.mem.get_enhanced_response_context.assert_not_called()

    def test_enhance_command_with_raw_command_line(self):
        self.mem.get_enhanced_response_context.return_value = "Prior git notes"
        result = self.mod.enhance_command_with_memory("/learn git workflow issues")
        self.assertEqual(result, "Prior git notes")
        self.mem.get_enhanced_response_context.assert_called_once_with(
            "/learn git workflow issues"
        )

    def test_enhance_command_with_interpretation_result(self):
        self.mem.get_enhanced_response_context.return_value = "Debug context"
        interp = {
            "protocol_command": "/debug",
            "arguments": ["test", "failures"],
        }
        result = self.mod.enhance_command_with_memory("/debug test failures", interp)
        self.assertEqual(result, "Debug context")
        self.mem.get_enhanced_response_context.assert_called_once_with(
            "/debug test failures"
        )

    def test_enhance_command_empty_interpretation_falls_back_to_command_line(self):
        self.mem.get_enhanced_response_context.return_value = "Ctx"
        result = self.mod.enhance_command_with_memory("/fix auth", {})
        self.assertEqual(result, "Ctx")
        self.mem.get_enhanced_response_context.assert_called_once_with("/fix auth")

    def test_enhance_command_interpretation_missing_fields(self):
        self.mem.get_enhanced_response_context.return_value = "Ctx"
        result = self.mod.enhance_command_with_memory("/fix auth", {"other": True})
        self.assertEqual(result, "Ctx")
        self.mem.get_enhanced_response_context.assert_called_once_with(" ")

    def test_enhance_command_empty_memory_returns_empty_string(self):
        self.mem.get_enhanced_response_context.return_value = None
        result = self.mod.enhance_command_with_memory("/think architecture")
        self.assertEqual(result, "")

    def test_enhance_command_handles_exception_gracefully(self):
        self.mem.get_enhanced_response_context.side_effect = RuntimeError("boom")
        result = self.mod.enhance_command_with_memory("/review pr 42")
        self.assertEqual(result, "")
        self.logger.error.assert_called_once()

    def test_enhance_command_does_not_enhance_should_only_commands(self):
        # /replicate, /understand, /explain are in should_enhance_command
        # but not in enhance_command_with_memory's command set.
        for cmd in ["/replicate bug", "/understand flow", "/explain diff"]:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.mod.should_enhance_command(cmd))
                self.assertEqual(self.mod.enhance_command_with_memory(cmd), "")
        self.mem.get_enhanced_response_context.assert_not_called()

    def test_get_memory_enhanced_prompt_skips_unlisted_command(self):
        prompt = self.mod.get_memory_enhanced_prompt("Run tests", "/test all")
        self.assertEqual(prompt, "Run tests")
        self.mem.get_enhanced_response_context.assert_not_called()

    def test_get_memory_enhanced_prompt_injects_context_when_present(self):
        self.mem.get_enhanced_response_context.return_value = "### Memory\nCheck CI"
        prompt = self.mod.get_memory_enhanced_prompt(
            "Fix CI flake", "/fix CI flake"
        )
        self.assertIn("### Memory\nCheck CI", prompt)
        self.assertIn("## Original Request\nFix CI flake", prompt)
        self.assertIn("memory context is provided automatically", prompt)

    def test_get_memory_enhanced_prompt_returns_base_when_no_context(self):
        self.mem.get_enhanced_response_context.return_value = ""
        prompt = self.mod.get_memory_enhanced_prompt(
            "Explain parser", "/explain parser"
        )
        self.assertEqual(prompt, "Explain parser")

    def test_memory_pre_process_hook_metadata(self):
        self.mem.get_enhanced_response_context.return_value = "Useful note"
        meta_yes = self.mod.memory_pre_process_hook("/analyze perf")
        self.assertEqual(
            meta_yes,
            {"memory_enhanced": True, "memory_context_available": True},
        )

        meta_no = self.mod.memory_pre_process_hook("/test unit")
        self.assertEqual(
            meta_no,
            {"memory_enhanced": False, "memory_context_available": False},
        )

    def test_memory_post_process_hook_passthrough(self):
        self.assertEqual(
            self.mod.memory_post_process_hook("/debug x", "original result"),
            "original result",
        )


if __name__ == "__main__":
    unittest.main()
