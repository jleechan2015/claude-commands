"""Offline stdlib unittest edge-case tests for .claude/hooks/pre_command_optimize.py."""

import contextlib
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import unittest

MODULE_PATH = (
    Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "pre_command_optimize.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("pre_command_optimize", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class PreCommandOptimizerTests(unittest.TestCase):
    def setUp(self):
        self.module = _load_module()
        self.optimizer = self.module.PreCommandOptimizer()

    def _run_optimize(self, args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = self.optimizer.optimize_command(args)
        return result, buf.getvalue()

    def test_tool_hierarchy_order(self):
        self.assertEqual(
            self.optimizer.tool_hierarchy,
            [
                "serena_mcp",
                "read_with_limits",
                "grep_targeted",
                "edit_batched",
                "bash_fallback",
            ],
        )

    def test_no_extra_arguments_is_noop(self):
        for args in ([], ["pre_command_optimize.py"]):
            with self.subTest(args=args):
                result, out = self._run_optimize(args)
                self.assertTrue(result)
                self.assertEqual(out, "")

    def test_empty_and_non_matching_command_are_silent(self):
        for cmd in ("", "ls -la", "git status", "pytest -q"):
            with self.subTest(cmd=cmd):
                result, out = self._run_optimize(["hook.py", cmd])
                self.assertTrue(result)
                self.assertEqual(out, "")

    def test_serena_mcp_keywords_case_insensitive(self):
        for cmd in ("ANALYZE auth.py", "Find foo", "search repo", "Understand flow"):
            with self.subTest(cmd=cmd):
                result, out = self._run_optimize(["hook.py", cmd])
                self.assertTrue(result)
                self.assertIn("Serena MCP", out)
                self.assertNotIn("targeted reads", out)
                self.assertNotIn("batching", out)

    def test_targeted_read_keywords_case_insensitive(self):
        for cmd in ("READ config", "open file", "inspect CONTENT"):
            with self.subTest(cmd=cmd):
                result, out = self._run_optimize(["hook.py", cmd])
                self.assertTrue(result)
                self.assertIn("targeted reads with limits", out)
                self.assertNotIn("Serena MCP", out)
                self.assertNotIn("batching", out)

    def test_batching_keywords_case_insensitive(self):
        for cmd in ("update MULTIPLE modules", "run all checks"):
            with self.subTest(cmd=cmd):
                result, out = self._run_optimize(["hook.py", cmd])
                self.assertTrue(result)
                self.assertIn("batching similar operations", out)
                self.assertNotIn("Serena MCP", out)
                self.assertNotIn("targeted reads", out)

    def test_substring_matching_behavior(self):
        # Documents current substring behavior: "allow" contains "all", "already" contains "read".
        result, out = self._run_optimize(["hook.py", "already"])
        self.assertTrue(result)
        self.assertIn("targeted reads with limits", out)

        result, out = self._run_optimize(["hook.py", "allow"])
        self.assertTrue(result)
        self.assertIn("batching similar operations", out)

    def test_multiple_categories_emit_all_suggestions_in_order(self):
        result, out = self._run_optimize(
            ["hook.py", "search all files and read content"]
        )
        self.assertTrue(result)
        lines = [line for line in out.splitlines() if line]
        self.assertEqual(len(lines), 3)
        self.assertIn("Serena MCP", lines[0])
        self.assertIn("targeted reads with limits", lines[1])
        self.assertIn("batching similar operations", lines[2])

    def test_trailing_arguments_are_ignored(self):
        result, out = self._run_optimize(["hook.py", "echo ok", "search all files"])
        self.assertTrue(result)
        self.assertEqual(out, "")

    def test_non_string_command_fails_open(self):
        for bad_args in (["hook.py", None], ["hook.py", 123], None):
            with self.subTest(bad_args=bad_args):
                result, out = self._run_optimize(bad_args)
                self.assertTrue(result)
                self.assertIn("Pre-command optimization error:", out)

    def test_cli_entrypoint_matching_and_non_matching(self):
        match = subprocess.run(
            [sys.executable, str(MODULE_PATH), "analyze all files"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(match.returncode, 0)
        self.assertIn("Serena MCP", match.stdout)
        self.assertIn("targeted reads with limits", match.stdout)
        self.assertIn("batching similar operations", match.stdout)
        self.assertEqual(match.stderr, "")

        noop = subprocess.run(
            [sys.executable, str(MODULE_PATH), "echo hello"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(noop.returncode, 0)
        self.assertEqual(noop.stdout, "")
        self.assertEqual(noop.stderr, "")


if __name__ == "__main__":
    unittest.main()
