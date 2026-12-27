"""Offline unit tests for .claude/hooks/python_async_lint.py."""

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

MODULE_PATH = Path(__file__).resolve().parents[1] / "python_async_lint.py"
SPEC = importlib.util.spec_from_file_location("python_async_lint", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
lint_hook = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lint_hook)


class FakeStdin(io.StringIO):
    def __init__(self, content: str, *, is_tty: bool = False) -> None:
        super().__init__(content)
        self._is_tty = is_tty

    def isatty(self) -> bool:
        return self._is_tty


class PythonAsyncLintTests(unittest.TestCase):
    def test_is_python_file(self) -> None:
        self.assertTrue(lint_hook._is_python_file("src/app.py"))
        self.assertFalse(lint_hook._is_python_file("src/app.js"))
        self.assertFalse(lint_hook._is_python_file("src/app.pyc"))
        self.assertFalse(lint_hook._is_python_file(""))

    def test_is_safe_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(lint_hook._is_safe_path("pkg/mod.py", tmp))
            self.assertTrue(lint_hook._is_safe_path("./pkg/mod.py", tmp))
            self.assertFalse(lint_hook._is_safe_path("", tmp))
            self.assertFalse(lint_hook._is_safe_path("pkg/mod.py\n", tmp))
            self.assertFalse(lint_hook._is_safe_path("pkg/\rmod.py", tmp))
            self.assertFalse(lint_hook._is_safe_path("pkg/\tmod.py", tmp))
            self.assertFalse(lint_hook._is_safe_path(os.path.join(tmp, "mod.py"), tmp))
            self.assertFalse(lint_hook._is_safe_path("../outside.py", tmp))
            self.assertFalse(lint_hook._is_safe_path("a/../../outside.py", tmp))

    def test_load_payload_edge_cases(self) -> None:
        with mock.patch.object(lint_hook.sys, "stdin", None):
            self.assertIsNone(lint_hook._load_payload())

        closed = FakeStdin("{}")
        closed.close()
        with mock.patch.object(lint_hook.sys, "stdin", closed):
            self.assertIsNone(lint_hook._load_payload())

        with mock.patch.object(lint_hook.sys, "stdin", FakeStdin("{}", is_tty=True)):
            self.assertIsNone(lint_hook._load_payload())

        with mock.patch.object(lint_hook.sys, "stdin", FakeStdin("   \n\t")):
            self.assertIsNone(lint_hook._load_payload())

        with mock.patch.object(lint_hook.sys, "stdin", FakeStdin("not-json")), mock.patch.object(
            lint_hook, "_safe_print"
        ) as mock_print:
            self.assertIsNone(lint_hook._load_payload())
            mock_print.assert_called_once()

        payload = {"tool_name": "Write", "tool_input": {"file_path": "a.py"}}
        with mock.patch.object(lint_hook.sys, "stdin", FakeStdin(json.dumps(payload))):
            self.assertEqual(lint_hook._load_payload(), payload)

    def test_get_repo_root(self) -> None:
        with mock.patch.object(lint_hook.shutil, "which", return_value=None), mock.patch.object(
            lint_hook.os, "getcwd", return_value="/fallback"
        ):
            self.assertEqual(lint_hook._get_repo_root(), "/fallback")

        completed = subprocess.CompletedProcess(
            args=["git", "rev-parse", "--show-toplevel"],
            returncode=0,
            stdout="/repo/root\n",
        )
        with mock.patch.object(lint_hook.shutil, "which", return_value="/usr/bin/git"), mock.patch.object(
            lint_hook.subprocess, "run", return_value=completed
        ):
            self.assertEqual(lint_hook._get_repo_root(), "/repo/root")

        empty_completed = subprocess.CompletedProcess(
            args=["git", "rev-parse", "--show-toplevel"],
            returncode=0,
            stdout="\n",
        )
        with mock.patch.object(lint_hook.shutil, "which", return_value="/usr/bin/git"), mock.patch.object(
            lint_hook.subprocess, "run", return_value=empty_completed
        ), mock.patch.object(lint_hook.os, "getcwd", return_value="/fallback"):
            self.assertEqual(lint_hook._get_repo_root(), "/fallback")

        with mock.patch.object(lint_hook.shutil, "which", return_value="/usr/bin/git"), mock.patch.object(
            lint_hook.subprocess,
            "run",
            side_effect=subprocess.CalledProcessError(128, "git"),
        ), mock.patch.object(lint_hook.os, "getcwd", return_value="/fallback"):
            self.assertEqual(lint_hook._get_repo_root(), "/fallback")

    def test_build_commands_prefers_pre_commit(self) -> None:
        def fake_which(name: str) -> str | None:
            return f"/bin/{name}"

        with mock.patch.object(lint_hook.shutil, "which", side_effect=fake_which):
            commands = lint_hook._build_commands("/repo", "pkg/a.py")
        self.assertEqual(commands, [["/bin/pre-commit", "run", "--files", "pkg/a.py"]])

    def test_build_commands_fallback_with_and_without_pyproject(self) -> None:
        def fake_which(name: str) -> str | None:
            if name == "pre-commit":
                return None
            return f"/bin/{name}"

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(lint_hook.shutil, "which", side_effect=fake_which):
                commands_no_cfg = lint_hook._build_commands(tmp, "pkg/a.py")
            self.assertEqual(
                commands_no_cfg,
                [
                    ["/bin/ruff", "check", "pkg/a.py"],
                    ["/bin/ruff", "format", "--check", "pkg/a.py"],
                    ["/bin/isort", "pkg/a.py", "--check-only", "--diff"],
                    ["/bin/mypy", "pkg/a.py"],
                    ["/bin/bandit", "-r", "pkg/a.py"],
                ],
            )

            pyproject = Path(tmp) / "pyproject.toml"
            pyproject.write_text("[tool.bandit]\n", encoding="utf-8")
            with mock.patch.object(lint_hook.shutil, "which", side_effect=fake_which):
                commands_with_cfg = lint_hook._build_commands(tmp, "pkg/a.py")
            self.assertEqual(
                commands_with_cfg[-1],
                ["/bin/bandit", "-c", str(pyproject), "-r", "pkg/a.py"],
            )

        with mock.patch.object(lint_hook.shutil, "which", return_value=None):
            self.assertEqual(lint_hook._build_commands("/repo", "pkg/a.py"), [])

    def test_run_worker_invalid_payload_removes_file(self) -> None:
        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tmp:
            tmp.write("{invalid json")
            payload_path = tmp.name

        with mock.patch.object(lint_hook, "_safe_print") as mock_print:
            code = lint_hook._run_worker(payload_path)
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(payload_path))
        mock_print.assert_called_once()

    def test_run_worker_missing_required_fields(self) -> None:
        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tmp:
            json.dump({"root": "", "log_file": ""}, tmp)
            payload_path = tmp.name

        with mock.patch.object(lint_hook, "_safe_print") as mock_print:
            code = lint_hook._run_worker(payload_path)
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(payload_path))
        mock_print.assert_called_once()

    def test_run_worker_executes_commands_and_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = os.path.join(tmp, "logs", "lint.log")
            payload_path = os.path.join(tmp, "payload.json")
            with open(payload_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "root": tmp,
                        "commands": [
                            [],
                            "not-a-list",
                            ["echo", "ok"],
                            ["false"],
                            ["echo", "after"],
                        ],
                        "log_file": log_file,
                    },
                    handle,
                )

            run_results = [
                subprocess.CompletedProcess(args=["echo", "ok"], returncode=0),
                subprocess.CompletedProcess(args=["false"], returncode=2),
                subprocess.CompletedProcess(args=["echo", "after"], returncode=5),
            ]
            with mock.patch.object(lint_hook.subprocess, "run", side_effect=run_results) as mock_run:
                code = lint_hook._run_worker(payload_path)

            self.assertEqual(code, 2)
            self.assertEqual(mock_run.call_count, 3)
            self.assertFalse(os.path.exists(payload_path))
            log_text = Path(log_file).read_text(encoding="utf-8")
            self.assertIn("$ echo ok", log_text)
            self.assertIn("[exit code 0]", log_text)
            self.assertIn("[exit code 2]", log_text)
            self.assertIn("finished with errors", log_text)

    def test_launch_async_spawns_and_handles_os_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = os.path.join(tmp, "logs", "lint.log")
            created_paths: list[str] = []

            def fake_popen(cmd, **kwargs):
                created_paths.append(cmd[-1])
                self.assertEqual(cmd[-2], "--worker")
                self.assertTrue(kwargs["start_new_session"])
                data = json.loads(Path(cmd[-1]).read_text(encoding="utf-8"))
                self.assertEqual(data["root"], tmp)
                self.assertEqual(data["log_file"], log_file)
                return mock.MagicMock()

            with mock.patch.object(lint_hook.subprocess, "Popen", side_effect=fake_popen):
                lint_hook._launch_async([["ruff", "check", "a.py"]], tmp, log_file)

            self.assertEqual(len(created_paths), 1)
            for path in created_paths:
                if os.path.exists(path):
                    os.unlink(path)

            with mock.patch.object(
                lint_hook.subprocess, "Popen", side_effect=OSError("boom")
            ), mock.patch.object(lint_hook, "_safe_print") as mock_print:
                before = set(os.listdir(tempfile.gettempdir()))
                lint_hook._launch_async([["ruff", "check", "a.py"]], tmp, log_file)
                after = set(os.listdir(tempfile.gettempdir()))
            self.assertEqual(before, after)
            mock_print.assert_called_once()

    def test_main_filters_and_launches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            py_file = Path(tmp) / "sample.py"
            py_file.write_text("x = 1\n", encoding="utf-8")

            cases = [
                None,
                {"tool_name": "Read", "tool_input": {"file_path": "sample.py"}},
                {"tool_name": "Write", "tool_input": {}},
                {"tool_name": "Write", "tool_input": {"file_path": "notes.md"}},
                {"tool_name": "Write", "tool_input": {"file_path": "../escape.py"}},
                {"tool_name": "Write", "tool_input": {"file_path": "missing.py"}},
            ]
            for payload in cases:
                with mock.patch.object(lint_hook, "_load_payload", return_value=payload), mock.patch.object(
                    lint_hook, "_get_repo_root", return_value=tmp
                ), mock.patch.object(lint_hook, "_launch_async") as mock_launch, mock.patch.object(
                    lint_hook, "_safe_print"
                ):
                    self.assertEqual(lint_hook.main(), 0)
                    mock_launch.assert_not_called()

            write_payload = {"tool_name": "Write", "tool_input": {"file_path": "sample.py"}}
            with mock.patch.object(lint_hook, "_load_payload", return_value=write_payload), mock.patch.object(
                lint_hook, "_get_repo_root", return_value=tmp
            ), mock.patch.object(lint_hook, "_build_commands", return_value=[]), mock.patch.object(
                lint_hook, "_launch_async"
            ) as mock_launch, mock.patch.object(lint_hook, "_safe_print") as mock_print:
                self.assertEqual(lint_hook.main(), 0)
                mock_launch.assert_not_called()
                mock_print.assert_called_once()

            with mock.patch.object(lint_hook, "_load_payload", return_value=write_payload), mock.patch.object(
                lint_hook, "_get_repo_root", return_value=tmp
            ), mock.patch.object(
                lint_hook, "_build_commands", return_value=[["ruff", "check", "sample.py"]]
            ), mock.patch.object(lint_hook, "_launch_async") as mock_launch, mock.patch.object(
                lint_hook, "_safe_print"
            ) as mock_print:
                self.assertEqual(lint_hook.main(), 0)
                mock_launch.assert_called_once()
                args = mock_launch.call_args[0]
                self.assertEqual(args[0], [["ruff", "check", "sample.py"]])
                self.assertEqual(args[1], os.path.abspath(tmp))
                self.assertTrue(args[2].endswith(".log"))
                mock_print.assert_called_once()


if __name__ == "__main__":
    unittest.main()
