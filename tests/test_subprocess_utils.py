"""Offline stdlib unit tests for .claude/commands/subprocess_utils.py."""

import importlib.util
import pathlib
import subprocess
import unittest
from unittest import mock

MODULE_PATH = (
    pathlib.Path(__file__).resolve().parent.parent
    / ".claude"
    / "commands"
    / "subprocess_utils.py"
)


def _load_subprocess_utils():
    spec = importlib.util.spec_from_file_location("subprocess_utils", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


su = _load_subprocess_utils()


class TestValidateTmuxSessionName(unittest.TestCase):
    def test_valid_names(self):
        for name in ["main", "dev-1", "session_2.0", "a", "A" * 64, "work.0_test-9"]:
            with self.subTest(name=name):
                self.assertTrue(su.validate_tmux_session_name(name))

    def test_invalid_names(self):
        invalid = [
            "",
            None,
            "-leading-dash",
            "has:colon",
            "has space",
            "semi;colon",
            "pipe|name",
            "slash/name",
            "dollar$var",
            "a" * 65,
            "name\nnewline",
        ]
        for name in invalid:
            with self.subTest(name=name):
                self.assertFalse(su.validate_tmux_session_name(name))


class TestSanitizeLogContent(unittest.TestCase):
    def test_empty_returns_empty_string(self):
        self.assertEqual(su.sanitize_log_content(""), "")
        self.assertEqual(su.sanitize_log_content(None), "")

    def test_redacts_key_value_credentials(self):
        val = "x" * 24
        for key in ["api_key", "API-KEY", "token", "secret", "password"]:
            with self.subTest(key=key):
                text = f"{key}={val}"
                self.assertEqual(
                    su.sanitize_log_content(text), "[REDACTED_CREDENTIAL]"
                )

    def test_redacts_bearer_and_authorization_header(self):
        tok = "aB12" * 6
        self.assertIn(
            "[REDACTED_CREDENTIAL]", su.sanitize_log_content(f"Bearer {tok}")
        )
        self.assertIn(
            "[REDACTED_CREDENTIAL]",
            su.sanitize_log_content(f"Authorization: Basic {tok}"),
        )

    def test_redacts_jwt_and_provider_tokens(self):
        samples = [
            "eyJ" + "a" * 22 + "." + "b" * 22 + "." + "c" * 22,
            "ghp_" + "A" * 36,
            "github_pat_" + "B" * 35,
            "glpat-" + "C" * 24,
            "xoxb-" + "D" * 24,
            "sk-" + "E" * 24,
            "AIza" + "F" * 24,
        ]
        for sample in samples:
            with self.subTest(prefix=sample[:6]):
                out = su.sanitize_log_content(f"leaked={sample}")
                self.assertNotIn(sample, out)
                self.assertIn("[REDACTED_CREDENTIAL]", out)

    def test_leaves_plain_text_untouched(self):
        msg = "Build completed cleanly in 3 seconds."
        self.assertEqual(su.sanitize_log_content(msg), msg)

    def test_truncates_with_suffix(self):
        content = "a" * 50
        out = su.sanitize_log_content(content, max_length=10)
        self.assertEqual(out, "a" * 10 + "... [TRUNCATED]")

    def test_exact_max_length_not_truncated(self):
        content = "a" * 10
        self.assertEqual(su.sanitize_log_content(content, max_length=10), content)


class TestRunCmdSafe(unittest.TestCase):
    def test_empty_list_and_string_raise_value_error(self):
        with self.assertRaises(ValueError):
            su.run_cmd_safe([])
        with self.assertRaises(ValueError):
            su.run_cmd_safe("")

    @mock.patch.object(su.subprocess, "run")
    def test_list_command_passes_arguments(self, mock_run):
        expected = subprocess.CompletedProcess(
            args=["echo", "hi"], returncode=0, stdout="hi\n", stderr=""
        )
        mock_run.return_value = expected

        res = su.run_cmd_safe(
            ["echo", "hi"], timeout=30, capture_output=True, text=True, check=True, cwd="/tmp"
        )
        self.assertIs(res, expected)
        mock_run.assert_called_once_with(
            ["echo", "hi"],
            timeout=30,
            capture_output=True,
            text=True,
            check=True,
            cwd="/tmp",
        )

    @mock.patch.object(su.subprocess, "run")
    def test_string_command_warns_on_metacharacters_and_splits(self, mock_run):
        mock_run.return_value = subprocess.CompletedProcess(
            args=["echo", "a|b"], returncode=0, stdout="a|b", stderr=""
        )
        with self.assertLogs(su.logger, level="WARNING") as cm:
            su.run_cmd_safe("echo a|b")
        self.assertTrue(any("shell metacharacters" in m for m in cm.output))
        self.assertEqual(mock_run.call_args.args[0], ["echo", "a|b"])

    @mock.patch.object(su.subprocess, "run")
    def test_redacts_secrets_in_debug_log(self, mock_run):
        mock_run.return_value = subprocess.CompletedProcess(
            args=["curl"], returncode=0, stdout="ok", stderr=""
        )
        secret_tok = "s" * 24
        with self.assertLogs(su.logger, level="DEBUG") as cm:
            su.run_cmd_safe(
                [
                    "curl",
                    "--token",
                    secret_tok,
                    "-p",
                    "mysecretpass",
                    "GITHUB_TOKEN=gh_dummy_val",
                ]
            )
        joined = "\n".join(cm.output)
        self.assertNotIn(secret_tok, joined)
        self.assertNotIn("mysecretpass", joined)
        self.assertNotIn("gh_dummy_val", joined)
        self.assertIn("[REDACTED]", joined)

    @mock.patch.object(su.subprocess, "run")
    def test_timeout_expired_logs_and_reraises(self, mock_run):
        err = subprocess.TimeoutExpired(
            cmd=["sleep", "10"], timeout=1, output="partial-out", stderr="partial-err"
        )
        mock_run.side_effect = err
        with self.assertLogs(su.logger, level="DEBUG") as cm:
            with self.assertRaises(subprocess.TimeoutExpired):
                su.run_cmd_safe(["sleep", "10"], timeout=1)
        joined = "\n".join(cm.output)
        self.assertIn("timed out after 1 seconds", joined)
        self.assertIn("partial-out", joined)
        self.assertIn("partial-err", joined)

    @mock.patch.object(su.subprocess, "run")
    def test_called_process_error_logs_and_reraises(self, mock_run):
        err = subprocess.CalledProcessError(
            returncode=2, cmd=["false"], output="bad-out", stderr="bad-err"
        )
        mock_run.side_effect = err
        with self.assertLogs(su.logger, level="DEBUG") as cm:
            with self.assertRaises(subprocess.CalledProcessError):
                su.run_cmd_safe(["false"], check=True)
        joined = "\n".join(cm.output)
        self.assertIn("return code 2", joined)
        self.assertIn("bad-out", joined)
        self.assertIn("bad-err", joined)

    @mock.patch.object(su.subprocess, "run")
    def test_unexpected_exception_logs_and_reraises(self, mock_run):
        mock_run.side_effect = OSError("no such binary")
        with self.assertLogs(su.logger, level="ERROR") as cm:
            with self.assertRaises(OSError):
                su.run_cmd_safe(["nonexistent_bin"])
        self.assertTrue(any("no such binary" in m for m in cm.output))


if __name__ == "__main__":
    unittest.main()
