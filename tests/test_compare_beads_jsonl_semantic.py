"""Offline stdlib unit tests for compare_beads_jsonl_semantic.py."""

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

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = (
    REPO_ROOT
    / ".claude"
    / "skills"
    / "beads-issue-tracking"
    / "scripts"
    / "compare_beads_jsonl_semantic.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "compare_beads_jsonl_semantic", MODULE_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {MODULE_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cmp_mod = _load_module()


class TestLoadRecords(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _write(self, name: str, content: str) -> Path:
        path = self.tmp / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_valid_records_and_skips_blank_lines(self) -> None:
        path = self._write(
            "valid.jsonl",
            '\n  \n{"id": "b-1", "title": "First"}\n\t\n{"id":"b-2","title":"Second"}\n',
        )
        records, dupes = cmp_mod.load_records(path)
        self.assertEqual(dupes, [])
        self.assertEqual(
            records,
            {
                "b-1": {"id": "b-1", "title": "First"},
                "b-2": {"id": "b-2", "title": "Second"},
            },
        )

    def test_empty_file_returns_empty_tuple(self) -> None:
        path = self._write("empty.jsonl", "")
        self.assertEqual(cmp_mod.load_records(path), ({}, []))

    def test_invalid_json_exits_with_error_message(self) -> None:
        path = self._write("bad.jsonl", '{"id": "b-1"}\n{not-json}\n')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                cmp_mod.load_records(path)
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("::error title=beads drift check::", buf.getvalue())
        self.assertIn(":2: invalid JSON", buf.getvalue())

    def test_missing_or_invalid_id_exits_1(self) -> None:
        bad_lines = [
            ("missing_id", '{"title": "No id"}'),
            ("empty_id", '{"id": ""}'),
            ("whitespace_id", '{"id": "   "}'),
            ("int_id", '{"id": 42}'),
            ("none_id", '{"id": null}'),
            ("list_id", '{"id": ["b-1"]}'),
        ]
        for label, line in bad_lines:
            with self.subTest(case=label):
                path = self._write(f"{label}.jsonl", line + "\n")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    with self.assertRaises(SystemExit) as ctx:
                        cmp_mod.load_records(path)
                self.assertEqual(ctx.exception.code, 1)
                self.assertIn("missing or invalid string id", buf.getvalue())

    def test_tracks_duplicate_ids_and_keeps_latest_record(self) -> None:
        path = self._write(
            "dupes.jsonl",
            "\n".join(
                [
                    json.dumps({"id": "b-1", "title": "v1"}),
                    json.dumps({"id": "b-2", "title": "other"}),
                    json.dumps({"id": "b-1", "title": "v2"}),
                    json.dumps({"id": "b-1", "title": "v3"}),
                ]
            )
            + "\n",
        )
        records, dupes = cmp_mod.load_records(path)
        self.assertEqual(dupes, ["b-1", "b-1"])
        self.assertEqual(records["b-1"]["title"], "v3")
        self.assertEqual(records["b-2"]["title"], "other")


class TestMainComparison(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _write_jsonl(self, name: str, records: list[dict], **dump_kwargs) -> Path:
        path = self.tmp / name
        lines = [json.dumps(r, **dump_kwargs) for r in records]
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return path

    def _run_main(self, tracked: Path, canonical: Path) -> tuple[int, str]:
        buf = io.StringIO()
        argv = [
            "compare_beads_jsonl_semantic.py",
            "--tracked",
            str(tracked),
            "--canonical",
            str(canonical),
        ]
        with mock.patch.object(sys, "argv", argv):
            with contextlib.redirect_stdout(buf):
                rc = cmp_mod.main()
        return rc, buf.getvalue()

    def test_identical_records_different_formatting_and_key_order(self) -> None:
        tracked = self._write_jsonl(
            "tracked.jsonl",
            [{"b": 2, "a": 1, "id": "x-1"}],
            separators=(",", ":"),
        )
        canonical = self._write_jsonl(
            "canonical.jsonl",
            [{"id": "x-1", "a": 1, "b": 2}],
            separators=(", ", ": "),
            sort_keys=True,
        )
        rc, out = self._run_main(tracked, canonical)
        self.assertEqual(rc, 0)
        self.assertIn("OK: 1 beads", out)

    def test_empty_files_pass(self) -> None:
        tracked = self._write_jsonl("tracked.jsonl", [])
        canonical = self._write_jsonl("canonical.jsonl", [])
        rc, out = self._run_main(tracked, canonical)
        self.assertEqual(rc, 0)
        self.assertIn("OK: 0 beads", out)

    def test_normalizes_iso_utc_timestamps_nested_and_in_lists(self) -> None:
        tracked = self._write_jsonl(
            "tracked.jsonl",
            [
                {
                    "id": "b-1",
                    "created_at": "2026-12-27T20:00:00Z",
                    "meta": {"updated_at": "2026-12-27T21:30:00Z"},
                    "events": ["2026-12-27T22:00:00Z"],
                }
            ],
        )
        canonical = self._write_jsonl(
            "canonical.jsonl",
            [
                {
                    "id": "b-1",
                    "created_at": "2026-12-27T20:00:00+00:00",
                    "meta": {"updated_at": "2026-12-27T21:30:00+00:00"},
                    "events": ["2026-12-27T22:00:00+00:00"],
                }
            ],
        )
        rc, out = self._run_main(tracked, canonical)
        self.assertEqual(rc, 0, out)

    def test_does_not_normalize_non_timestamp_trailing_z(self) -> None:
        tracked = self._write_jsonl("tracked.jsonl", [{"id": "b-1", "code": "ABZ"}])
        canonical = self._write_jsonl(
            "canonical.jsonl", [{"id": "b-1", "code": "AB+00:00"}]
        )
        rc, out = self._run_main(tracked, canonical)
        self.assertEqual(rc, 1)
        self.assertIn("1 id(s) have content that differs", out)
        self.assertIn("b-1", out)

    def test_normalizes_closed_and_done_status_recursively(self) -> None:
        tracked = self._write_jsonl(
            "tracked.jsonl",
            [
                {
                    "id": "b-1",
                    "status": "closed",
                    "nested": {"state": "closed"},
                    "history": ["open", "closed"],
                }
            ],
        )
        canonical = self._write_jsonl(
            "canonical.jsonl",
            [
                {
                    "id": "b-1",
                    "status": "done",
                    "nested": {"state": "done"},
                    "history": ["open", "done"],
                }
            ],
        )
        rc, out = self._run_main(tracked, canonical)
        self.assertEqual(rc, 0, out)

    def test_strips_db_internal_fields_before_comparing(self) -> None:
        tracked = self._write_jsonl("tracked.jsonl", [{"id": "b-1", "title": "Keep"}])
        canonical = self._write_jsonl(
            "canonical.jsonl",
            [
                {
                    "id": "b-1",
                    "title": "Keep",
                    "agent_context": "ctx",
                    "assignee": "alice",
                    "close_reason": "completed",
                    "closed_at": "2026-12-27T00:00:00Z",
                    "closed_by_session": "s1",
                    "compacted_at": "2026-12-27T00:00:00Z",
                    "compacted_at_commit": "abc123",
                    "content_hash": "deadbeef",
                    "defer_until": "2026-12-28T00:00:00Z",
                    "delete_reason": "n/a",
                    "deleted_at": None,
                    "deleted_by": None,
                    "design": "spec",
                    "due_at": None,
                    "ephemeral": False,
                    "estimated_minutes": 30,
                    "is_template": False,
                    "original_type": "task",
                    "owner": "bob",
                    "pinned": True,
                    "sender": "ci",
                    "source_system": "br",
                }
            ],
        )
        rc, out = self._run_main(tracked, canonical)
        self.assertEqual(rc, 0, out)

    def test_reports_duplicate_ids_in_tracked_and_canonical(self) -> None:
        tracked = self._write_jsonl(
            "tracked.jsonl",
            [{"id": "t-dup"}, {"id": "t-dup"}, {"id": "shared"}],
        )
        canonical = self._write_jsonl(
            "canonical.jsonl",
            [{"id": "c-dup"}, {"id": "c-dup"}, {"id": "shared"}],
        )
        rc, out = self._run_main(tracked, canonical)
        self.assertEqual(rc, 1)
        self.assertIn("1 duplicate id(s) in tracked", out)
        self.assertIn("t-dup", out)
        self.assertIn("1 duplicate id(s) in canonical export", out)
        self.assertIn("c-dup", out)

    def test_reports_missing_ids_both_directions(self) -> None:
        tracked = self._write_jsonl("tracked.jsonl", [{"id": "only-tracked"}])
        canonical = self._write_jsonl("canonical.jsonl", [{"id": "only-canonical"}])
        rc, out = self._run_main(tracked, canonical)
        self.assertEqual(rc, 1)
        self.assertIn("1 id(s) in DB but missing from tracked file: only-canonical", out)
        self.assertIn("1 id(s) in tracked file but missing from DB: only-tracked", out)

    def test_reports_content_diffs_capped_at_ten_ids(self) -> None:
        tracked_rows = [{"id": f"b-{i:02d}", "val": "old"} for i in range(12)]
        canonical_rows = [{"id": f"b-{i:02d}", "val": "new"} for i in range(12)]
        tracked = self._write_jsonl("tracked.jsonl", tracked_rows)
        canonical = self._write_jsonl("canonical.jsonl", canonical_rows)
        rc, out = self._run_main(tracked, canonical)
        self.assertEqual(rc, 1)
        self.assertIn("12 id(s) have content that differs", out)
        self.assertIn("b-09", out)
        self.assertNotIn("b-10", out)
        self.assertNotIn("b-11", out)

    def test_reports_combined_errors_in_single_run(self) -> None:
        tracked = self._write_jsonl(
            "tracked.jsonl",
            [
                {"id": "dup-1", "v": 1},
                {"id": "dup-1", "v": 1},
                {"id": "only-t"},
                {"id": "diff-1", "v": "a"},
            ],
        )
        canonical = self._write_jsonl(
            "canonical.jsonl",
            [
                {"id": "dup-1", "v": 1},
                {"id": "only-c"},
                {"id": "diff-1", "v": "b"},
            ],
        )
        rc, out = self._run_main(tracked, canonical)
        self.assertEqual(rc, 1)
        self.assertIn("::error title=Beads JSONL drift detected::", out)
        self.assertIn("1 duplicate id(s) in tracked", out)
        self.assertIn("1 id(s) in DB but missing from tracked file: only-c", out)
        self.assertIn("1 id(s) in tracked file but missing from DB: only-t", out)
        self.assertIn("1 id(s) have content that differs", out)
        self.assertIn("diff-1", out)


if __name__ == "__main__":
    unittest.main()
