#!/usr/bin/env python3
"""Offline unit tests for .claude/hooks/pre_command_optimize.py."""

import contextlib
import importlib.util
import io
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".claude" / "hooks" / "pre_command_optimize.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("pre_command_optimize", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


pre_command_optimize = _load_module()


class TestPreCommandOptimizer(unittest.TestCase):
    def setUp(self):
        self.optimizer = pre_command_optimize.PreCommandOptimizer()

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

    def test_empty_args_returns_true_without_output(self):
        result, output = self._run_optimize([])
        self.assertTrue(result)
        self.assertEqual(output, "")

    def test_only_script_name_returns_true_without_output(self):
        result, output = self._run_optimize(["pre_command_optimize.py"])
        self.assertTrue(result)
        self.assertEqual(output, "")

    def test_unrelated_command_returns_true_without_output(self):
        result, output = self._run_optimize(["pre_command_optimize.py", "git status"])
        self.assertTrue(result)
        self.assertEqual(output, "")

    def test_analysis_keywords_suggest_serena_mcp(self):
        for kw in ("analyze", "find", "search", "understand", "ANALYZE"):
            with self.subTest(keyword=kw):
                result, output = self._run_optimize(["pre_command_optimize.py", kw])
                self.assertTrue(result)
                self.assertIn("Consider using Serena MCP for semantic analysis", output)

    def test_file_keywords_suggest_targeted_reads(self):
        for kw in ("read", "file", "content", "Content"):
            with self.subTest(keyword=kw):
                result, output = self._run_optimize(["pre_command_optimize.py", kw])
                self.assertTrue(result)
                self.assertIn(
                    "Use targeted reads with limits instead of full file reads", output
                )

    def test_batch_keywords_suggest_batching(self):
        for kw in ("multiple", "all", "MULTIPLE"):
            with self.subTest(keyword=kw):
                result, output = self._run_optimize(["pre_command_optimize.py", kw])
                self.assertTrue(result)
                self.assertIn(
                    "Consider batching similar operations for efficiency", output
                )

    def test_multiple_matching_keywords_emit_all_suggestions(self):
        result, output = self._run_optimize(
            ["pre_command_optimize.py", "search all file entries"]
        )
        self.assertTrue(result)
        self.assertIn("Serena MCP", output)
        self.assertIn("targeted reads with limits", output)
        self.assertIn("batching similar operations", output)

    def test_only_first_command_arg_is_inspected(self):
        result, output = self._run_optimize(
            ["pre_command_optimize.py", "echo ok", "analyze all files"]
        )
        self.assertTrue(result)
        self.assertEqual(output, "")

    def test_non_string_command_fails_open(self):
        result, output = self._run_optimize(["pre_command_optimize.py", None])
        self.assertTrue(result)
        self.assertIn("Pre-command optimization error:", output)

    def test_cli_execution_prints_suggestions_and_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "find multiple file matches"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Serena MCP", proc.stdout)
        self.assertIn("targeted reads with limits", proc.stdout)
        self.assertIn("batching similar operations", proc.stdout)


if __name__ == "__main__":
    unittest.main()
