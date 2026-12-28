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

HOOK_PATH = Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "python_async_lint.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("python_async_lint", HOOK_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PAL = _load_module()


class IsPythonFileTests(unittest.TestCase):
    def test_accepts_py_extension_only(self):
        self.assertTrue(PAL._is_python_file("src/app.py"))
        self.assertTrue(PAL._is_python_file("a.py"))
        self.assertFalse(PAL._is_python_file("src/app.pyc"))
        self.assertFalse(PAL._is_python_file("src/app.pyi"))
        self.assertFalse(PAL._is_python_file("src/app.PY"))
        self.assertFalse(PAL._is_python_file(""))


class IsSafePathTests(unittest.TestCase):
    def test_rejects_empty_and_control_characters(self):
        self.assertFalse(PAL._is_safe_path("", "/repo"))
        self.assertFalse(PAL._is_safe_path("a\nb.py", "/repo"))
        self.assertFalse(PAL._is_safe_path("a\rb.py", "/repo"))
        self.assertFalse(PAL._is_safe_path("a\tb.py", "/repo"))

    def test_rejects_absolute_and_traversal_paths(self):
        self.assertFalse(PAL._is_safe_path("/etc/passwd.py", "/repo"))
        self.assertFalse(PAL._is_safe_path("../outside.py", "/repo"))
        self.assertFalse(PAL._is_safe_path("sub/../../outside.py", "/repo"))

    def test_allows_normalized_paths_inside_root(self):
        self.assertTrue(PAL._is_safe_path("src/mod.py", "/repo"))
        self.assertTrue(PAL._is_safe_path("src/../pkg/mod.py", "/repo"))
        self.assertTrue(PAL._is_safe_path("./mod.py", "/repo"))

    def test_returns_false_on_commonpath_value_error(self):
        with mock.patch.object(PAL.os.path, "commonpath", side_effect=ValueError("different drives")):
            self.assertFalse(PAL._is_safe_path("src/mod.py", "/repo"))


class LoadPayloadTests(unittest.TestCase):
    def test_returns_none_when_stdin_none_or_closed(self):
        with mock.patch.object(PAL.sys, "stdin", None):
            self.assertIsNone(PAL._load_payload())

        closed_stream = io.StringIO('{"tool_name": "Write"}')
        closed_stream.close()
        with mock.patch.object(PAL.sys, "stdin", closed_stream):
            self.assertIsNone(PAL._load_payload())

    def test_returns_none_when_stdin_is_tty(self):
        tty_stream = mock.MagicMock()
        tty_stream.closed = False
        tty_stream.isatty.return_value = True
        with mock.patch.object(PAL.sys, "stdin", tty_stream):
            self.assertIsNone(PAL._load_payload())
        tty_stream.read.assert_not_called()

    def test_handles_isatty_value_error_and_reads_json(self):
        stream = mock.MagicMock()
        stream.closed = False
        stream.isatty.side_effect = ValueError("detached")
        stream.read.return_value = '{"tool_name": "Write", "tool_input": {"file_path": "a.py"}}'
        with mock.patch.object(PAL.sys, "stdin", stream):
            self.assertEqual(
                PAL._load_payload(),
                {"tool_name": "Write", "tool_input": {"file_path": "a.py"}},
            )

    def test_returns_none_for_whitespace_or_invalid_json(self):
        with mock.patch.object(PAL.sys, "stdin", io.StringIO("   \n\t ")):
            self.assertIsNone(PAL._load_payload())

        with mock.patch.object(PAL.sys, "stdin", io.StringIO("{not json")), mock.patch.object(
            PAL, "_safe_print"
        ) as mock_print:
            self.assertIsNone(PAL._load_payload())
        mock_print.assert_called_once()
        self.assertIn("non-JSON payload", mock_print.call_args[0][0])


