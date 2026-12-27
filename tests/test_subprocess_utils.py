"""Offline unit tests for .claude/commands/subprocess_utils.py."""

import importlib.util
import logging
import pathlib
import subprocess
import unittest
from unittest import mock


def _load_subprocess_utils():
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    module_path = repo_root / ".claude" / "commands" / "subprocess_utils.py"
    spec = importlib.util.spec_from_file_location("subprocess_utils", module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


subprocess_utils = _load_subprocess_utils()


class TestValidateTmuxSessionName(unittest.TestCase):
    def test_valid_names(self):
        for name in ("a", "session1", "my_session-2.0", "A" * 64):
            with self.subTest(name=name):
                self.assertTrue(subprocess_utils.validate_tmux_session_name(name))

    def test_invalid_names(self):
        for name in (
            "",
            "-leading-hyphen",
            "has:colon",
            "has space",
            "bad;cmd",
            "a/b",
            "A" * 65,
        ):
            with self.subTest(name=name):
                self.assertFalse(subprocess_utils.validate_tmux_session_name(name))


class TestSanitizeLogContent(unittest.TestCase):
    def test_empty_and_plain_text(self):
        self.assertEqual(subprocess_utils.sanitize_log_content(""), "")
        self.assertEqual(
            subprocess_utils.sanitize_log_content("normal log line"),
            "normal log line",
        )

    def test_truncation_boundary(self):
        exact = "x" * 20
        self.assertEqual(subprocess_utils.sanitize_log_content(exact, max_length=20), exact)
        over = "x" * 21
        self.assertEqual(
            subprocess_utils.sanitize_log_content(over, max_length=20),
            ("x" * 20) + "... [TRUNCATED]",
        )

    def test_redacts_common_credentials(self):
        jwt = "eyJ" + ("a" * 22) + "." + ("b" * 22) + "." + ("c" * 22)
        samples = [
            f"api_key={'a' * 24}",
            f"token: {'b' * 24}",
            f"secret={'c' * 24}",
            f"password={'d' * 24}",
            f"Bearer {'e' * 24}",
            f"Authorization: Basic {'f' * 24}",
            jwt,
            "ghp_" + ("1" * 36),
            "github_pat_" + ("2" * 40),
            "glpat-" + ("3" * 24),
            "xoxb-" + ("4" * 24),
            "sk-" + ("5" * 24),
            "AIza" + ("6" * 24),
        ]
        for sample in samples:
            with self.subTest(sample=sample[:18]):
                sanitized = subprocess_utils.sanitize_log_content(sample)
                self.assertIn("[REDACTED_CREDENTIAL]", sanitized)
                self.assertNotIn(sample, sanitized)

    def test_short_non_matching_values_preserved(self):
        text = "token=short123 sk-too-short"
        self.assertEqual(subprocess_utils.sanitize_log_content(text), text)


class TestRunCmdSafe(unittest.TestCase):
    def test_empty_commands_raise_value_error(self):
        for cmd in ([], "", "   "):
            with self.subTest(cmd=cmd):
                with self.assertRaises(ValueError):
                    subprocess_utils.run_cmd_safe(cmd)

    def test_list_command_forwards_arguments_and_sanitizes_logs(self):
        fake_secret = "ghp_" + ("A" * 36)
        completed = subprocess.CompletedProcess(
            args=["echo", "hi"],
            returncode=0,
            stdout=f"ok {fake_secret}",
            stderr="",
        )
        with mock.patch.object(subprocess_utils.subprocess, "run", return_value=completed) as run_mock:
            with self.assertLogs(subprocess_utils.logger, level=logging.DEBUG) as logs:
                result = subprocess_utils.run_cmd_safe(
                    ["curl", "--token", "supersecret", "https://example.com"],
                    timeout=30,
                    cwd="/tmp",
                    check=True,
                )

        self.assertIs(result, completed)
        run_mock.assert_called_once_with(
            ["curl", "--token", "supersecret", "https://example.com"],
            timeout=30,
            capture_output=True,
            text=True,
            check=True,
            cwd="/tmp",
        )
        joined = "\n".join(logs.output)
        self.assertNotIn("supersecret", joined)
        self.assertIn("[REDACTED]", joined)
        self.assertNotIn(fake_secret, joined)
        self.assertIn("[REDACTED_CREDENTIAL]", joined)

    def test_string_command_warns_on_shell_metacharacters(self):
        completed = subprocess.CompletedProcess(args=["echo"], returncode=0, stdout="ok", stderr="")
        with mock.patch.object(subprocess_utils.subprocess, "run", return_value=completed) as run_mock:
            with self.assertLogs(subprocess_utils.logger, level=logging.WARNING) as logs:
                subprocess_utils.run_cmd_safe("echo a && echo b")

        run_mock.assert_called_once()
        self.assertEqual(run_mock.call_args.args[0], ["echo", "a", "&&", "echo", "b"])
        self.assertTrue(any("shell metacharacters" in line for line in logs.output))

    def test_timeout_expired_logs_sanitized_partial_output_and_reraises(self):
        fake_secret = "sk-" + ("Z" * 24)
        err = subprocess.TimeoutExpired(
            cmd=["sleep", "10"],
            timeout=5,
            output=f"partial {fake_secret}",
            stderr="err tail",
        )
        with mock.patch.object(subprocess_utils.subprocess, "run", side_effect=err):
            with self.assertLogs(subprocess_utils.logger, level=logging.DEBUG) as logs:
                with self.assertRaises(subprocess.TimeoutExpired):
                    subprocess_utils.run_cmd_safe(["sleep", "10"], timeout=5)

        joined = "\n".join(logs.output)
        self.assertIn("timed out after 5 seconds", joined)
        self.assertNotIn(fake_secret, joined)
        self.assertIn("[REDACTED_CREDENTIAL]", joined)
        self.assertIn("err tail", joined)

    def test_called_process_error_logs_sanitized_output_and_reraises(self):
        fake_secret = "glpat-" + ("9" * 24)
        err = subprocess.CalledProcessError(
            returncode=2,
            cmd=["cmd"],
            output="out line",
            stderr=f"bad {fake_secret}",
        )
        with mock.patch.object(subprocess_utils.subprocess, "run", side_effect=err):
            with self.assertLogs(subprocess_utils.logger, level=logging.DEBUG) as logs:
                with self.assertRaises(subprocess.CalledProcessError):
                    subprocess_utils.run_cmd_safe(["cmd"], check=True)

        joined = "\n".join(logs.output)
        self.assertIn("failed with return code 2", joined)
        self.assertNotIn(fake_secret, joined)
        self.assertIn("[REDACTED_CREDENTIAL]", joined)
        self.assertIn("out line", joined)

    def test_unexpected_exception_logs_and_reraises(self):
        with mock.patch.object(
            subprocess_utils.subprocess, "run", side_effect=FileNotFoundError("no such bin")
        ):
            with self.assertLogs(subprocess_utils.logger, level=logging.ERROR) as logs:
                with self.assertRaises(FileNotFoundError):
                    subprocess_utils.run_cmd_safe(["missing-bin"])

        self.assertTrue(any("Unexpected error executing command" in line for line in logs.output))

    def test_redacts_env_and_bearer_and_short_password_in_command_log(self):
        completed = subprocess.CompletedProcess(args=["cmd"], returncode=0, stdout="", stderr="")
        cmd = [
            "env",
            "GITHUB_TOKEN=ghsec123",
            "cmd",
            "-p",
            "pw123",
            "Authorization: Bearer tok123",
        ]
        with mock.patch.object(subprocess_utils.subprocess, "run", return_value=completed):
            with self.assertLogs(subprocess_utils.logger, level=logging.DEBUG) as logs:
                subprocess_utils.run_cmd_safe(cmd)

        joined = "\n".join(logs.output)
        for secret in ("ghsec123", "pw123"):
            self.assertNotIn(secret, joined)
        self.assertIn("GITHUB_TOKEN=[REDACTED]", joined)
        self.assertIn("-p [REDACTED]", joined)


if __name__ == "__main__":
    unittest.main()
