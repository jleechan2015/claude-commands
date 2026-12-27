#!/usr/bin/env python3
"""Offline stdlib unittest coverage for .claude/commands/export_config.py."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / ".claude" / "commands" / "export_config.py"


def _load_export_config():
    spec = importlib.util.spec_from_file_location("export_config", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestExportConfig(unittest.TestCase):
    def setUp(self):
        self.mod = _load_export_config()

    def test_exportable_and_excluded_are_disjoint(self):
        exportable = set(self.mod.EXPORTABLE_COMPONENTS)
        excluded = set(self.mod.EXCLUDED_COMPONENTS)
        self.assertEqual(exportable & excluded, set())

    def test_no_duplicate_entries(self):
        self.assertEqual(
            len(self.mod.EXPORTABLE_COMPONENTS),
            len(set(self.mod.EXPORTABLE_COMPONENTS)),
        )
        self.assertEqual(
            len(self.mod.EXCLUDED_COMPONENTS),
            len(set(self.mod.EXCLUDED_COMPONENTS)),
        )

    def test_descriptions_cover_exportable_components_exactly(self):
        self.assertEqual(
            set(self.mod.COMPONENT_DESCRIPTIONS.keys()),
            set(self.mod.EXPORTABLE_COMPONENTS),
        )
        for key, value in self.mod.COMPONENT_DESCRIPTIONS.items():
            self.assertIsInstance(value, str, msg=f"description for {key}")
            self.assertTrue(value.strip(), msg=f"empty description for {key}")

    def test_get_exportable_components_returns_copy(self):
        result = self.mod.get_exportable_components()
        self.assertEqual(result, self.mod.EXPORTABLE_COMPONENTS)
        self.assertIsNot(result, self.mod.EXPORTABLE_COMPONENTS)
        result.append("mutated")
        self.assertNotIn("mutated", self.mod.EXPORTABLE_COMPONENTS)

    def test_get_excluded_components_returns_copy(self):
        result = self.mod.get_excluded_components()
        self.assertEqual(result, self.mod.EXCLUDED_COMPONENTS)
        self.assertIsNot(result, self.mod.EXCLUDED_COMPONENTS)
        result.append("mutated")
        self.assertNotIn("mutated", self.mod.EXCLUDED_COMPONENTS)

    def test_get_component_description_known_and_unknown(self):
        for component, expected in self.mod.COMPONENT_DESCRIPTIONS.items():
            self.assertEqual(self.mod.get_component_description(component), expected)
        self.assertEqual(
            self.mod.get_component_description("nonexistent_component"),
            "No description available",
        )

    def test_get_all_descriptions_returns_copy(self):
        result = self.mod.get_all_descriptions()
        self.assertEqual(result, self.mod.COMPONENT_DESCRIPTIONS)
        self.assertIsNot(result, self.mod.COMPONENT_DESCRIPTIONS)
        result["mutated"] = "value"
        self.assertNotIn("mutated", self.mod.COMPONENT_DESCRIPTIONS)

    def test_cli_prints_valid_json_config(self):
        proc = subprocess.run(
            [sys.executable, str(MODULE_PATH)],
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(
            set(payload.keys()),
            {"exportable_components", "excluded_components", "component_descriptions"},
        )
        self.assertEqual(payload["exportable_components"], self.mod.EXPORTABLE_COMPONENTS)
        self.assertEqual(payload["excluded_components"], self.mod.EXCLUDED_COMPONENTS)
        self.assertEqual(
            payload["component_descriptions"],
            self.mod.COMPONENT_DESCRIPTIONS,
        )


if __name__ == "__main__":
    unittest.main()
