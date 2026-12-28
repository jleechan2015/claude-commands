"""Offline stdlib unit tests for .claude/commands/memory_enhancement_hook.py."""

import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock

MODULE_PATH = (
    Path(__file__).resolve().parent.parent
    / ".claude"
    / "commands"
    / "memory_enhancement_hook.py"
)


def _load_hook_module(get_context_impl=None):
    """Load memory_enhancement_hook with stubbed external mvp_site imports."""
    fake_logger = MagicMock()
    fake_logging_util = types.ModuleType("logging_util")
    fake_logging_util.getLogger = MagicMock(return_value=fake_logger)

    fake_memory_integration_obj = MagicMock()
    if get_context_impl is not None:
        fake_memory_integration_obj.get_enhanced_response_context.side_effect = (
            get_context_impl
        )
    else:
        fake_memory_integration_obj.get_enhanced_response_context.return_value = ""

    fake_memory_mod = types.ModuleType("memory_integration")
    fake_memory_mod.memory_integration = fake_memory_integration_obj

    saved = {
        name: sys.modules.get(name)
        for name in ("logging_util", "memory_integration", "memory_enhancement_hook")
    }
    saved_path = list(sys.path)
    try:
        sys.modules["logging_util"] = fake_logging_util
        sys.modules["memory_integration"] = fake_memory_mod
        spec = importlib.util.spec_from_file_location(
            "memory_enhancement_hook", MODULE_PATH
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules["memory_enhancement_hook"] = module
        spec.loader.exec_module(module)
        return module, fake_memory_integration_obj, fake_logger
    finally:
        sys.path[:] = saved_path
        for name, mod in saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod


class TestShouldEnhanceCommand(unittest.TestCase):
    def setUp(self):
        self.mod, self.mem, self.logger = _load_hook_module()

    def test_all_documented_commands_match(self):
        commands = [
            "/learn",
            "/debug",
            "/think",
            "/analyze",
            "/fix",
            "/troubleshoot",
            "/investigate",
            "/research",
            "/review",
            "/replicate",
            "/understand",
            "/explain",
        ]
        for cmd in commands:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.mod.should_enhance_command(f"{cmd} topic"))

    def test_unlisted_and_empty_commands_do_not_match(self):
        for cmd in ("", "   ", "/test src/", "/help", "/commit", "plain text"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.mod.should_enhance_command(cmd))

    def test_matching_is_case_sensitive(self):
        self.assertFalse(self.mod.should_enhance_command("/DEBUG issue"))
        self.assertFalse(self.mod.should_enhance_command("/Learn python"))

    def test_substring_matching_behavior(self):
        self.assertTrue(self.mod.should_enhance_command("prefix /fix suffix"))
        self.assertTrue(self.mod.should_enhance_command("/thinking hard"))


class TestEnhanceCommandWithMemory(unittest.TestCase):
    def setUp(self):
        self.mod, self.mem, self.logger = _load_hook_module()

    def test_returns_context_when_available(self):
        self.mem.get_enhanced_response_context.return_value = "Relevant memory"
        result = self.mod.enhance_command_with_memory("/debug failing test")
        self.assertEqual(result, "Relevant memory")
        self.mem.get_enhanced_response_context.assert_called_once_with(
            "/debug failing test"
        )
        self.logger.info.assert_called_once()

    def test_returns_empty_string_when_no_context_found(self):
        self.mem.get_enhanced_response_context.return_value = ""
        result = self.mod.enhance_command_with_memory("/learn git rebase")
        self.assertEqual(result, "")
        self.mem.get_enhanced_response_context.assert_called_once()

    def test_skips_lookup_for_non_enhanced_command(self):
        result = self.mod.enhance_command_with_memory("/test unit")
        self.assertEqual(result, "")
        self.mem.get_enhanced_response_context.assert_not_called()

    def test_empty_and_whitespace_command_line(self):
        self.assertEqual(self.mod.enhance_command_with_memory(""), "")
        self.assertEqual(self.mod.enhance_command_with_memory("   \t\n  "), "")
        self.mem.get_enhanced_response_context.assert_not_called()

    def test_commands_only_in_should_enhance_return_empty(self):
        # /replicate, /understand, /explain are in should_enhance_command
        # but omitted from enhance_command_with_memory's allowlist.
        self.mem.get_enhanced_response_context.return_value = "Should not fetch"
        for cmd in ("/replicate bug", "/understand module", "/explain flow"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.mod.should_enhance_command(cmd))
                self.assertEqual(self.mod.enhance_command_with_memory(cmd), "")
        self.mem.get_enhanced_response_context.assert_not_called()

    def test_uses_interpretation_result_for_search_context(self):
        self.mem.get_enhanced_response_context.return_value = "ctx"
        interp = {"protocol_command": "/analyze", "arguments": ["mem", "leak"]}
        result = self.mod.enhance_command_with_memory("/debug raw", interp)
        self.assertEqual(result, "ctx")
        self.mem.get_enhanced_response_context.assert_called_once_with(
            "/analyze mem leak"
        )

    def test_empty_interpretation_dict_falls_back_to_command_line(self):
        self.mem.get_enhanced_response_context.return_value = "ctx"
        result = self.mod.enhance_command_with_memory("/fix auth", {})
        self.assertEqual(result, "ctx")
        self.mem.get_enhanced_response_context.assert_called_once_with("/fix auth")

    def test_interpretation_missing_keys_defaults_gracefully(self):
        self.mem.get_enhanced_response_context.return_value = "ctx"
        result = self.mod.enhance_command_with_memory("/review pr", {"other": 1})
        self.assertEqual(result, "ctx")
        self.mem.get_enhanced_response_context.assert_called_once_with(" ")

    def test_interpretation_still_checks_command_line_allowlist(self):
        interp = {"protocol_command": "/debug", "arguments": ["x"]}
        result = self.mod.enhance_command_with_memory("/test unit", interp)
        self.assertEqual(result, "")
        self.mem.get_enhanced_response_context.assert_not_called()

    def test_exception_in_memory_backend_returns_empty_and_logs(self):
        self.mem.get_enhanced_response_context.side_effect = RuntimeError("boom")
        result = self.mod.enhance_command_with_memory("/debug crash")
        self.assertEqual(result, "")
        self.logger.error.assert_called_once()
        self.assertIn("boom", self.logger.error.call_args[0][0])


