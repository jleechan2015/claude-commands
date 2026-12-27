#!/usr/bin/env python3
"""Offline stdlib unit tests for .claude/commands/lint_utils.py."""

import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

MODULE_PATH = Path(__file__).resolve().parents[1] / "lint_utils.py"
SPEC = importlib.util.spec_from_file_location("lint_utils", MODULE_PATH)
lint_utils = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(lint_utils)


class TestLintResult(unittest.TestCase):
    def test_str_pass_and_fail(self):
        passed = lint_utils.LintResult("Ruff Lint", True, "ok")
        failed = lint_utils.LintResult("mypy", False, "", "type error")
        self.assertEqual(str(passed), "Ruff Lint: ✅ PASS")
        self.assertEqual(str(failed), "mypy: ❌ FAIL")
        self.assertEqual(passed.output, "ok")
        self.assertEqual(failed.error, "type error")


class TestLintRunnerVenvAndCommand(unittest.TestCase):
    def test_find_venv_path_current_and_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            venv_bin = Path(tmp) / "venv" / "bin"
            venv_bin.mkdir(parents=True)
            nested = Path(tmp) / "a" / "b"
            nested.mkdir(parents=True)

            runner = lint_utils.LintRunner()
            with patch("os.getcwd", return_value=str(nested)):
                self.assertEqual(runner._find_venv_path(), str(venv_bin))

            too_deep = nested / "c" / "d"
            too_deep.mkdir(parents=True)
            with patch("os.getcwd", return_value=str(too_deep)):
                self.assertEqual(runner._find_venv_path(), "")

    def test_ensure_venv_env_var(self):
        runner = lint_utils.LintRunner()
        with patch.dict(os.environ, {"VIRTUAL_ENV": "/fake/venv"}, clear=False):
            self.assertTrue(runner._ensure_venv())

    def test_ensure_venv_fallback_to_discovered_venv(self):
        runner = lint_utils.LintRunner()
        buf = io.StringIO()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(runner, "_find_venv_path", return_value="/tmp/venv/bin"),
            redirect_stdout(buf),
        ):
            self.assertTrue(runner._ensure_venv())
        self.assertIn("Virtual environment found", buf.getvalue())

    def test_ensure_venv_fallback_to_system_ruff(self):
        runner = lint_utils.LintRunner()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(runner, "_find_venv_path", return_value=""),
            patch.object(lint_utils.subprocess, "run", return_value=MagicMock(returncode=0)) as mock_run,
        ):
            self.assertTrue(runner._ensure_venv())
            mock_run.assert_called_once_with(["ruff", "--version"], capture_output=True, check=True)

    def test_ensure_venv_missing_returns_false(self):
        runner = lint_utils.LintRunner()
        buf = io.StringIO()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(runner, "_find_venv_path", return_value=""),
            patch.object(lint_utils.subprocess, "run", side_effect=FileNotFoundError("ruff")),
            redirect_stdout(buf),
        ):
            self.assertFalse(runner._ensure_venv())
        self.assertIn("not found", buf.getvalue())

    def test_run_command_resolves_venv_binary_and_uses_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            venv_bin = Path(tmp) / "venv" / "bin"
            venv_bin.mkdir(parents=True)
            ruff_bin = venv_bin / "ruff"
            ruff_bin.write_text("#!/bin/sh\n")

            runner = lint_utils.LintRunner()
            proc = subprocess.CompletedProcess(args=[], returncode=0, stdout="clean", stderr="")
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(runner, "_find_venv_path", return_value=str(venv_bin)),
                patch.object(lint_utils.subprocess, "run", return_value=proc) as mock_run,
            ):
                result = runner._run_command(["ruff", "check", "src"], "Ruff Lint")

            self.assertTrue(result.success)
            self.assertEqual(result.output, "clean")
            called_cmd = mock_run.call_args[0][0]
            self.assertEqual(called_cmd[0], str(ruff_bin))

    def test_run_command_stderr_fallback_and_errors(self):
        runner = lint_utils.LintRunner()
        proc = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="boom")
        with (
            patch.dict(os.environ, {"VIRTUAL_ENV": "/venv"}, clear=False),
            patch.object(lint_utils.subprocess, "run", return_value=proc),
        ):
            res = runner._run_command(["mypy", "src"], "mypy")
            self.assertFalse(res.success)
            self.assertEqual(res.output, "boom")
            self.assertEqual(res.error, "boom")

        with (
            patch.dict(os.environ, {"VIRTUAL_ENV": "/venv"}, clear=False),
            patch.object(lint_utils.subprocess, "run", side_effect=FileNotFoundError),
        ):
            missing = runner._run_command(["bandit", "-r", "src"], "Bandit")
            self.assertFalse(missing.success)
            self.assertEqual(missing.error, "Tool 'bandit' not found")

        with (
            patch.dict(os.environ, {"VIRTUAL_ENV": "/venv"}, clear=False),
            patch.object(lint_utils.subprocess, "run", side_effect=RuntimeError("boom-err")),
        ):
            err = runner._run_command(["isort", "src"], "isort")
            self.assertFalse(err.success)
            self.assertEqual(err.error, "boom-err")


