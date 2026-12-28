#!/usr/bin/env python3
"""Offline edge-case unit tests for .claude/commands/validate_response_format.py."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / ".claude" / "commands" / "validate_response_format.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("validate_response_format", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestValidateResponseFormat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def _run_with_env(self, env_value):
        buf = io.StringIO()
        env = {"RESPONSES_FILE": env_value} if env_value is not None else {}
        with mock.patch.dict(os.environ, env, clear=False):
            if env_value is None:
                os.environ.pop("RESPONSES_FILE", None)
            with contextlib.redirect_stdout(buf):
                rc = self.mod.validate_response_format()
        return rc, buf.getvalue()

    def _write_temp_file(self, content: str) -> str:
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8")
        self.addCleanup(lambda p=tmp.name: os.path.exists(p) and os.unlink(p))
        tmp.write(content)
        tmp.close()
        return tmp.name

    def test_unset_env_returns_1(self):
        rc, out = self._run_with_env(None)
        self.assertEqual(rc, 1)
        self.assertIn("RESPONSES_FILE", out)

    def test_empty_env_returns_1(self):
        rc, out = self._run_with_env("")
        self.assertEqual(rc, 1)
        self.assertIn("RESPONSES_FILE", out)

    def test_missing_file_returns_1(self):
        missing = os.path.join(tempfile.gettempdir(), "does_not_exist_validate_resp_2253z.json")
        rc, out = self._run_with_env(missing)
        self.assertEqual(rc, 1)
        self.assertIn("Response file not found", out)

    def test_invalid_json_returns_1(self):
        path = self._write_temp_file("{not valid json")
        rc, out = self._run_with_env(path)
        self.assertEqual(rc, 1)
        self.assertIn("Invalid JSON format", out)

    def test_missing_responses_key_returns_1(self):
        path = self._write_temp_file(json.dumps({"other": []}))
        rc, out = self._run_with_env(path)
        self.assertEqual(rc, 1)
        self.assertIn("Missing responses array", out)

    def test_top_level_list_returns_1(self):
        path = self._write_temp_file(json.dumps([{"comment_id": 1, "reply_text": "ok"}]))
        rc, out = self._run_with_env(path)
        self.assertEqual(rc, 1)
        self.assertIn("Missing responses array", out)

    def test_empty_responses_list_returns_0(self):
        path = self._write_temp_file(json.dumps({"responses": []}))
        rc, out = self._run_with_env(path)
        self.assertEqual(rc, 0)
        self.assertIn("Response format validated", out)

    def test_valid_multiple_responses_returns_0(self):
        payload = {
            "responses": [
                {"comment_id": 101, "reply_text": "Fixed in latest commit."},
                {"comment_id": "102", "reply_text": "Good catch, updated."},
            ]
        }
        path = self._write_temp_file(json.dumps(payload))
        rc, out = self._run_with_env(path)
        self.assertEqual(rc, 0)
        self.assertIn("Response format validated", out)

    def test_missing_comment_id_reports_index(self):
        payload = {
            "responses": [
                {"comment_id": 1, "reply_text": "ok"},
                {"reply_text": "missing id"},
            ]
        }
        path = self._write_temp_file(json.dumps(payload))
        rc, out = self._run_with_env(path)
        self.assertEqual(rc, 1)
        self.assertIn("Missing comment_id in response 1", out)

    def test_missing_reply_text_reports_index(self):
        payload = {
            "responses": [
                {"comment_id": 42},
            ]
        }
        path = self._write_temp_file(json.dumps(payload))
        rc, out = self._run_with_env(path)
        self.assertEqual(rc, 1)
        self.assertIn("Missing reply_text in response 0", out)

    def test_null_responses_field_returns_1(self):
        path = self._write_temp_file(json.dumps({"responses": None}))
        rc, out = self._run_with_env(path)
        self.assertEqual(rc, 1)
        self.assertIn("Response validation failed", out)

    def test_non_mapping_response_entry_returns_1(self):
        path = self._write_temp_file(json.dumps({"responses": [123]}))
        rc, out = self._run_with_env(path)
        self.assertEqual(rc, 1)
        self.assertIn("Response validation failed", out)

    def test_cli_entrypoint_exit_codes(self):
        valid_path = self._write_temp_file(
            json.dumps({"responses": [{"comment_id": 7, "reply_text": "done"}]})
        )
        ok_env = os.environ.copy()
        ok_env["RESPONSES_FILE"] = valid_path
        ok_proc = subprocess.run(
            [sys.executable, str(MODULE_PATH)],
            env=ok_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok_proc.returncode, 0)
        self.assertIn("Response format validated", ok_proc.stdout)

        bad_env = os.environ.copy()
        bad_env.pop("RESPONSES_FILE", None)
        bad_proc = subprocess.run(
            [sys.executable, str(MODULE_PATH)],
            env=bad_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_proc.returncode, 1)
        self.assertIn("RESPONSES_FILE", bad_proc.stdout)


if __name__ == "__main__":
    unittest.main()
