"""Offline edge-case unit tests for scripts/report_skill_inventory_divergence.py."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import report_skill_inventory_divergence as mod


def _write(path: Path, content: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


class TestDigestAndPkgFiles(unittest.TestCase):
    def test_digest_matches_sha256_for_empty_and_binary_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            empty = _write(Path(td) / "empty.bin", b"")
            payload = b"\x00\xffhello\nworld"
            binary = _write(Path(td) / "data.bin", payload)

            self.assertEqual(mod.digest(empty), hashlib.sha256(b"").hexdigest())
            self.assertEqual(mod.digest(binary), hashlib.sha256(payload).hexdigest())

    def test_pkg_files_missing_directory_returns_empty_set(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(mod._pkg_files(Path(td) / "does-not-exist"), set())

    def test_pkg_files_ignores_bytecode_and_ds_store_and_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "skill"
            _write(base / "SKILL.md", "# Skill\n")
            _write(base / "scripts" / "run.py", "print(1)\n")
            _write(base / "__pycache__" / "run.cpython-312.pyc", b"\x00")
            _write(base / "scripts" / "stale.pyc", b"\x01")
            _write(base / "scripts" / "old.pyo", b"\x02")
            _write(base / ".DS_Store", b"\x03")
            (base / "empty_subdir").mkdir(parents=True)

            self.assertEqual(
                mod._pkg_files(base),
                {"SKILL.md", "scripts/run.py"},
            )


class TestReport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.manifest = self.root / "portable" / "manifest.json"
        self.ledger = self.root / "docs" / "superpowers" / "skill-inventory-dispositions.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _patch_paths(self):
        return mock.patch.multiple(
            mod,
            ROOT=self.root,
            MANIFEST=self.manifest,
            LEDGER=self.ledger,
        )

    def test_report_returns_no_portable_manifest_when_missing(self) -> None:
        with self._patch_paths():
            self.assertEqual(mod.report(), {"status": "no-portable-manifest"})

    def test_report_classifies_missing_identical_and_divergent_sorted(self) -> None:
        _write(
            self.manifest,
            json.dumps({"skills": ["zeta-missing", "beta-diff", "alpha-same", "gamma-extra", "delta-removed"]}),
        )

        # alpha-same: identical package contents plus differing ignored cache files
        _write(self.root / "portable" / "skills" / "alpha-same" / "SKILL.md", "same")
        _write(self.root / ".claude" / "skills" / "alpha-same" / "SKILL.md", "same")
        _write(self.root / "portable" / "skills" / "alpha-same" / ".DS_Store", "portable-ds")
        _write(self.root / ".claude" / "skills" / "alpha-same" / "__pycache__" / "x.pyc", b"123")

        # beta-diff: modified file content
        _write(self.root / "portable" / "skills" / "beta-diff" / "SKILL.md", "v1")
        _write(self.root / ".claude" / "skills" / "beta-diff" / "SKILL.md", "v2")

        # gamma-extra: extra file present only in .claude/skills
        _write(self.root / "portable" / "skills" / "gamma-extra" / "SKILL.md", "same")
        _write(self.root / ".claude" / "skills" / "gamma-extra" / "SKILL.md", "same")
        _write(self.root / ".claude" / "skills" / "gamma-extra" / "extra.txt", "only-claude")

        # delta-removed: file present only in portable/skills
        _write(self.root / "portable" / "skills" / "delta-removed" / "SKILL.md", "same")
        _write(self.root / "portable" / "skills" / "delta-removed" / "helper.py", "only-portable")
        _write(self.root / ".claude" / "skills" / "delta-removed" / "SKILL.md", "same")

        # zeta-missing: absent in .claude/skills
        _write(self.root / "portable" / "skills" / "zeta-missing" / "SKILL.md", "only-portable")

        with self._patch_paths():
            r = mod.report()

        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["portable_skills"], 5)
        self.assertEqual(r["missing_in_claude_skills"], ["zeta-missing"])
        self.assertEqual(r["identical_bodies"], ["alpha-same"])
        self.assertEqual(r["differing_bodies"], ["beta-diff", "delta-removed", "gamma-extra"])

        self.assertEqual(r["per_skill"]["alpha-same"]["changed_files"], [])
        self.assertEqual(r["per_skill"]["beta-diff"]["changed_files"], ["SKILL.md"])
        self.assertEqual(r["per_skill"]["gamma-extra"]["changed_files"], ["extra.txt"])
        self.assertEqual(r["per_skill"]["delta-removed"]["changed_files"], ["helper.py"])
        self.assertEqual(
            r["per_skill"]["zeta-missing"],
            {"portable_files": ["SKILL.md"], "claude_files": []},
        )


class TestWriteLedgerAndMain(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.manifest = self.root / "portable" / "manifest.json"
        self.ledger = self.root / "docs" / "superpowers" / "skill-inventory-dispositions.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _patch_paths(self):
        return mock.patch.multiple(
            mod,
            ROOT=self.root,
            MANIFEST=self.manifest,
            LEDGER=self.ledger,
        )

    def _seed_sample_skills(self) -> None:
        _write(self.manifest, json.dumps({"skills": ["s-only", "s-same", "s-diff"]}))
        _write(self.root / "portable" / "skills" / "s-only" / "SKILL.md", "only")
        _write(self.root / "portable" / "skills" / "s-same" / "SKILL.md", "same")
        _write(self.root / ".claude" / "skills" / "s-same" / "SKILL.md", "same")
        _write(self.root / "portable" / "skills" / "s-diff" / "SKILL.md", "old")
        _write(self.root / ".claude" / "skills" / "s-diff" / "SKILL.md", "new")

    def test_write_ledger_creates_dirs_and_preserves_existing_resolutions(self) -> None:
        self._seed_sample_skills()
        _write(
            self.ledger,
            json.dumps(
                {
                    "entries": [
                        {
                            "name": "s-diff",
                            "disposition": "keep-claude",
                            "reason": "verified canonical",
                            "resolved": True,
                        },
                        {
                            "name": "stale-removed",
                            "disposition": "drop",
                            "reason": "no longer in manifest",
                            "resolved": True,
                        },
                    ]
                }
            ),
        )

        with self._patch_paths():
            r = mod.report()
            doc = mod.write_ledger(r)

        self.assertEqual(doc["format"], "jleechan-skill-dispositions-v1")
        self.assertEqual(doc["allowed_dispositions"], ["keep-claude", "keep-portable", "merge", "drop"])
        self.assertEqual([e["name"] for e in doc["entries"]], ["s-diff", "s-only", "s-same"])

        by_name = {e["name"]: e for e in doc["entries"]}
        self.assertEqual(by_name["s-diff"]["evidence"], {"status": "divergent", "changed_files": ["SKILL.md"]})
        self.assertEqual(by_name["s-diff"]["disposition"], "keep-claude")
        self.assertEqual(by_name["s-diff"]["reason"], "verified canonical")
        self.assertTrue(by_name["s-diff"]["resolved"])

        self.assertEqual(by_name["s-only"]["evidence"], {"status": "portable-only", "changed_files": []})
        self.assertIsNone(by_name["s-only"]["disposition"])
        self.assertFalse(by_name["s-only"]["resolved"])

        self.assertEqual(by_name["s-same"]["evidence"], {"status": "identical", "changed_files": []})
        self.assertFalse(by_name["s-same"]["resolved"])

        # Persisted file matches returned document and ends with a newline.
        raw = self.ledger.read_text(encoding="utf-8")
        self.assertTrue(raw.endswith("\n"))
        self.assertEqual(json.loads(raw), doc)

    def test_main_missing_manifest_text_json_and_write_ledger(self) -> None:
        with self._patch_paths():
            buf = io.StringIO()
            with mock.patch.object(sys, "argv", ["prog"]), redirect_stdout(buf):
                rc = mod.main()
            self.assertEqual(rc, 0)
            self.assertIn("no-portable-manifest", buf.getvalue())

            buf = io.StringIO()
            with mock.patch.object(sys, "argv", ["prog", "--json"]), redirect_stdout(buf):
                rc = mod.main()
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue()), {"status": "no-portable-manifest"})

            buf = io.StringIO()
            with mock.patch.object(sys, "argv", ["prog", "--write-ledger"]), redirect_stdout(buf):
                rc = mod.main()
            self.assertEqual(rc, 0)
            self.assertFalse(self.ledger.exists())
            self.assertIn("portable manifest absent", buf.getvalue())

    def test_main_text_json_and_write_ledger_with_manifest(self) -> None:
        self._seed_sample_skills()
        with self._patch_paths():
            buf = io.StringIO()
            with mock.patch.object(sys, "argv", ["prog"]), redirect_stdout(buf):
                rc = mod.main()
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("portable skills: 3", out)
            self.assertIn("MISSING from .claude/skills (1): ['s-only']", out)
            self.assertIn("IDENTICAL bodies            (1): ['s-same']", out)
            self.assertIn("DIFFERING packages          (1): ['s-diff']", out)

            buf = io.StringIO()
            with mock.patch.object(sys, "argv", ["prog", "--json"]), redirect_stdout(buf):
                rc = mod.main()
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["status"], "ok")
            self.assertEqual(parsed["portable_skills"], 3)

            buf = io.StringIO()
            with mock.patch.object(sys, "argv", ["prog", "--write-ledger"]), redirect_stdout(buf):
                rc = mod.main()
            self.assertEqual(rc, 0)
            self.assertTrue(self.ledger.exists())
            self.assertIn("(3 entries)", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
