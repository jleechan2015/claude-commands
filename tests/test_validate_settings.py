"""Offline unit tests for .claude/hooks/validate_settings.py."""

import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HOOK_PATH = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "validate_settings.py"


class _FakeValidationError(Exception):
    def __init__(self, message="schema violation", path=()):
        super().__init__(message)
        self.message = message
        self.path = list(path)


def _load_module():
    """Load validate_settings.py offline with stubbed requests/jsonschema."""
    fake_requests = types.ModuleType("requests")
    fake_requests.get = mock.MagicMock()

    fake_jsonschema = types.ModuleType("jsonschema")
    fake_jsonschema.ValidationError = _FakeValidationError
    fake_jsonschema.validate = mock.MagicMock()

    spec = importlib.util.spec_from_file_location("validate_settings_under_test", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(
        sys.modules,
        {"requests": fake_requests, "jsonschema": fake_jsonschema},
    ):
        spec.loader.exec_module(module)
    return module


class TestRemoveAdditionalPropertiesFalse(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()

    def test_removes_top_level_additional_properties_false(self):
        schema = {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "string"}}}
        result = self.mod.remove_additional_properties_false(schema)
        self.assertNotIn("additionalProperties", result)
        self.assertEqual(result["properties"], {"a": {"type": "string"}})

    def test_removes_nested_additional_properties_in_dicts_and_lists(self):
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "hooks": {
                    "type": "object",
                    "additionalProperties": False,
                    "items": [
                        {"type": "object", "additionalProperties": False},
                        {"anyOf": [{"type": "object", "additionalProperties": False}]},
                    ],
                }
            },
            "allOf": [{"additionalProperties": False, "required": ["x"]}],
        }
        result = self.mod.remove_additional_properties_false(schema)
        self.assertNotIn("additionalProperties", result)
        hooks = result["properties"]["hooks"]
        self.assertNotIn("additionalProperties", hooks)
        self.assertNotIn("additionalProperties", hooks["items"][0])
        self.assertNotIn("additionalProperties", hooks["items"][1]["anyOf"][0])
        self.assertNotIn("additionalProperties", result["allOf"][0])

    def test_current_behavior_removes_any_additional_properties_value(self):
        schema = {
            "type": "object",
            "additionalProperties": True,
            "properties": {
                "meta": {"type": "object", "additionalProperties": {"type": "string"}},
            },
        }
        result = self.mod.remove_additional_properties_false(schema)
        self.assertNotIn("additionalProperties", result)
        self.assertNotIn("additionalProperties", result["properties"]["meta"])

    def test_primitives_and_empty_containers_returned_unchanged(self):
        for value in (None, True, False, 0, 42, "hello", [], {}):
            self.assertEqual(self.mod.remove_additional_properties_false(value), value)

    def test_mutates_in_place_and_returns_same_object(self):
        nested = {"type": "object", "additionalProperties": False}
        schema = {"properties": {"child": nested}}
        result = self.mod.remove_additional_properties_false(schema)
        self.assertIs(result, schema)
        self.assertNotIn("additionalProperties", nested)


class TestValidateSettings(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()

    def _run_in_temp_dirs(self, home_content=None, local_content=None):
        with tempfile.TemporaryDirectory() as home_dir, tempfile.TemporaryDirectory() as work_dir:
            home_path = Path(home_dir)
            work_path = Path(work_dir)
            if home_content is not None:
                p = home_path / ".claude" / "settings.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(home_content, encoding="utf-8")
            if local_content is not None:
                p = work_path / ".claude" / "settings.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(local_content, encoding="utf-8")

            import os

            stdout = io.StringIO()
            prev_cwd = os.getcwd()
            os.chdir(work_path)
            try:
                with (
                    mock.patch.object(Path, "home", return_value=home_path),
                    redirect_stdout(stdout),
                ):
                    ok = self.mod.validate_settings()
            finally:
                os.chdir(prev_cwd)
            return ok, stdout.getvalue()

    def test_no_settings_files_returns_true_without_fetching_schema(self):
        ok, output = self._run_in_temp_dirs()
        self.assertTrue(ok)
        self.mod.requests.get.assert_not_called()
        self.assertIn("All settings files valid", output)

    def test_valid_local_settings_passes_lenient_schema_to_validate(self):
        raw_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {"hooks": {"type": "object", "additionalProperties": False}},
        }
        resp = mock.MagicMock()
        resp.json.return_value = raw_schema
        self.mod.requests.get.return_value = resp

        ok, output = self._run_in_temp_dirs(local_content=json.dumps({"hooks": {"description": "ok"}}))
        self.assertTrue(ok)
        self.mod.requests.get.assert_called_once_with(
            "https://json.schemastore.org/claude-code-settings.json",
            timeout=5,
        )
        self.mod.validate.assert_called_once()
        kwargs = self.mod.validate.call_args.kwargs
        self.assertEqual(kwargs["instance"], {"hooks": {"description": "ok"}})
        self.assertNotIn("additionalProperties", kwargs["schema"])
        self.assertNotIn("additionalProperties", kwargs["schema"]["properties"]["hooks"])
        self.assertIn("Valid", output)

    def test_validates_both_home_and_local_files(self):
        resp = mock.MagicMock()
        resp.json.return_value = {"type": "object"}
        self.mod.requests.get.return_value = resp

        ok, _ = self._run_in_temp_dirs(
            home_content=json.dumps({"env": "home"}),
            local_content=json.dumps({"env": "local"}),
        )
        self.assertTrue(ok)
        self.assertEqual(self.mod.validate.call_count, 2)

    def test_invalid_json_returns_false(self):
        resp = mock.MagicMock()
        resp.json.return_value = {"type": "object"}
        self.mod.requests.get.return_value = resp

        ok, output = self._run_in_temp_dirs(local_content="{not valid json")
        self.assertFalse(ok)
        self.assertIn("Invalid JSON", output)
        self.assertIn("Found 1 validation error(s)", output)

    def test_validation_error_returns_false_and_prints_path(self):
        resp = mock.MagicMock()
        resp.json.return_value = {"type": "object"}
        self.mod.requests.get.return_value = resp
        self.mod.validate.side_effect = _FakeValidationError("bad type", path=["hooks", 0, "cmd"])

        ok, output = self._run_in_temp_dirs(local_content=json.dumps({"hooks": [{"cmd": 123}]}))
        self.assertFalse(ok)
        self.assertIn("Validation error: bad type", output)
        self.assertIn("hooks -> 0 -> cmd", output)

    def test_network_error_returns_false(self):
        self.mod.requests.get.side_effect = RuntimeError("timeout")

        ok, output = self._run_in_temp_dirs(local_content=json.dumps({}))
        self.assertFalse(ok)
        self.assertIn("timeout", output)
        self.assertIn("Found 1 validation error(s)", output)

    def test_continues_after_first_file_fails(self):
        resp = mock.MagicMock()
        resp.json.return_value = {"type": "object"}
        self.mod.requests.get.return_value = resp

        ok, output = self._run_in_temp_dirs(
            home_content="{broken",
            local_content=json.dumps({"ok": True}),
        )
        self.assertFalse(ok)
        self.assertEqual(self.mod.validate.call_count, 1)
        self.assertIn("Found 1 validation error(s)", output)


if __name__ == "__main__":
    unittest.main()
