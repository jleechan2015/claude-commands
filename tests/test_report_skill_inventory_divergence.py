"""Offline stdlib unit tests for scripts/report_skill_inventory_divergence.py."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import report_skill_inventory_divergence as mod


def _write(path: Path, content: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


class ReportSkillInventoryDivergenceTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / "portable" / "manifest.json"
        self.ledger = self.root / "docs" / "superpowers" / "skill-inventory-dispositions.json"

    def _patch_paths(self):
        return patch.multiple(mod, ROOT=self.root, MANIFEST=self.manifest, LEDGER=self.ledger)

    def _build_fixture(self) -> None:
        skills = ["only-portable", "same-skill", "diff-content", "extra-in-claude", "extra-in-portable"]
        _write(self.manifest, json.dumps({"skills": skills}))

        # portable-only (no .claude/skills dir)
        _write(self.root / "portable" / "skills" / "only-portable" / "SKILL.md", "portable only\n")

        # identical (junk files ignored)
        _write(self.root / "portable" / "skills" / "same-skill" / "SKILL.md", "same\n")
        _write(self.root / "portable" / "skills" / "same-skill" / "sub" / "helper.py", "x = 1\n")
        _write(self.root / "portable" / "skills" / "same-skill" / "__pycache__" / "helper.cpython-312.pyc", b"\x00")
        _write(self.root / ".claude" / "skills" / "same-skill" / "SKILL.md", "same\n")
        _write(self.root / ".claude" / "skills" / "same-skill" / "sub" / "helper.py", "x = 1\n")
        _write(self.root / ".claude" / "skills" / "same-skill" / ".DS_Store", b"junk")

        # differing content
        _write(self.root / "portable" / "skills" / "diff-content" / "SKILL.md", "v1\n")
        _write(self.root / ".claude" / "skills" / "diff-content" / "SKILL.md", "v2\n")

        # extra file in .claude/skills
        _write(self.root / "portable" / "skills" / "extra-in-claude" / "SKILL.md", "base\n")
        _write(self.root / ".claude" / "skills" / "extra-in-claude" / "SKILL.md", "base\n")
        _write(self.root / ".claude" / "skills" / "extra-in-claude" / "notes.md", "extra\n")

        # extra file in portable/skills
        _write(self.root / "portable" / "skills" / "extra-in-portable" / "SKILL.md", "base\n")
        _write(self.root / "portable" / "skills" / "extra-in-portable" / "extra.py", "pass\n")
        _write(self.root / ".claude" / "skills" / "extra-in-portable" / "SKILL.md", "base\n")

    def test_digest_matches_sha256_hex(self) -> None:
        sample = self.root / "sample.bin"
        payload = b"inventory-divergence-check"
        _write(sample, payload)
        self.assertEqual(mod.digest(sample), hashlib.sha256(payload).hexdigest())

    def test_pkg_files_missing_dir_returns_empty_set(self) -> None:
        self.assertEqual(mod._pkg_files(self.root / "does-not-exist"), set())

    def test_pkg_files_ignores_cache_and_os_junk(self) -> None:
        base = self.root / "pkg"
        _write(base / "SKILL.md", "# skill\n")
        _write(base / "scripts" / "run.py", "pass\n")
        _write(base / "scripts" / "__pycache__" / "run.cpython-312.pyc", b"\x01")
        _write(base / "scripts" / "stale.pyc", b"\x02")
        _write(base / "scripts" / "old.pyo", b"\x03")
        _write(base / ".DS_Store", b"\x04")
        self.assertEqual(mod._pkg_files(base), {"SKILL.md", "scripts/run.py"})

    def test_report_when_manifest_absent(self) -> None:
        with self._patch_paths():
            self.assertEqual(mod.report(), {"status": "no-portable-manifest"})

    def test_report_classifies_and_sorts_skills(self) -> None:
        self._build_fixture()
        with self._patch_paths():
            result = mod.report()

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["portable_skills"], 5)
        self.assertEqual(result["missing_in_claude_skills"], ["only-portable"])
        self.assertEqual(result["identical_bodies"], ["same-skill"])
        self.assertEqual(
            result["differing_bodies"],
            ["diff-content", "extra-in-claude", "extra-in-portable"],
        )
        self.assertEqual(
            result["per_skill"]["only-portable"],
            {"portable_files": ["SKILL.md"], "claude_files": []},
        )
        self.assertEqual(result["per_skill"]["same-skill"]["changed_files"], [])
        self.assertEqual(result["per_skill"]["diff-content"]["changed_files"], ["SKILL.md"])
        self.assertEqual(result["per_skill"]["extra-in-claude"]["changed_files"], ["notes.md"])
        self.assertEqual(result["per_skill"]["extra-in-portable"]["changed_files"], ["extra.py"])

    def test_write_ledger_creates_schema_and_preserves_existing_decisions(self) -> None:
        self._build_fixture()
        existing = {
            "entries": [
                {
                    "name": "diff-content",
                    "disposition": "keep-claude",
                    "reason": "newer rules",
                    "resolved": True,
                },
                {
                    "name": "only-portable",
                    "disposition": "keep-portable",
                    "reason": None,
                    "resolved": False,
                },
            ]
        }
        _write(self.ledger, json.dumps(existing))

        with self._patch_paths():
            r = mod.report()
            doc = mod.write_ledger(r)

        self.assertEqual(doc["format"], "jleechan-skill-dispositions-v1")
        self.assertEqual(doc["allowed_dispositions"], ["keep-claude", "keep-portable", "merge", "drop"])
        raw = self.ledger.read_text(encoding="utf-8")
        self.assertTrue(raw.endswith("\n"))
        loaded = json.loads(raw)
        self.assertEqual(loaded, doc)

        by_name = {e["name"]: e for e in doc["entries"]}
        self.assertEqual(by_name["diff-content"]["evidence"], {"status": "divergent", "changed_files": ["SKILL.md"]})
        self.assertEqual(by_name["diff-content"]["disposition"], "keep-claude")
        self.assertEqual(by_name["diff-content"]["reason"], "newer rules")
        self.assertTrue(by_name["diff-content"]["resolved"])

        self.assertEqual(by_name["only-portable"]["evidence"], {"status": "portable-only", "changed_files": []})
        self.assertEqual(by_name["only-portable"]["disposition"], "keep-portable")
        self.assertFalse(by_name["only-portable"]["resolved"])

        self.assertEqual(by_name["same-skill"]["evidence"], {"status": "identical", "changed_files": []})
        self.assertIsNone(by_name["same-skill"]["disposition"])
        self.assertIsNone(by_name["same-skill"]["reason"])
        self.assertFalse(by_name["same-skill"]["resolved"])

    def test_main_human_output(self) -> None:
        self._build_fixture()
        buf = io.StringIO()
        with self._patch_paths(), patch.object(sys, "argv", ["prog"]), redirect_stdout(buf):
            rc = mod.main()
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("portable skills: 5", out)
        self.assertIn("MISSING from .claude/skills (1): ['only-portable']", out)
        self.assertIn("IDENTICAL bodies            (1): ['same-skill']", out)
        self.assertIn("DIFFERING packages          (3):", out)

    def test_main_json_output(self) -> None:
        self._build_fixture()
        buf = io.StringIO()
        with self._patch_paths(), patch.object(sys, "argv", ["prog", "--json"]), redirect_stdout(buf):
            rc = mod.main()
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["status"], "ok")
        self.assertEqual(parsed["portable_skills"], 5)

    def test_main_write_ledger(self) -> None:
        self._build_fixture()
        buf = io.StringIO()
        with self._patch_paths(), patch.object(sys, "argv", ["prog", "--write-ledger"]), redirect_stdout(buf):
            rc = mod.main()
        self.assertEqual(rc, 0)
        self.assertTrue(self.ledger.exists())
        self.assertIn("ledger written:", buf.getvalue())
        self.assertIn("(5 entries)", buf.getvalue())

    def test_main_absent_manifest(self) -> None:
        buf = io.StringIO()
        with self._patch_paths(), patch.object(sys, "argv", ["prog", "--write-ledger"]), redirect_stdout(buf):
            rc = mod.main()
        self.assertEqual(rc, 0)
        self.assertFalse(self.ledger.exists())
        self.assertIn("no-portable-manifest", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
