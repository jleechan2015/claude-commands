#!/usr/bin/env python3
"""Offline unit tests for .claude/hooks/context_monitor.py."""

import contextlib
import importlib.util
import io
from pathlib import Path
import unittest
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "context_monitor.py"
SPEC = importlib.util.spec_from_file_location("context_monitor", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
context_monitor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(context_monitor)


class TestContextHook(unittest.TestCase):
    def setUp(self):
        self.hook = context_monitor.ContextHook()

    def test_default_thresholds(self):
        self.assertEqual(self.hook.warning_threshold, 0.6)
        self.assertEqual(self.hook.checkpoint_threshold, 0.8)

    def test_estimate_current_context_returns_baseline(self):
        estimate = self.hook.estimate_current_context()
        self.assertIsInstance(estimate, int)
        self.assertEqual(estimate, 45000)

    def test_check_context_usage_normal_is_quiet(self):
        stdout = io.StringIO()
        with (
            mock.patch.object(self.hook, "estimate_current_context", return_value=45000),
            mock.patch.object(self.hook, "apply_optimization_hints") as mock_hints,
            mock.patch.object(self.hook, "trigger_checkpoint") as mock_checkpoint,
            contextlib.redirect_stdout(stdout),
        ):
            result = self.hook.check_context_usage()

        self.assertTrue(result)
        self.assertEqual(stdout.getvalue(), "")
        mock_hints.assert_not_called()
        mock_checkpoint.assert_not_called()

    def test_check_context_usage_at_warning_threshold(self):
        stdout = io.StringIO()
        with (
            mock.patch.object(self.hook, "estimate_current_context", return_value=120000),
            mock.patch.object(self.hook, "trigger_checkpoint") as mock_checkpoint,
            contextlib.redirect_stdout(stdout),
        ):
            result = self.hook.check_context_usage()

        output = stdout.getvalue()
        self.assertTrue(result)
        self.assertIn("60.0%", output)
        self.assertIn("High context usage", output)
        self.assertIn("Serena MCP", output)
        self.assertIn("targeted reads", output)
        self.assertIn("Batch similar operations", output)
        mock_checkpoint.assert_not_called()

    def test_check_context_usage_between_warning_and_checkpoint(self):
        stdout = io.StringIO()
        with (
            mock.patch.object(self.hook, "estimate_current_context", return_value=140000),
            mock.patch.object(self.hook, "apply_optimization_hints", return_value=True) as mock_hints,
            mock.patch.object(self.hook, "trigger_checkpoint") as mock_checkpoint,
            contextlib.redirect_stdout(stdout),
        ):
            result = self.hook.check_context_usage()

        self.assertTrue(result)
        self.assertIn("70.0%", stdout.getvalue())
        mock_hints.assert_called_once_with()
        mock_checkpoint.assert_not_called()

    def test_check_context_usage_at_checkpoint_threshold(self):
        stdout = io.StringIO()
        with (
            mock.patch.object(self.hook, "estimate_current_context", return_value=160000),
            mock.patch.object(self.hook, "apply_optimization_hints") as mock_hints,
            contextlib.redirect_stdout(stdout),
        ):
            result = self.hook.check_context_usage()

        output = stdout.getvalue()
        self.assertTrue(result)
        self.assertIn("80.0%", output)
        self.assertIn("Context checkpoint needed", output)
        self.assertIn("Triggering context checkpoint", output)
        mock_hints.assert_not_called()

    def test_check_context_usage_above_checkpoint_threshold(self):
        stdout = io.StringIO()
        with (
            mock.patch.object(self.hook, "estimate_current_context", return_value=190000),
            mock.patch.object(self.hook, "trigger_checkpoint", return_value=False) as mock_checkpoint,
            mock.patch.object(self.hook, "apply_optimization_hints") as mock_hints,
            contextlib.redirect_stdout(stdout),
        ):
            result = self.hook.check_context_usage()

        self.assertFalse(result)
        self.assertIn("95.0%", stdout.getvalue())
        mock_checkpoint.assert_called_once_with()
        mock_hints.assert_not_called()

    def test_check_context_usage_fails_open_on_exception(self):
        stdout = io.StringIO()
        with (
            mock.patch.object(self.hook, "estimate_current_context", side_effect=RuntimeError("boom")),
            contextlib.redirect_stdout(stdout),
        ):
            result = self.hook.check_context_usage()

        self.assertTrue(result)
        self.assertIn("Context hook error: boom", stdout.getvalue())

    def test_check_context_usage_respects_custom_thresholds(self):
        self.hook.warning_threshold = 0.2
        self.hook.checkpoint_threshold = 0.5
        stdout = io.StringIO()
        with (
            mock.patch.object(self.hook, "estimate_current_context", return_value=45000),
            mock.patch.object(self.hook, "apply_optimization_hints", return_value=False) as mock_hints,
            contextlib.redirect_stdout(stdout),
        ):
            result = self.hook.check_context_usage()

        self.assertFalse(result)
        self.assertIn("22.5%", stdout.getvalue())
        mock_hints.assert_called_once_with()

    def test_trigger_checkpoint_output_and_return(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            result = self.hook.trigger_checkpoint()

        self.assertTrue(result)
        self.assertIn("Triggering context checkpoint", stdout.getvalue())

    def test_apply_optimization_hints_output_and_return(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            result = self.hook.apply_optimization_hints()

        lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertTrue(result)
        self.assertEqual(len(lines), 3)


if __name__ == "__main__":
    unittest.main()
