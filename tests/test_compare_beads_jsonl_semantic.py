"""Offline unit tests for .claude/skills/beads-issue-tracking/scripts/compare_beads_jsonl_semantic.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_PATH = (
    Path(__file__).resolve().parent.parent
    / ".claude"
    / "skills"
    / "beads-issue-tracking"
    / "scripts"
    / "compare_beads_jsonl_semantic.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("compare_beads_jsonl_semantic", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_jsonl(path: Path, lines: list[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class CompareBeadsJsonlSemanticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_module()

    def _run_main(self, tracked: Path, canonical: Path) -> tuple[int, str]:
        buf = io.StringIO()
        argv = [
            str(SCRIPT_PATH),
            "--tracked",
            str(tracked),
            "--canonical",
            str(canonical),
        ]
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(buf):
            rc = self.mod.main()
        return rc, buf.getvalue()

    def test_load_records_skips_blank_lines_and_tracks_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = _write_jsonl(
                Path(tmp) / "issues.jsonl",
                [
                    "",
                    "   ",
                    json.dumps({"id": "bd-1", "title": "first"}),
                    json.dumps({"id": "bd-2", "title": "second"}),
                    json.dumps({"id": "bd-1", "title": "duplicate"}),
                ],
            )
            records, dupes = self.mod.load_records(p)
            self.assertEqual(set(records.keys()), {"bd-1", "bd-2"})
            self.assertEqual(records["bd-1"]["title"], "duplicate")
            self.assertEqual(dupes, ["bd-1"])

    def test_load_records_exits_on_invalid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = _write_jsonl(Path(tmp) / "bad.jsonl", ["{not-json"])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as ctx:
                self.mod.load_records(p)
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("invalid JSON", buf.getvalue())

    def test_load_records_exits_on_missing_or_blank_id(self) -> None:
        for payload in ({"title": "no id"}, {"id": "   "}, {"id": 123}):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as tmp:
                p = _write_jsonl(Path(tmp) / "bad_id.jsonl", [json.dumps(payload)])
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as ctx:
                    self.mod.load_records(p)
                self.assertEqual(ctx.exception.code, 1)
                self.assertIn("missing or invalid string id", buf.getvalue())

    def test_main_passes_for_equivalent_formatting_and_key_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tracked = _write_jsonl(
                root / "tracked.jsonl",
                ['{"id":"bd-1","title":"Alpha","status":"open"}'],
            )
            canonical = _write_jsonl(
                root / "canonical.jsonl",
                ['{"status": "open", "title": "Alpha", "id": "bd-1"}'],
            )
            rc, out = self._run_main(tracked, canonical)
            self.assertEqual(rc, 0)
            self.assertIn("OK: 1 beads", out)

    def test_main_normalizes_utc_timestamps_and_terminal_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tracked = _write_jsonl(
                root / "tracked.jsonl",
                [
                    json.dumps(
                        {
                            "id": "bd-1",
                            "status": "closed",
                            "created_at": "2026-12-27T01:02:03Z",
                            "nested": [{"ts": "2026-12-27T04:05:06Z", "state": "closed"}],
                        }
                    )
                ],
            )
            canonical = _write_jsonl(
                root / "canonical.jsonl",
                [
                    json.dumps(
                        {
                            "id": "bd-1",
                            "status": "done",
                            "created_at": "2026-12-27T01:02:03+00:00",
                            "nested": [{"ts": "2026-12-27T04:05:06+00:00", "state": "done"}],
                        }
                    )
                ],
            )
            rc, out = self._run_main(tracked, canonical)
            self.assertEqual(rc, 0)
            self.assertIn("OK: 1 beads", out)

    def test_main_ignores_db_internal_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tracked = _write_jsonl(
                root / "tracked.jsonl",
                [json.dumps({"id": "bd-1", "title": "Keep me"})],
            )
            canonical = _write_jsonl(
                root / "canonical.jsonl",
                [
                    json.dumps(
                        {
                            "id": "bd-1",
                            "title": "Keep me",
                            "content_hash": "abc123",
                            "assignee": "bot",
                            "ephemeral": False,
                            "closed_by_session": "s-1",
                        }
                    )
                ],
            )
            rc, out = self._run_main(tracked, canonical)
            self.assertEqual(rc, 0)
            self.assertIn("OK: 1 beads", out)

    def test_main_fails_on_duplicate_ids_in_either_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tracked = _write_jsonl(
                root / "tracked.jsonl",
                [
                    json.dumps({"id": "bd-1", "title": "a"}),
                    json.dumps({"id": "bd-1", "title": "a"}),
                ],
            )
            canonical = _write_jsonl(
                root / "canonical.jsonl",
                [
                    json.dumps({"id": "bd-1", "title": "a"}),
                    json.dumps({"id": "bd-1", "title": "a"}),
                ],
            )
            rc, out = self._run_main(tracked, canonical)
            self.assertEqual(rc, 1)
            self.assertIn("1 duplicate id(s) in tracked", out)
            self.assertIn("1 duplicate id(s) in canonical export", out)

    def test_main_fails_on_missing_ids_both_directions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tracked = _write_jsonl(
                root / "tracked.jsonl",
                [json.dumps({"id": "bd-only-tracked", "title": "t"})],
            )
            canonical = _write_jsonl(
                root / "canonical.jsonl",
                [json.dumps({"id": "bd-only-db", "title": "c"})],
            )
            rc, out = self._run_main(tracked, canonical)
            self.assertEqual(rc, 1)
            self.assertIn("1 id(s) in DB but missing from tracked file: bd-only-db", out)
            self.assertIn("1 id(s) in tracked file but missing from DB: bd-only-tracked", out)

    def test_main_fails_on_content_diff_and_caps_sample_at_ten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tracked_lines = [json.dumps({"id": f"bd-{i:02d}", "title": "old"}) for i in range(12)]
            canonical_lines = [json.dumps({"id": f"bd-{i:02d}", "title": "new"}) for i in range(12)]
            rc, out = self._run_main(
                _write_jsonl(root / "tracked.jsonl", tracked_lines),
                _write_jsonl(root / "canonical.jsonl", canonical_lines),
            )
            self.assertEqual(rc, 1)
            self.assertIn("12 id(s) have content that differs", out)
            self.assertIn("bd-00", out)
            self.assertIn("bd-09", out)
            self.assertNotIn("bd-10", out)


if __name__ == "__main__":
    unittest.main()
