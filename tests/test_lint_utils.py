#!/usr/bin/env python3
"""Offline stdlib unit tests for .claude/commands/lint_utils.py."""

from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / ".claude" / "commands" / "lint_utils.py"

SPEC = importlib.util.spec_from_file_location("lint_utils", MODULE_PATH)
lint_utils = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(lint_utils)


class TestLintResult(unittest.TestCase):
    def test_defaults_and_str_pass(self) -> None:
        res = lint_utils.LintResult("Ruff Lint", True)
        self.assertEqual(res.tool_name, "Ruff Lint")
        self.assertTrue(res.success)
        self.assertEqual(res.output, "")
        self.assertEqual(res.error, "")
        self.assertEqual(str(res), "Ruff Lint: ✅ PASS")

    def test_str_fail_with_messages(self) -> None:
        res = lint_utils.LintResult("mypy", False, output="out", error="err")
        self.assertFalse(res.success)
        self.assertEqual(res.output, "out")
        self.assertEqual(res.error, "err")
        self.assertEqual(str(res), "mypy: ❌ FAIL")


class TestFindVenvPath(unittest.TestCase):
    def test_finds_venv_in_cwd_and_parents_within_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv_bin = root / "venv" / "bin"
            venv_bin.mkdir(parents=True)

            # Level 1 (cwd), Level 2 (parent), Level 3 (grandparent)
            level1 = root
            level2 = root / "a"
            level3 = root / "a" / "b"
            level3.mkdir(parents=True)

            for cwd in (level1, level2, level3):
                with mock.patch("os.getcwd", return_value=str(cwd)):
                    runner = lint_utils.LintRunner()
                    self.assertEqual(runner._find_venv_path(), str(venv_bin))

    def test_does_not_find_venv_beyond_traversal_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "venv" / "bin").mkdir(parents=True)
            deep = root / "a" / "b" / "c"
            deep.mkdir(parents=True)

            with mock.patch("os.getcwd", return_value=str(deep)):
                runner = lint_utils.LintRunner()
                self.assertEqual(runner._find_venv_path(), "")

    def test_returns_empty_when_no_venv_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("os.getcwd", return_value=tmp):
                runner = lint_utils.LintRunner()
                self.assertEqual(runner._find_venv_path(), "")


class TestEnsureVenv(unittest.TestCase):
    def test_true_when_virtual_env_set(self) -> None:
        runner = lint_utils.LintRunner()
        with mock.patch.dict(os.environ, {"VIRTUAL_ENV": "/fake/venv"}, clear=False):
            with mock.patch.object(lint_utils.subprocess, "run") as mock_run:
                self.assertTrue(runner._ensure_venv())
                mock_run.assert_not_called()

    def test_true_when_venv_found_on_disk(self) -> None:
        runner = lint_utils.LintRunner()
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch.object(runner, "_find_venv_path", return_value="/x/venv/bin"):
                with redirect_stdout(buf):
                    self.assertTrue(runner._ensure_venv())
        self.assertIn("Virtual environment found", buf.getvalue())

    def test_true_when_system_ruff_available(self) -> None:
        runner = lint_utils.LintRunner()
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch.object(runner, "_find_venv_path", return_value=""):
                with mock.patch.object(lint_utils.subprocess, "run") as mock_run:
                    self.assertTrue(runner._ensure_venv())
                    mock_run.assert_called_once_with(
                        ["ruff", "--version"], capture_output=True, check=True
                    )

    def test_false_when_ruff_missing_or_fails(self) -> None:
        for exc in (
            FileNotFoundError("ruff"),
            subprocess.CalledProcessError(1, ["ruff", "--version"]),
        ):
            runner = lint_utils.LintRunner()
            buf = io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(runner, "_find_venv_path", return_value=""):
                    with mock.patch.object(
                        lint_utils.subprocess, "run", side_effect=exc
                    ):
                        with redirect_stdout(buf):
                            self.assertFalse(runner._ensure_venv())
            self.assertIn("Virtual environment not found", buf.getvalue())