class TestLintRunnerTools(unittest.TestCase):
    def test_tool_command_construction_check_mode(self):
        runner = lint_utils.LintRunner("pkg", auto_fix=False)
        with patch.object(runner, "_run_command", return_value=lint_utils.LintResult("x", True)) as mock_cmd:
            runner.run_ruff_lint()
            runner.run_ruff_format()
            runner.run_isort()
            runner.run_mypy()
            runner.run_bandit()

        self.assertEqual(
            [c.args for c in mock_cmd.call_args_list],
            [
                (["ruff", "check", "pkg"], "Ruff Lint"),
                (["ruff", "format", "pkg", "--diff"], "Ruff Format"),
                (["isort", "pkg", "--check-only", "--diff"], "isort"),
                (["mypy", "pkg"], "mypy"),
                (["bandit", "-r", "pkg", "-f", "txt"], "Bandit"),
            ],
        )

    def test_tool_command_construction_fix_mode(self):
        runner = lint_utils.LintRunner("pkg", auto_fix=True)
        with patch.object(runner, "_run_command", return_value=lint_utils.LintResult("x", True)) as mock_cmd:
            runner.run_ruff_lint()
            runner.run_ruff_format()
            runner.run_isort()

        self.assertEqual(
            [c.args for c in mock_cmd.call_args_list],
            [
                (["ruff", "check", "pkg", "--fix"], "Ruff Lint"),
                (["ruff", "format", "pkg"], "Ruff Format"),
                (["isort", "pkg"], "isort"),
            ],
        )

    def test_run_all_short_circuits_without_venv(self):
        runner = lint_utils.LintRunner("pkg")
        with patch.object(runner, "_ensure_venv", return_value=False):
            ok, results = runner.run_all()
        self.assertFalse(ok)
        self.assertEqual(results, [])

    def test_run_all_aggregates_results(self):
        runner = lint_utils.LintRunner("pkg")
        with (
            patch.object(runner, "_ensure_venv", return_value=True),
            patch.object(runner, "run_ruff_lint", return_value=lint_utils.LintResult("Ruff Lint", True)),
            patch.object(runner, "run_ruff_format", return_value=lint_utils.LintResult("Ruff Format", True)),
            patch.object(runner, "run_isort", return_value=lint_utils.LintResult("isort", False, error="unsorted")),
            patch.object(runner, "run_mypy", return_value=lint_utils.LintResult("mypy", True)),
            patch.object(runner, "run_bandit", return_value=lint_utils.LintResult("Bandit", True)),
        ):
            ok, results = runner.run_all()
        self.assertFalse(ok)
        self.assertEqual(len(results), 5)

    def test_print_summary_empty_and_mixed(self):
        runner = lint_utils.LintRunner("pkg")
        buf = io.StringIO()
        with redirect_stdout(buf):
            runner.print_summary()
        self.assertIn("No linting results", buf.getvalue())

        runner.results = [
            lint_utils.LintResult("Ruff Lint", True),
            lint_utils.LintResult("mypy", False, error="line1\nline2\nline3\nline4"),
        ]
        buf = io.StringIO()
        with redirect_stdout(buf):
            runner.print_summary()
        out = buf.getvalue()
        self.assertIn("1/2 tools passed", out)
        self.assertIn("line1", out)
        self.assertIn("line3", out)
        self.assertNotIn("line4", out)
        self.assertIn("./run_lint.sh pkg fix", out)


class TestModuleHelpers(unittest.TestCase):
    def test_run_lint_check_pass_and_fail(self):
        with patch.object(lint_utils.LintRunner, "run_all", return_value=(True, [])):
            ok, msg = lint_utils.run_lint_check("pkg")
        self.assertTrue(ok)
        self.assertIn("All linting checks passed", msg)

        failed = [
            lint_utils.LintResult("Ruff Lint", True),
            lint_utils.LintResult("mypy", False),
            lint_utils.LintResult("Bandit", False),
        ]
        with patch.object(lint_utils.LintRunner, "run_all", return_value=(False, failed)):
            ok, msg = lint_utils.run_lint_check("pkg")
        self.assertFalse(ok)
        self.assertEqual(msg, "❌ Linting failed: mypy, Bandit")

    def test_should_run_linting_env_flags(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(lint_utils.should_run_linting())
        for val in ("true", "TRUE", "1", "yes"):
            with patch.dict(os.environ, {"SKIP_LINT": val}, clear=True):
                self.assertFalse(lint_utils.should_run_linting())
        with patch.dict(os.environ, {"CI": "true"}, clear=True):
            self.assertFalse(lint_utils.should_run_linting())
        with patch.dict(os.environ, {"CI": "true", "ENABLE_LINT_IN_CI": "1"}, clear=True):
            self.assertTrue(lint_utils.should_run_linting())


if __name__ == "__main__":
    unittest.main()
