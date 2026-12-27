"""Offline unit tests for .claude/commands/validate_response_format.py."""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".claude" / "commands" / "validate_response_format.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("validate_response_format", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class ValidateResponseFormatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def _run_with_env(self, env_overrides):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env_overrides, clear=True):
            with redirect_stdout(buf):
                rc = self.mod.validate_response_format()
        return rc, buf.getvalue()

    def _write_json(self, tmpdir, content):
        path = Path(tmpdir) / "responses.json"
        path.write_text(json.dumps(content), encoding="utf-8")
        return str(path)

    def test_missing_env_var_returns_1(self):
        rc, out = self._run_with_env({})
        self.assertEqual(rc, 1)
        self.assertIn("RESPONSES_FILE", out)

    def test_empty_env_var_returns_1(self):
        rc, out = self._run_with_env({"RESPONSES_FILE": ""})
        self.assertEqual(rc, 1)
        self.assertIn("RESPONSES_FILE", out)

    def test_file_not_found_returns_1(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = str(Path(tmpdir) / "does_not_exist.json")
            rc, out = self._run_with_env({"RESPONSES_FILE": missing})
        self.assertEqual(rc, 1)
        self.assertIn("not found", out.lower())

    def test_invalid_json_returns_1(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "bad.json"
            path.write_text("{not valid json", encoding="utf-8")
            rc, out = self._run_with_env({"RESPONSES_FILE": str(path)})
        self.assertEqual(rc, 1)
        self.assertIn("Invalid JSON", out)

    def test_missing_responses_key_returns_1(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_json(tmpdir, {"other": []})
            rc, out = self._run_with_env({"RESPONSES_FILE": path})
        self.assertEqual(rc, 1)
        self.assertIn("Missing responses array", out)

    def test_missing_comment_id_returns_1_with_index(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_json(
                tmpdir,
                {
                    "responses": [
                        {"comment_id": 1, "reply_text": "ok"},
                        {"reply_text": "missing id"},
                    ]
                },
            )
            rc, out = self._run_with_env({"RESPONSES_FILE": path})
        self.assertEqual(rc, 1)
        self.assertIn("comment_id", out)
        self.assertIn("response 1", out)

    def test_missing_reply_text_returns_1_with_index(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_json(
                tmpdir,
                {"responses": [{"comment_id": 42}]},
            )
            rc, out = self._run_with_env({"RESPONSES_FILE": path})
        self.assertEqual(rc, 1)
        self.assertIn("reply_text", out)
        self.assertIn("response 0", out)

    def test_non_iterable_responses_caught_and_returns_1(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_json(tmpdir, {"responses": None})
            rc, out = self._run_with_env({"RESPONSES_FILE": path})
        self.assertEqual(rc, 1)
        self.assertIn("validation failed", out.lower())

    def test_valid_empty_responses_returns_0(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_json(tmpdir, {"responses": []})
            rc, out = self._run_with_env({"RESPONSES_FILE": path})
        self.assertEqual(rc, 0)
        self.assertIn("validated", out.lower())

    def test_valid_responses_returns_0(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_json(
                tmpdir,
                {
                    "responses": [
                        {"comment_id": 101, "reply_text": "Fixed in latest commit."},
                        {"comment_id": "102", "reply_text": "Acknowledged."},
                    ]
                },
            )
            rc, out = self._run_with_env({"RESPONSES_FILE": path})
        self.assertEqual(rc, 0)
        self.assertIn("validated", out.lower())

    def test_cli_exit_code_valid_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            valid_path = self._write_json(
                tmpdir, {"responses": [{"comment_id": 1, "reply_text": "Done"}]}
            )
            env = {**os.environ, "RESPONSES_FILE": valid_path}
            ok = subprocess.run(
                [sys.executable, str(SCRIPT_PATH)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ok.returncode, 0)
            self.assertIn("validated", ok.stdout.lower())

            env_missing = {k: v for k, v in os.environ.items() if k != "RESPONSES_FILE"}
            fail = subprocess.run(
                [sys.executable, str(SCRIPT_PATH)],
                env=env_missing,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fail.returncode, 1)


if __name__ == "__main__":
    unittest.main()