class TestRunCommand(unittest.TestCase):
    def test_success_uses_stdout(self) -> None:
        runner = lint_utils.LintRunner()
        proc = subprocess.CompletedProcess(["ruff"], 0, stdout="clean\n", stderr="warn")
        with mock.patch.dict(os.environ, {"VIRTUAL_ENV": "/v"}, clear=False):
            with mock.patch.object(lint_utils.subprocess, "run", return_value=proc):
                res = runner._run_command(["ruff", "check", "."], "Ruff Lint")
        self.assertTrue(res.success)
        self.assertEqual(res.output, "clean\n")
        self.assertEqual(res.error, "warn")

    def test_empty_stdout_falls_back_to_stderr(self) -> None:
        runner = lint_utils.LintRunner()
        proc = subprocess.CompletedProcess(["mypy"], 1, stdout="", stderr="type error")
        with mock.patch.dict(os.environ, {"VIRTUAL_ENV": "/v"}, clear=False):
            with mock.patch.object(lint_utils.subprocess, "run", return_value=proc):
                res = runner._run_command(["mypy", "src"], "mypy")
        self.assertFalse(res.success)
        self.assertEqual(res.output, "type error")
        self.assertEqual(res.error, "type error")

    def test_resolves_tool_from_venv_when_virtual_env_unset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            venv_bin = Path(tmp) / "venv" / "bin"
            venv_bin.mkdir(parents=True)
            ruff_bin = venv_bin / "ruff"
            ruff_bin.write_text("#!/bin/sh\n")

            runner = lint_utils.LintRunner()
            proc = subprocess.CompletedProcess([str(ruff_bin)], 0, stdout="ok", stderr="")
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(
                    runner, "_find_venv_path", return_value=str(venv_bin)
                ):
                    with mock.patch.object(
                        lint_utils.subprocess, "run", return_value=proc
                    ) as mock_run:
                        res = runner._run_command(["ruff", "check"], "Ruff Lint")

            self.assertTrue(res.success)
            self.assertEqual(mock_run.call_args[0][0][0], str(ruff_bin))

    def test_keeps_command_when_tool_absent_from_venv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            venv_bin = Path(tmp) / "venv" / "bin"
            venv_bin.mkdir(parents=True)

            runner = lint_utils.LintRunner()
            proc = subprocess.CompletedProcess(["bandit"], 0, stdout="ok", stderr="")
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(
                    runner, "_find_venv_path", return_value=str(venv_bin)
                ):
                    with mock.patch.object(
                        lint_utils.subprocess, "run", return_value=proc
                    ) as mock_run:
                        runner._run_command(["bandit", "-r", "."], "Bandit")

            self.assertEqual(mock_run.call_args[0][0][0], "bandit")

    def test_file_not_found_and_generic_exception(self) -> None:
        runner = lint_utils.LintRunner()
        with mock.patch.dict(os.environ, {"VIRTUAL_ENV": "/v"}, clear=False):
            with mock.patch.object(
                lint_utils.subprocess, "run", side_effect=FileNotFoundError("no bin")
            ):
                res = runner._run_command(["nonexistent"], "Ghost")
            self.assertFalse(res.success)
            self.assertEqual(res.error, "Tool 'nonexistent' not found")

            with mock.patch.object(
                lint_utils.subprocess, "run", side_effect=RuntimeError("boom")
            ):
                res2 = runner._run_command(["mypy"], "mypy")
            self.assertFalse(res2.success)
            self.assertEqual(res2.error, "boom")


class TestToolBuilders(unittest.TestCase):
    def test_commands_without_autofix(self) -> None:
        runner = lint_utils.LintRunner(target_dir="pkg", auto_fix=False)
        with mock.patch.object(runner, "_run_command") as mock_cmd:
            runner.run_ruff_lint()
            runner.run_ruff_format()
            runner.run_isort()
            runner.run_mypy()
            runner.run_bandit()

        self.assertEqual(
            mock_cmd.call_args_list,
            [
                mock.call(["ruff", "check", "pkg"], "Ruff Lint"),
                mock.call(["ruff", "format", "pkg", "--diff"], "Ruff Format"),
                mock.call(["isort", "pkg", "--check-only", "--diff"], "isort"),
                mock.call(["mypy", "pkg"], "mypy"),
                mock.call(["bandit", "-r", "pkg", "-f", "txt"], "Bandit"),
            ],
        )

    def test_commands_with_autofix(self) -> None:
        runner = lint_utils.LintRunner(target_dir="src", auto_fix=True)
        with mock.patch.object(runner, "_run_command") as mock_cmd:
            runner.run_ruff_lint()
            runner.run_ruff_format()
            runner.run_isort()

        self.assertEqual(
            mock_cmd.call_args_list,
            [
                mock.call(["ruff", "check", "src", "--fix"], "Ruff Lint"),
                mock.call(["ruff", "format", "src"], "Ruff Format"),
                mock.call(["isort", "src"], "isort"),
            ],
        )


