#!/usr/bin/env python3
"""Offline stdlib unit tests for .claude/hooks/python_async_lint.py."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / ".claude" / "hooks" / "python_async_lint.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("python_async_lint", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


lint_hook = _load_module()


class TestIsPythonFile(unittest.TestCase):
    def test_accepts_py_extension(self) -> None:
        self.assertTrue(lint_hook._is_python_file("script.py"))
        self.assertTrue(lint_hook._is_python_file("dir/nested/module.py"))

    def test_rejects_non_py_extensions(self) -> None:
        for path in ("script.pyi", "notes.txt", "app.js", "script.py.bak", ""):
            with self.subTest(path=path):
                self.assertFalse(lint_hook._is_python_file(path))


class TestIsSafePath(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = self.tmpdir.name

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_allows_relative_paths_within_root(self) -> None:
        for path in ("foo.py", "a/b/c.py", "./sub/file.py", "a/b/../c.py"):
            with self.subTest(path=path):
                self.assertTrue(lint_hook._is_safe_path(path, self.root))

    def test_rejects_empty_and_control_chars(self) -> None:
        for path in ("", "foo\nbar.py", "foo\rbar.py", "foo\tbar.py"):
            with self.subTest(path=path):
                self.assertFalse(lint_hook._is_safe_path(path, self.root))

    def test_rejects_absolute_and_parent_traversal(self) -> None:
        abs_path = os.path.join(self.root, "foo.py")
        for path in (abs_path, "/etc/passwd.py", "../outside.py", "a/../../outside.py"):
            with self.subTest(path=path):
                self.assertFalse(lint_hook._is_safe_path(path, self.root))


class TestLoadPayload(unittest.TestCase):
    def test_valid_json(self) -> None:
        data = {"tool_name": "Write", "tool_input": {"file_path": "a.py"}}
        with mock.patch.object(lint_hook.sys, "stdin", io.StringIO(json.dumps(data))):
            self.assertEqual(lint_hook._load_payload(), data)

    def test_empty_and_whitespace_stdin(self) -> None:
        for raw in ("", "   \n\t "):
            with self.subTest(raw=raw):
                with mock.patch.object(lint_hook.sys, "stdin", io.StringIO(raw)):
                    self.assertIsNone(lint_hook._load_payload())

    def test_invalid_json_logs_and_returns_none(self) -> None:
        with (
            mock.patch.object(lint_hook.sys, "stdin", io.StringIO("{not-json")),
            mock.patch.object(lint_hook, "_safe_print") as mock_print,
        ):
            self.assertIsNone(lint_hook._load_payload())
            mock_print.assert_called_once()
            self.assertIn("non-JSON", mock_print.call_args[0][0])

    def test_tty_stdin_returns_none(self) -> None:
        fake_stdin = mock.MagicMock()
        fake_stdin.closed = False
        fake_stdin.isatty.return_value = True
        with mock.patch.object(lint_hook.sys, "stdin", fake_stdin):
            self.assertIsNone(lint_hook._load_payload())
        fake_stdin.read.assert_not_called()

    def test_closed_stdin_returns_none(self) -> None:
        fake_stdin = mock.MagicMock()
        fake_stdin.closed = True
        with mock.patch.object(lint_hook.sys, "stdin", fake_stdin):
            self.assertIsNone(lint_hook._load_payload())


class TestGetRepoRoot(unittest.TestCase):
    def test_returns_git_toplevel(self) -> None:
        completed = subprocess.CompletedProcess(["git"], 0, stdout="/repo/root\n")
        with (
            mock.patch.object(lint_hook.shutil, "which", return_value="/usr/bin/git"),
            mock.patch.object(lint_hook.subprocess, "run", return_value=completed),
        ):
            self.assertEqual(lint_hook._get_repo_root(), "/repo/root")

    def test_falls_back_to_cwd_when_git_missing(self) -> None:
        with (
            mock.patch.object(lint_hook.shutil, "which", return_value=None),
            mock.patch.object(lint_hook.os, "getcwd", return_value="/fallback"),
        ):
            self.assertEqual(lint_hook._get_repo_root(), "/fallback")

    def test_falls_back_to_cwd_on_git_error(self) -> None:
        with (
            mock.patch.object(lint_hook.shutil, "which", return_value="/usr/bin/git"),
            mock.patch.object(
                lint_hook.subprocess,
                "run",
                side_effect=subprocess.CalledProcessError(128, ["git"]),
            ),
            mock.patch.object(lint_hook.os, "getcwd", return_value="/fallback"),
        ):
            self.assertEqual(lint_hook._get_repo_root(), "/fallback")


class TestBuildCommands(unittest.TestCase):
    def test_prefers_pre_commit_when_available(self) -> None:
        def fake_which(name: str) -> str | None:
            return f"/bin/{name}" if name in {"pre-commit", "ruff"} else None

        with mock.patch.object(lint_hook.shutil, "which", side_effect=fake_which):
            cmds = lint_hook._build_commands("/repo", "src/app.py")
        self.assertEqual(cmds, [["/bin/pre-commit", "run", "--files", "src/app.py"]])

    def test_builds_fallback_linters_with_pyproject(self) -> None:
        available = {
            "ruff": "/bin/ruff",
            "isort": "/bin/isort",
            "mypy": "/bin/mypy",
            "bandit": "/bin/bandit",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            pyproject = Path(tmpdir) / "pyproject.toml"
            pyproject.write_text("[tool.ruff]\n", encoding="utf-8")
            with mock.patch.object(
                lint_hook.shutil, "which", side_effect=lambda name: available.get(name)
            ):
                cmds = lint_hook._build_commands(tmpdir, "src/app.py")

        self.assertEqual(
            cmds,
            [
                ["/bin/ruff", "check", "src/app.py"],
                ["/bin/ruff", "format", "--check", "src/app.py"],
                ["/bin/isort", "src/app.py", "--check-only", "--diff"],
                ["/bin/mypy", "src/app.py"],
                ["/bin/bandit", "-c", str(pyproject), "-r", "src/app.py"],
            ],
        )

    def test_bandit_without_pyproject_and_empty_when_no_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(
                lint_hook.shutil,
                "which",
                side_effect=lambda name: "/bin/bandit" if name == "bandit" else None,
            ):
                cmds = lint_hook._build_commands(tmpdir, "a.py")
            self.assertEqual(cmds, [["/bin/bandit", "-r", "a.py"]])

            with mock.patch.object(lint_hook.shutil, "which", return_value=None):
                self.assertEqual(lint_hook._build_commands(tmpdir, "a.py"), [])


class TestRunWorkerAndLaunch(unittest.TestCase):
    def test_run_worker_executes_commands_and_cleans_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = os.path.join(tmpdir, "logs", "lint.log")
            payload_path = os.path.join(tmpdir, "payload.json")
            payload = {
                "root": tmpdir,
                "log_file": log_file,
                "commands": [
                    [],
                    "skip-non-list",
                    ["echo", "ok"],
                    ["fail", "step"],
                ],
            }
            Path(payload_path).write_text(json.dumps(payload), encoding="utf-8")

            side_effects = [
                subprocess.CompletedProcess(["echo", "ok"], 0),
                subprocess.CompletedProcess(["fail", "step"], 2),
            ]
            with mock.patch.object(lint_hook.subprocess, "run", side_effect=side_effects) as run_mock:
                rc = lint_hook._run_worker(payload_path)

            self.assertEqual(rc, 2)
            self.assertFalse(os.path.exists(payload_path))
            self.assertEqual(run_mock.call_count, 2)
            log_text = Path(log_file).read_text(encoding="utf-8")
            self.assertIn("$ echo ok", log_text)
            self.assertIn("[exit code 0]", log_text)
            self.assertIn("$ fail step", log_text)
            self.assertIn("[exit code 2]", log_text)
            self.assertIn("finished with errors", log_text)

    def test_run_worker_missing_fields_returns_1_and_deletes_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            payload_path = os.path.join(tmpdir, "bad.json")
            Path(payload_path).write_text(json.dumps({"root": tmpdir}), encoding="utf-8")
            with mock.patch.object(lint_hook, "_safe_print") as mock_print:
                rc = lint_hook._run_worker(payload_path)
            self.assertEqual(rc, 1)
            self.assertFalse(os.path.exists(payload_path))
            mock_print.assert_called_once()

    def test_run_worker_invalid_json_returns_1_and_deletes_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            payload_path = os.path.join(tmpdir, "corrupt.json")
            Path(payload_path).write_text("{broken", encoding="utf-8")
            with mock.patch.object(lint_hook, "_safe_print") as mock_print:
                rc = lint_hook._run_worker(payload_path)
            self.assertEqual(rc, 1)
            self.assertFalse(os.path.exists(payload_path))
            mock_print.assert_called_once()

    def test_launch_async_cleans_payload_on_os_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = os.path.join(tmpdir, "logs", "lint.log")
            with (
                mock.patch.object(lint_hook.subprocess, "Popen", side_effect=OSError("boom")),
                mock.patch.object(lint_hook, "_safe_print") as mock_print,
            ):
                lint_hook._launch_async([["ruff", "check", "a.py"]], tmpdir, log_file)
            mock_print.assert_called_once()
            self.assertIn("boom", mock_print.call_args[0][0])


class TestMain(unittest.TestCase):
    def test_skips_non_write_non_py_and_unsafe_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cases = [
                {"tool_name": "Read", "tool_input": {"file_path": "a.py"}},
                {"tool_name": "Write", "tool_input": {"file_path": ""}},
                {"tool_name": "Write", "tool_input": {"file_path": "notes.md"}},
                {"tool_name": "Write", "tool_input": {"file_path": "../escape.py"}},
                {"tool_name": "Write", "tool_input": {"file_path": "missing.py"}},
            ]
            for payload in cases:
                with (
                    self.subTest(payload=payload),
                    mock.patch.object(lint_hook, "_load_payload", return_value=payload),
                    mock.patch.object(lint_hook, "_get_repo_root", return_value=tmpdir),
                    mock.patch.object(lint_hook, "_launch_async") as launch_mock,
                    mock.patch.object(lint_hook, "_safe_print"),
                ):
                    self.assertEqual(lint_hook.main(), 0)
                    launch_mock.assert_not_called()

    def test_launches_async_for_existing_python_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "pkg" / "mod.py"
            target.parent.mkdir(parents=True)
            target.write_text("x = 1\n", encoding="utf-8")

            payload = {"tool_name": "Write", "tool_input": {"file_path": "pkg/mod.py"}}
            cmds = [["/bin/ruff", "check", "pkg/mod.py"]]
            with (
                mock.patch.object(lint_hook, "_load_payload", return_value=payload),
                mock.patch.object(lint_hook, "_get_repo_root", return_value=tmpdir),
                mock.patch.object(lint_hook, "_build_commands", return_value=cmds),
                mock.patch.object(lint_hook, "_launch_async") as launch_mock,
                mock.patch.object(lint_hook, "_safe_print") as print_mock,
            ):
                self.assertEqual(lint_hook.main(), 0)

            launch_mock.assert_called_once()
            passed_cmds, passed_root, passed_log = launch_mock.call_args[0]
            self.assertEqual(passed_cmds, cmds)
            self.assertEqual(passed_root, os.path.abspath(tmpdir))
            self.assertTrue(passed_log.endswith(".log"))
            print_mock.assert_called_once()
            self.assertIn("pkg/mod.py", print_mock.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
