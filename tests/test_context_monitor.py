#!/usr/bin/env python3
"""Offline unit tests for .claude/hooks/context_monitor.py."""

import contextlib
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

HOOK_PATH = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "context_monitor.py"


def _load_context_monitor():
    spec = importlib.util.spec_from_file_location("context_monitor", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestContextHook(unittest.TestCase):
    def setUp(self):
        self.mod = _load_context_monitor()
        self.hook = self.mod.ContextHook()

    def _run_check(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = self.hook.check_context_usage()
        return result, buf.getvalue()

    def test_default_thresholds_and_baseline(self):
        self.assertEqual(self.hook.warning_threshold, 0.6)
        self.assertEqual(self.hook.checkpoint_threshold, 0.8)
        self.assertEqual(self.hook.estimate_current_context(), 45000)

    def test_below_warning_threshold_is_silent_and_true(self):
        with mock.patch.object(self.hook, "estimate_current_context", return_value=119999), \
             mock.patch.object(self.hook, "trigger_checkpoint") as mock_cp, \
             mock.patch.object(self.hook, "apply_optimization_hints") as mock_hints:
            result, out = self._run_check()
        self.assertTrue(result)
        self.assertEqual(out, "")
        mock_cp.assert_not_called()
        mock_hints.assert_not_called()

    def test_zero_and_negative_usage_are_silent_and_true(self):
        for usage in (0, -5000):
            with self.subTest(usage=usage):
                with mock.patch.object(self.hook, "estimate_current_context", return_value=usage):
                    result, out = self._run_check()
                self.assertTrue(result)
                self.assertEqual(out, "")

    def test_exact_warning_threshold_triggers_hints_only(self):
        with mock.patch.object(self.hook, "estimate_current_context", return_value=120000), \
             mock.patch.object(self.hook, "trigger_checkpoint") as mock_cp:
            result, out = self._run_check()
        self.assertTrue(result)
        self.assertIn("60.0%", out)
        self.assertIn("High context usage", out)
        self.assertIn("Serena MCP", out)
        self.assertIn("targeted reads", out)
        self.assertIn("Batch similar operations", out)
        mock_cp.assert_not_called()

    def test_between_warning_and_checkpoint_formats_percentage(self):
        with mock.patch.object(self.hook, "estimate_current_context", return_value=150000), \
             mock.patch.object(self.hook, "trigger_checkpoint") as mock_cp:
            result, out = self._run_check()
        self.assertTrue(result)
        self.assertIn("75.0%", out)
        mock_cp.assert_not_called()

    def test_just_below_checkpoint_threshold_stays_in_warning_tier(self):
        with mock.patch.object(self.hook, "estimate_current_context", return_value=159999), \
             mock.patch.object(self.hook, "trigger_checkpoint") as mock_cp:
            result, out = self._run_check()
        self.assertTrue(result)
        self.assertIn("High context usage", out)
        mock_cp.assert_not_called()

    def test_exact_checkpoint_threshold_triggers_checkpoint_only(self):
        with mock.patch.object(self.hook, "estimate_current_context", return_value=160000), \
             mock.patch.object(self.hook, "apply_optimization_hints") as mock_hints:
            result, out = self._run_check()
        self.assertTrue(result)
        self.assertIn("80.0%", out)
        self.assertIn("Context checkpoint needed", out)
        self.assertIn("Triggering context checkpoint", out)
        mock_hints.assert_not_called()

    def test_above_token_limit_reports_over_100_percent(self):
        with mock.patch.object(self.hook, "estimate_current_context", return_value=250000):
            result, out = self._run_check()
        self.assertTrue(result)
        self.assertIn("125.0%", out)
        self.assertIn("Context checkpoint needed", out)

    def test_custom_thresholds_respected(self):
        self.hook.warning_threshold = 0.1
        self.hook.checkpoint_threshold = 0.2
        # Baseline 45000 / 200000 = 0.225 >= 0.2
        result, out = self._run_check()
        self.assertTrue(result)
        self.assertIn("22.5%", out)
        self.assertIn("Context checkpoint needed", out)

    def test_checkpoint_return_value_propagates(self):
        with mock.patch.object(self.hook, "estimate_current_context", return_value=160000), \
             mock.patch.object(self.hook, "trigger_checkpoint", return_value=False):
            result, out = self._run_check()
        self.assertFalse(result)
        self.assertIn("Context checkpoint needed", out)

    def test_estimator_exception_fails_open(self):
        with mock.patch.object(self.hook, "estimate_current_context", side_effect=RuntimeError("boom")):
            result, out = self._run_check()
        self.assertTrue(result)
        self.assertIn("Context hook error: boom", out)

    def test_hints_exception_fails_open(self):
        with mock.patch.object(self.hook, "estimate_current_context", return_value=130000), \
             mock.patch.object(self.hook, "apply_optimization_hints", side_effect=OSError("stdout closed")):
            result, out = self._run_check()
        self.assertTrue(result)
        self.assertIn("Context hook error: stdout closed", out)

    def test_trigger_checkpoint_direct(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = self.hook.trigger_checkpoint()
        self.assertTrue(result)
        self.assertIn("Triggering context checkpoint", buf.getvalue())

    def test_apply_optimization_hints_direct(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = self.hook.apply_optimization_hints()
        self.assertTrue(result)
        lines = [line for line in buf.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)

    def test_cli_invocation_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, str(HOOK_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(proc.stdout, "")


if __name__ == "__main__":
    unittest.main()