class TestRunAllAndSummary(unittest.TestCase):
    def test_run_all_short_circuits_without_venv(self) -> None:
        runner = lint_utils.LintRunner("src")
        with mock.patch.object(runner, "_ensure_venv", return_value=False):
            ok, results = runner.run_all()
        self.assertFalse(ok)
        self.assertEqual(results, [])

    def test_run_all_aggregates_pass_and_fail(self) -> None:
        runner = lint_utils.LintRunner("src")
        all_ok = [lint_utils.LintResult(f"t{i}", True) for i in range(5)]
        with mock.patch.object(runner, "_ensure_venv", return_value=True):
            with mock.patch.object(runner, "_run_command", side_effect=all_ok):
                ok, results = runner.run_all()
        self.assertTrue(ok)
        self.assertEqual(len(results), 5)

        one_fail = [
            lint_utils.LintResult("Ruff Lint", True),
            lint_utils.LintResult("Ruff Format", True),
            lint_utils.LintResult("isort", False, error="unsorted"),
            lint_utils.LintResult("mypy", True),
            lint_utils.LintResult("Bandit", True),
        ]
        with mock.patch.object(runner, "_ensure_venv", return_value=True):
            with mock.patch.object(runner, "_run_command", side_effect=one_fail):
                ok, results = runner.run_all()
        self.assertFalse(ok)
        self.assertEqual(len(results), 5)

    def test_print_summary_empty(self) -> None:
        runner = lint_utils.LintRunner("src")
        buf = io.StringIO()
        with redirect_stdout(buf):
            runner.print_summary()
        self.assertIn("No linting results to display", buf.getvalue())

    def test_print_summary_truncates_error_lines_and_shows_hint(self) -> None:
        runner = lint_utils.LintRunner("src")
        runner.results = [
            lint_utils.LintResult("Ruff Lint", True),
            lint_utils.LintResult(
                "mypy",
                False,
                output="ignored stdout",
                error="line1\n  \nline2\nline3\nline4",
            ),
            lint_utils.LintResult("isort", False, output="diff line\n", error=""),
        ]
        buf = io.StringIO()
        with redirect_stdout(buf):
            runner.print_summary()
        out = buf.getvalue()
        self.assertIn("Results: 1/3 tools passed", out)
        self.assertIn("line1", out)
        self.assertIn("line2", out)
        self.assertNotIn("line3", out)  # 3rd raw line is index 2 ("line2")
        self.assertNotIn("ignored stdout", out)
        self.assertIn("diff line", out)
        self.assertIn("./run_lint.sh src fix", out)

    def test_print_summary_all_pass_omits_autofix_hint(self) -> None:
        runner = lint_utils.LintRunner("src")
        runner.results = [lint_utils.LintResult("Ruff Lint", True)]
        buf = io.StringIO()
        with redirect_stdout(buf):
            runner.print_summary()
        out = buf.getvalue()
        self.assertIn("Results: 1/1 tools passed", out)
        self.assertNotIn("auto-fix", out)


class TestHelpers(unittest.TestCase):
    def test_run_lint_check_messages(self) -> None:
        with mock.patch.object(
            lint_utils.LintRunner, "run_all", return_value=(True, [])
        ):
            ok, msg = lint_utils.run_lint_check("src")
        self.assertTrue(ok)
        self.assertEqual(msg, "🎉 All linting checks passed!")

        failed = [
            lint_utils.LintResult("Ruff Lint", True),
            lint_utils.LintResult("mypy", False),
            lint_utils.LintResult("Bandit", False),
        ]
        with mock.patch.object(
            lint_utils.LintRunner, "run_all", return_value=(False, failed)
        ):
            ok, msg = lint_utils.run_lint_check("src")
        self.assertFalse(ok)
        self.assertEqual(msg, "❌ Linting failed: mypy, Bandit")

        with mock.patch.object(
            lint_utils.LintRunner, "run_all", return_value=(False, [])
        ):
            ok, msg = lint_utils.run_lint_check("src")
        self.assertFalse(ok)
        self.assertEqual(msg, "❌ Linting failed: ")

    def test_should_run_linting_env_matrix(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(lint_utils.should_run_linting())

        for val in ("true", "TRUE", "1", "yes", "Yes"):
            with mock.patch.dict(os.environ, {"SKIP_LINT": val}, clear=True):
                self.assertFalse(lint_utils.should_run_linting())

        for val in ("false", "0", ""):
            with mock.patch.dict(os.environ, {"SKIP_LINT": val}, clear=True):
                self.assertTrue(lint_utils.should_run_linting())

        with mock.patch.dict(os.environ, {"CI": "true"}, clear=True):
            self.assertFalse(lint_utils.should_run_linting())

        with mock.patch.dict(
            os.environ, {"CI": "true", "ENABLE_LINT_IN_CI": "1"}, clear=True
        ):
            self.assertTrue(lint_utils.should_run_linting())


if __name__ == "__main__":
    unittest.main()
