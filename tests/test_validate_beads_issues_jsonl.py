#!/usr/bin/env python3
"""Offline unit tests for beads-issue-tracking validate_beads_issues_jsonl.py."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = (
    REPO_ROOT
    / ".claude"
    / "skills"
    / "beads-issue-tracking"
    / "scripts"
    / "validate_beads_issues_jsonl.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "validate_beads_issues_jsonl", SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MOD = _load_module()


class TestValidateBeadsIssuesJsonl(unittest.TestCase):
    def _write_jsonl(self, tmpdir: str, lines: list[str], name: str = "issues.jsonl") -> Path:
        path = Path(tmpdir) / name
        content = "\n".join(lines) + ("\n" if lines else "")
        path.write_text(content, encoding="utf-8")
        return path

    def test_valid_single_and_multiple_records_preserve_order(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            rows = [
                {"id": "bd-2", "title": "Second", "priority": 2},
                {"id": "bd-1", "title": "First — café", "labels": ["ops"]},
            ]
            path = self._write_jsonl(tmpdir, [json.dumps(r, ensure_ascii=False) for r in rows])
            before = path.read_bytes()

            result = MOD.records(path)

            self.assertEqual(result, rows)
            self.assertEqual(path.read_bytes(), before)

    def test_records_accepts_str_path(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_jsonl(tmpdir, [json.dumps({"id": "bd-10"})])
            self.assertEqual(MOD.records(str(path)), [{"id": "bd-10"}])

    def test_empty_file_raises_value_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_jsonl(tmpdir, [])
            with self.assertRaisesRegex(ValueError, "empty export"):
                MOD.records(path)

    def test_invalid_json_reports_line_number(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_jsonl(tmpdir, ['{"id": "bd-1"}', "{bad json"])
            with self.assertRaisesRegex(ValueError, "line 2: invalid JSON"):
                MOD.records(path)

    def test_blank_line_raises_invalid_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_jsonl(tmpdir, ['{"id": "bd-1"}', "   "])
            with self.assertRaisesRegex(ValueError, "line 2: invalid JSON"):
                MOD.records(path)

    def test_non_dict_json_values_rejected(self):
        cases = ['["bd-1"]', '"bd-1"', "123", "true", "null"]
        for payload in cases:
            with self.subTest(payload=payload):
                with tempfile.TemporaryDirectory() as tmpdir:
                    path = self._write_jsonl(tmpdir, [payload])
                    with self.assertRaisesRegex(ValueError, "line 1: invalid or duplicate ID"):
                        MOD.records(path)

    def test_missing_or_invalid_id_values_rejected(self):
        cases = [
            {},
            {"id": None},
            {"id": 42},
            {"id": ["bd-1"]},
            {"id": ""},
            {"id": "   \t  "},
        ]
        for row in cases:
            with self.subTest(row=row):
                with tempfile.TemporaryDirectory() as tmpdir:
                    path = self._write_jsonl(tmpdir, [json.dumps(row)])
                    with self.assertRaisesRegex(ValueError, "line 1: invalid or duplicate ID"):
                        MOD.records(path)

    def test_duplicate_id_reports_second_line(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_jsonl(
                tmpdir,
                [
                    json.dumps({"id": "bd-1"}),
                    json.dumps({"id": "bd-2"}),
                    json.dumps({"id": "bd-1"}),
                ],
            )
            with self.assertRaisesRegex(ValueError, "line 3: invalid or duplicate ID"):
                MOD.records(path)

    def test_cli_valid_file_exits_zero_silently(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_jsonl(
                tmpdir, [json.dumps({"id": "bd-1"}), json.dumps({"id": "bd-2"})]
            )
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "")
            self.assertEqual(proc.stderr, "")

    def test_cli_invalid_file_exits_one_with_message(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = self._write_jsonl(tmpdir, [json.dumps({"id": "bd-1"}), json.dumps({"id": "bd-1"})])
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("Beads export validation failed: line 2: invalid or duplicate ID", proc.stderr)

    def test_cli_missing_file_exits_one(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "does_not_exist.jsonl"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), str(missing)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("Beads export validation failed:", proc.stderr)


if __name__ == "__main__":
    unittest.main()
