"""Offline unit tests for .claude/hooks/validate_settings.py."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock


HOOK_PATH = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "validate_settings.py"


def _load_validate_settings():
    spec = importlib.util.spec_from_file_location("validate_settings", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _make_response(payload):
    response = mock.Mock()
    response.json.return_value = payload
    return response


SAMPLE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "hooks": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "command": {"type": "string"},
            },
        }
    },
}


class TestRemoveAdditionalPropertiesFalse(unittest.TestCase):
    def setUp(self):
        self.mod = _load_validate_settings()

    def test_removes_top_level_and_nested_dict_keys(self):
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "hooks": {
                    "type": "object",
                    "additionalProperties": True,
                    "properties": {"cmd": {"type": "string"}},
                }
            },
        }
        result = self.mod.remove_additional_properties_false(schema)
        self.assertIs(result, schema)
        self.assertNotIn("additionalProperties", result)
        self.assertNotIn("additionalProperties", result["properties"]["hooks"])
        self.assertEqual(result["properties"]["hooks"]["properties"]["cmd"], {"type": "string"})

    def test_recurses_into_lists_of_dicts(self):
        schema = {
            "anyOf": [
                {"type": "object", "additionalProperties": False},
                {"type": "array", "items": [{"additionalProperties": False, "type": "string"}]},
                "plain-string",
            ]
        }
        result = self.mod.remove_additional_properties_false(schema)
        self.assertNotIn("additionalProperties", result["anyOf"][0])
        self.assertNotIn("additionalProperties", result["anyOf"][1]["items"][0])
        self.assertEqual(result["anyOf"][2], "plain-string")

    def test_leaves_schema_without_key_intact(self):
        schema = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}
        result = self.mod.remove_additional_properties_false(schema)
        self.assertEqual(
            result,
            {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]},
        )

    def test_handles_empty_containers(self):
        self.assertEqual(self.mod.remove_additional_properties_false({}), {})
        self.assertEqual(self.mod.remove_additional_properties_false([]), [])


class TestValidateSettings(unittest.TestCase):
    def setUp(self):
        self.mod = _load_validate_settings()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home_dir = Path(self.tmp.name) / "home"
        self.project_dir = Path(self.tmp.name) / "project"
        self.home_dir.mkdir()
        self.project_dir.mkdir()
        self.orig_cwd = os.getcwd()
        os.chdir(self.project_dir)
        self.addCleanup(os.chdir, self.orig_cwd)

    def _write_settings(self, base_dir: Path, content: str) -> Path:
        claude_dir = base_dir / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)
        settings_path = claude_dir / "settings.json"
        settings_path.write_text(content, encoding="utf-8")
        return settings_path

    def test_no_settings_files_returns_true_without_fetching_schema(self):
        stdout = io.StringIO()
        with (
            mock.patch.object(Path, "home", return_value=self.home_dir),
            mock.patch.object(self.mod.requests, "get") as mock_get,
            contextlib.redirect_stdout(stdout),
        ):
            ok = self.mod.validate_settings()
        self.assertTrue(ok)
        mock_get.assert_not_called()
        self.assertIn("All settings files valid", stdout.getvalue())

    def test_valid_settings_allows_description_field_via_lenient_mode(self):
        payload = {"hooks": {"command": "echo hi", "description": "custom note"}}
        self._write_settings(self.project_dir, json.dumps(payload))
        stdout = io.StringIO()
        with (
            mock.patch.object(Path, "home", return_value=self.home_dir),
            mock.patch.object(
                self.mod.requests,
                "get",
                side_effect=lambda *a, **kw: _make_response(json.loads(json.dumps(SAMPLE_SCHEMA))),
            ) as mock_get,
            contextlib.redirect_stdout(stdout),
        ):
            ok = self.mod.validate_settings()
        self.assertTrue(ok)
        mock_get.assert_called_once()
        self.assertIn("Valid (lenient mode", stdout.getvalue())

    def test_schema_validation_error_returns_false(self):
        self._write_settings(self.project_dir, json.dumps({"hooks": "not-an-object"}))
        stdout = io.StringIO()
        with (
            mock.patch.object(Path, "home", return_value=self.home_dir),
            mock.patch.object(
                self.mod.requests,
                "get",
                side_effect=lambda *a, **kw: _make_response(json.loads(json.dumps(SAMPLE_SCHEMA))),
            ),
            contextlib.redirect_stdout(stdout),
        ):
            ok = self.mod.validate_settings()
        self.assertFalse(ok)
        self.assertIn("Validation error", stdout.getvalue())
        self.assertIn("hooks", stdout.getvalue())

    def test_invalid_json_returns_false(self):
        self._write_settings(self.project_dir, "{invalid json")
        stdout = io.StringIO()
        with (
            mock.patch.object(Path, "home", return_value=self.home_dir),
            mock.patch.object(
                self.mod.requests,
                "get",
                side_effect=lambda *a, **kw: _make_response(json.loads(json.dumps(SAMPLE_SCHEMA))),
            ),
            contextlib.redirect_stdout(stdout),
        ):
            ok = self.mod.validate_settings()
        self.assertFalse(ok)
        self.assertIn("Invalid JSON", stdout.getvalue())

    def test_schema_fetch_exception_returns_false(self):
        self._write_settings(self.project_dir, json.dumps({"hooks": {}}))
        stdout = io.StringIO()
        with (
            mock.patch.object(Path, "home", return_value=self.home_dir),
            mock.patch.object(self.mod.requests, "get", side_effect=RuntimeError("offline")),
            contextlib.redirect_stdout(stdout),
        ):
            ok = self.mod.validate_settings()
        self.assertFalse(ok)
        self.assertIn("Error validating: offline", stdout.getvalue())

    def test_checks_both_home_and_project_settings_files(self):
        self._write_settings(self.home_dir, json.dumps({"hooks": {"command": "true"}}))
        self._write_settings(self.project_dir, json.dumps({"hooks": "wrong-type"}))
        stdout = io.StringIO()
        with (
            mock.patch.object(Path, "home", return_value=self.home_dir),
            mock.patch.object(
                self.mod.requests,
                "get",
                side_effect=lambda *a, **kw: _make_response(json.loads(json.dumps(SAMPLE_SCHEMA))),
            ) as mock_get,
            contextlib.redirect_stdout(stdout),
        ):
            ok = self.mod.validate_settings()
        self.assertFalse(ok)
        self.assertEqual(mock_get.call_count, 2)
        self.assertIn("Found 1 validation error(s)", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