class GetRepoRootTests(unittest.TestCase):
    def test_falls_back_to_cwd_when_git_missing(self):
        with mock.patch.object(PAL.shutil, "which", return_value=None), mock.patch.object(
            PAL.os, "getcwd", return_value="/fallback"
        ):
            self.assertEqual(PAL._get_repo_root(), "/fallback")

    def test_falls_back_to_cwd_on_git_error_or_empty_output(self):
        with mock.patch.object(PAL.shutil, "which", return_value="/usr/bin/git"), mock.patch.object(
            PAL.subprocess, "run", side_effect=subprocess.CalledProcessError(128, ["git"])
        ), mock.patch.object(PAL.os, "getcwd", return_value="/fallback"):
            self.assertEqual(PAL._get_repo_root(), "/fallback")

        empty = subprocess.CompletedProcess(["git"], 0, stdout="\n")
        with mock.patch.object(PAL.shutil, "which", return_value="/usr/bin/git"), mock.patch.object(
            PAL.subprocess, "run", return_value=empty
        ), mock.patch.object(PAL.os, "getcwd", return_value="/fallback"):
            self.assertEqual(PAL._get_repo_root(), "/fallback")

    def test_returns_stripped_git_toplevel(self):
        completed = subprocess.CompletedProcess(["git"], 0, stdout="/repo/root\n")
        with mock.patch.object(PAL.shutil, "which", return_value="/usr/bin/git"), mock.patch.object(
            PAL.subprocess, "run", return_value=completed
        ):
            self.assertEqual(PAL._get_repo_root(), "/repo/root")


class BuildCommandsTests(unittest.TestCase):
    def test_pre_commit_short_circuits_other_linters(self):
        bins = {
            "pre-commit": "/bin/pre-commit",
            "ruff": "/bin/ruff",
            "isort": "/bin/isort",
            "mypy": "/bin/mypy",
            "bandit": "/bin/bandit",
        }
        with mock.patch.object(PAL.shutil, "which", side_effect=bins.get):
            self.assertEqual(
                PAL._build_commands("/repo", "pkg/a.py"),
                [["/bin/pre-commit", "run", "--files", "pkg/a.py"]],
            )

    def test_fallback_linters_with_and_without_pyproject(self):
        bins = {
            "ruff": "/bin/ruff",
            "isort": "/bin/isort",
            "mypy": "/bin/mypy",
            "bandit": "/bin/bandit",
        }
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(PAL.shutil, "which", side_effect=bins.get):
                cmds_no_cfg = PAL._build_commands(tmp, "pkg/a.py")
            self.assertEqual(
                cmds_no_cfg,
                [
                    ["/bin/ruff", "check", "pkg/a.py"],
                    ["/bin/ruff", "format", "--check", "pkg/a.py"],
                    ["/bin/isort", "pkg/a.py", "--check-only", "--diff"],
                    ["/bin/mypy", "pkg/a.py"],
                    ["/bin/bandit", "-r", "pkg/a.py"],
                ],
            )

            pyproject = os.path.join(tmp, "pyproject.toml")
            Path(pyproject).write_text("[tool.ruff]\n", encoding="utf-8")
            with mock.patch.object(PAL.shutil, "which", side_effect=bins.get):
                cmds_with_cfg = PAL._build_commands(tmp, "pkg/a.py")
            self.assertEqual(cmds_with_cfg[-1], ["/bin/bandit", "-c", pyproject, "-r", "pkg/a.py"])

    def test_returns_empty_when_no_tools_available(self):
        with mock.patch.object(PAL.shutil, "which", return_value=None):
            self.assertEqual(PAL._build_commands("/repo", "pkg/a.py"), [])