class TestGetMemoryEnhancedPrompt(unittest.TestCase):
    def setUp(self):
        self.mod, self.mem, self.logger = _load_hook_module()

    def test_injects_context_above_original_request(self):
        self.mem.get_enhanced_response_context.return_value = "Past fix: clear cache"
        out = self.mod.get_memory_enhanced_prompt(
            "Fix the build", "/fix build failure"
        )
        self.assertIn("Past fix: clear cache", out)
        self.assertIn("## Original Request\nFix the build", out)
        self.assertLess(
            out.index("Past fix: clear cache"), out.index("## Original Request")
        )

    def test_returns_base_prompt_when_not_enhanced(self):
        out = self.mod.get_memory_enhanced_prompt("Run tests", "/test all")
        self.assertEqual(out, "Run tests")
        self.mem.get_enhanced_response_context.assert_not_called()

    def test_returns_base_prompt_when_context_empty(self):
        self.mem.get_enhanced_response_context.return_value = ""
        out = self.mod.get_memory_enhanced_prompt("Investigate", "/investigate 500")
        self.assertEqual(out, "Investigate")

    def test_forwards_interpretation_result(self):
        self.mem.get_enhanced_response_context.return_value = "Prior notes"
        interp = {"protocol_command": "/research", "arguments": ["mcp"]}
        out = self.mod.get_memory_enhanced_prompt("Research MCP", "/research", interp)
        self.assertIn("Prior notes", out)
        self.mem.get_enhanced_response_context.assert_called_once_with("/research mcp")


class TestHooks(unittest.TestCase):
    def setUp(self):
        self.mod, self.mem, self.logger = _load_hook_module()

    def test_pre_process_hook_enhanced_with_context(self):
        self.mem.get_enhanced_response_context.return_value = "some context"
        meta = self.mod.memory_pre_process_hook("/think design")
        self.assertEqual(
            meta, {"memory_enhanced": True, "memory_context_available": True}
        )

    def test_pre_process_hook_enhanced_without_context(self):
        self.mem.get_enhanced_response_context.return_value = ""
        meta = self.mod.memory_pre_process_hook("/think design")
        self.assertEqual(
            meta, {"memory_enhanced": True, "memory_context_available": False}
        )

    def test_pre_process_hook_for_should_enhance_only_command(self):
        self.mem.get_enhanced_response_context.return_value = "unused"
        meta = self.mod.memory_pre_process_hook("/explain architecture")
        self.assertEqual(
            meta, {"memory_enhanced": True, "memory_context_available": False}
        )

    def test_pre_process_hook_non_enhanced_command(self):
        meta = self.mod.memory_pre_process_hook("/status")
        self.assertEqual(
            meta, {"memory_enhanced": False, "memory_context_available": False}
        )

    def test_post_process_hook_passes_result_through(self):
        for payload in ("done", "", "line1\nline2", None):
            with self.subTest(payload=payload):
                self.assertEqual(
                    self.mod.memory_post_process_hook("/debug x", payload), payload
                )


if __name__ == "__main__":
    unittest.main()
