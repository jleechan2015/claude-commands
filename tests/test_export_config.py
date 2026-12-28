"""Offline unit tests for .claude/commands/export_config.py."""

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

    def test_exportable_components_non_empty_unique_and_non_blank(self):
        items = self.mod.EXPORTABLE_COMPONENTS
        self.assertIsInstance(items, list)
        self.assertGreater(len(items), 0)
        self.assertEqual(len(items), len(set(items)))
        for item in items:
            self.assertIsInstance(item, str)
            self.assertEqual(item, item.strip())
            self.assertTrue(item)
        for required in ("commands", "hooks", "agents", "scripts", "skills", "settings.json", "workflows"):
            self.assertIn(required, items)

    def test_excluded_components_non_empty_unique_and_non_blank(self):
        items = self.mod.EXCLUDED_COMPONENTS
        self.assertIsInstance(items, list)
        self.assertGreater(len(items), 0)
        self.assertEqual(len(items), len(set(items)))
        for item in items:
            self.assertIsInstance(item, str)
            self.assertEqual(item, item.strip())
            self.assertTrue(item)

    def test_exportable_and_excluded_are_disjoint(self):
        overlap = set(self.mod.EXPORTABLE_COMPONENTS) & set(self.mod.EXCLUDED_COMPONENTS)
        self.assertEqual(overlap, set())

    def test_get_exportable_components_returns_defensive_copy(self):
        original = list(self.mod.EXPORTABLE_COMPONENTS)
        copy = self.mod.get_exportable_components()
        self.assertEqual(copy, original)
        self.assertIsNot(copy, self.mod.EXPORTABLE_COMPONENTS)
        copy.append("nonexistent_mutated_component")
        self.assertEqual(self.mod.EXPORTABLE_COMPONENTS, original)
        self.assertEqual(self.mod.get_exportable_components(), original)

    def test_get_excluded_components_returns_defensive_copy(self):
        original = list(self.mod.EXCLUDED_COMPONENTS)
        copy = self.mod.get_excluded_components()
        self.assertEqual(copy, original)
        self.assertIsNot(copy, self.mod.EXCLUDED_COMPONENTS)
        copy.clear()
        self.assertEqual(self.mod.EXCLUDED_COMPONENTS, original)
        self.assertEqual(self.mod.get_excluded_components(), original)

    def test_component_descriptions_cover_every_exportable_component(self):
        exportable = set(self.mod.EXPORTABLE_COMPONENTS)
        described = set(self.mod.COMPONENT_DESCRIPTIONS.keys())
        self.assertEqual(described, exportable)
        for name, desc in self.mod.COMPONENT_DESCRIPTIONS.items():
            self.assertIsInstance(name, str)
            self.assertIsInstance(desc, str)
            self.assertTrue(desc.strip(), f"Empty description for {name}")

    def test_component_descriptions_have_no_excluded_entries(self):
        overlap = set(self.mod.COMPONENT_DESCRIPTIONS.keys()) & set(self.mod.EXCLUDED_COMPONENTS)
        self.assertEqual(overlap, set())

    def test_get_component_description_known_components(self):
        for name in self.mod.EXPORTABLE_COMPONENTS:
            self.assertEqual(
                self.mod.get_component_description(name),
                self.mod.COMPONENT_DESCRIPTIONS[name],
            )

    def test_get_component_description_unknown_and_edge_inputs(self):
        fallback = "No description available"
        for probe in ("nonexistent", "", None, " commands ", "COMMANDS", "settings.toml"):
            self.assertEqual(self.mod.get_component_description(probe), fallback)

    def test_get_all_descriptions_returns_defensive_copy(self):
        original = dict(self.mod.COMPONENT_DESCRIPTIONS)
        copy = self.mod.get_all_descriptions()
        self.assertEqual(copy, original)
        self.assertIsNot(copy, self.mod.COMPONENT_DESCRIPTIONS)
        copy["injected"] = "should not persist"
        copy.pop("commands")
        self.assertEqual(self.mod.COMPONENT_DESCRIPTIONS, original)
        self.assertEqual(self.mod.get_all_descriptions(), original)

    def test_cli_entrypoint_outputs_valid_json_matching_constants(self):
        proc = subprocess.run(
            [sys.executable, str(MODULE_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        payload = json.loads(proc.stdout)
        self.assertEqual(
            set(payload.keys()),
            {"exportable_components", "excluded_components", "component_descriptions"},
        )
        self.assertEqual(payload["exportable_components"], self.mod.EXPORTABLE_COMPONENTS)
        self.assertEqual(payload["excluded_components"], self.mod.EXCLUDED_COMPONENTS)
        self.assertEqual(payload["component_descriptions"], self.mod.COMPONENT_DESCRIPTIONS)

    def test_cli_entrypoint_is_deterministic(self):
        first = subprocess.run(
            [sys.executable, str(MODULE_PATH)],
            capture_output=True,
            text=True,
            check=True,
        )
        second = subprocess.run(
            [sys.executable, str(MODULE_PATH)],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(first.stdout, second.stdout)


if __name__ == "__main__":
    unittest.main()