class RunWorkerAndLaunchTests(unittest.TestCase):
    def test_run_worker_missing_or_invalid_payload_returns_one_and_unlinks(self):
        with mock.patch.object(PAL, "_safe_print"):
            self.assertEqual(PAL._run_worker("/nonexistent/payload_1648z.json"), 1)

        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tmp:
            tmp.write("{invalid")
            payload_path = tmp.name
        with mock.patch.object(PAL, "_safe_print"):
            rc = PAL._run_worker(payload_path)
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(payload_path))

    def test_run_worker_missing_root_or_log_file_returns_one(self):
        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tmp:
            json.dump({"commands": []}, tmp)
            payload_path = tmp.name
        with mock.patch.object(PAL, "_safe_print"):
            rc = PAL._run_worker(payload_path)
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(payload_path))

    def test_run_worker_skips_invalid_commands_and_keeps_first_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_file = os.path.join(tmp, "logs", "lint.log")
            payload_path = os.path.join(tmp, "payload.json")
            with open(payload_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "root": tmp,
                        "log_file": log_file,
                        "commands": [
                            "not-a-list",
                            [],
                            ["cmd1", "a.py"],
                            ["cmd2", "a.py"],
                            ["cmd3", "a.py"],
                        ],
                    },
                    handle,
                )

            results = [
                subprocess.CompletedProcess(["cmd1"], 0),
                subprocess.CompletedProcess(["cmd2"], 2),
                subprocess.CompletedProcess(["cmd3"], 5),
            ]
            with mock.patch.object(PAL.subprocess, "run", side_effect=results) as mock_run:
                rc = PAL._run_worker(payload_path)

            self.assertEqual(rc, 2)
            self.assertEqual(mock_run.call_count, 3)
            self.assertFalse(os.path.exists(payload_path))
            log_text = Path(log_file).read_text(encoding="utf-8")
            self.assertIn("$ cmd1 a.py", log_text)
            self.assertIn("[exit code 2]", log_text)
            self.assertIn("[exit code 5]", log_text)
            self.assertIn("finished with errors", log_text)

    def test_launch_async_cleans_up_payload_on_popen_oserror(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_file = os.path.join(tmp, "logs", "out.log")
            with mock.patch.object(
                PAL.subprocess, "Popen", side_effect=OSError("spawn failed")
            ), mock.patch.object(PAL, "_safe_print") as mock_print, mock.patch.object(
                PAL.os, "unlink"
            ) as mock_unlink:
                PAL._launch_async([["ruff", "check", "a.py"]], tmp, log_file)

            mock_print.assert_called_once()
            self.assertIn("failed to launch async worker", mock_print.call_args[0][0])
            mock_unlink.assert_called_once()
            payload_path = mock_unlink.call_args[0][0]
            if os.path.exists(payload_path):
                os.unlink(payload_path)


class MainFlowTests(unittest.TestCase):
    def test_main_skips_non_write_missing_and_unsafe_paths(self):
        cases = [
            None,
            {"tool_name": "Read", "tool_input": {"file_path": "a.py"}},
            {"tool_name": "Write", "tool_input": {}},
            {"tool_name": "Write", "tool_input": {"file_path": "README.md"}},
        ]
        for payload in cases:
            with mock.patch.object(PAL, "_load_payload", return_value=payload), mock.patch.object(
                PAL, "_launch_async"
            ) as mock_launch:
                self.assertEqual(PAL.main(), 0)
            mock_launch.assert_not_called()

        with tempfile.TemporaryDirectory() as tmp:
            unsafe_payload = {"tool_name": "Write", "tool_input": {"file_path": "../evil.py"}}
            with mock.patch.object(PAL, "_load_payload", return_value=unsafe_payload), mock.patch.object(
                PAL, "_get_repo_root", return_value=tmp
            ), mock.patch.object(PAL, "_launch_async") as mock_launch, mock.patch.object(
                PAL, "_safe_print"
            ) as mock_print:
                self.assertEqual(PAL.main(), 0)
            mock_launch.assert_not_called()
            mock_print.assert_called_once()
            self.assertIn("unsafe path", mock_print.call_args[0][0])

    def test_main_happy_path_launches_async_for_existing_python_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "pkg" / "mod.py"
            target.parent.mkdir(parents=True)
            target.write_text("x = 1\n", encoding="utf-8")

            payload = {"tool_name": "Write", "tool_input": {"file_path": "pkg/mod.py"}}
            with mock.patch.object(PAL, "_load_payload", return_value=payload), mock.patch.object(
                PAL, "_get_repo_root", return_value=tmp
            ), mock.patch.object(
                PAL, "_build_commands", return_value=[["ruff", "check", "pkg/mod.py"]]
            ), mock.patch.object(PAL, "_launch_async") as mock_launch, mock.patch.object(
                PAL, "_safe_print"
            ) as mock_print:
                self.assertEqual(PAL.main(), 0)

            mock_launch.assert_called_once()
            cmds, root, log_file = mock_launch.call_args[0]
            self.assertEqual(cmds, [["ruff", "check", "pkg/mod.py"]])
            self.assertEqual(root, os.path.abspath(tmp))
            self.assertTrue(log_file.startswith(os.path.join(root, ".claude", "logs")))
            mock_print.assert_called_once()
            self.assertIn("launched async lint for pkg/mod.py", mock_print.call_args[0][0])

    def test_main_skips_when_no_commands_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "mod.py"
            target.write_text("x = 1\n", encoding="utf-8")

            payload = {"tool_name": "Write", "tool_input": {"file_path": "mod.py"}}
            with mock.patch.object(PAL, "_load_payload", return_value=payload), mock.patch.object(
                PAL, "_get_repo_root", return_value=tmp
            ), mock.patch.object(PAL, "_build_commands", return_value=[]), mock.patch.object(
                PAL, "_launch_async"
            ) as mock_launch, mock.patch.object(PAL, "_safe_print") as mock_print:
                self.assertEqual(PAL.main(), 0)

            mock_launch.assert_not_called()
            mock_print.assert_called_once()
            self.assertIn("no lint commands available", mock_print.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
