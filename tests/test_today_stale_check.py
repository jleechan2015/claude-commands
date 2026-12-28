"""Offline unit tests for hermes/skills/daily-task-prep/scripts/today-stale-check.py."""

import contextlib
import importlib.util
import io
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parent.parent
    / "hermes"
    / "skills"
    / "daily-task-prep"
    / "scripts"
    / "today-stale-check.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("today_stale_check", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tsc = _load_module()


class TestParseEventEnd(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 7, 7)

    def test_ascii_hyphen_separator(self):
        line = "- [ ] Standup — 2026-07-06 09:00-09:30 PDT"
        self.assertEqual(tsc.parse_event_end(line, self.today), date(2026, 7, 6))

    def test_en_dash_separator(self):
        line = "- [ ] Design review — 2026-07-05 14:00–15:00 PST"
        self.assertEqual(tsc.parse_event_end(line, self.today), date(2026, 7, 5))

    def test_timezone_lengths_two_to_four(self):
        for tz in ("PT", "UTC", "AKDT"):
            with self.subTest(tz=tz):
                line = f"- [ ] Call — 2026-07-07 10:00-11:00 {tz}"
                self.assertEqual(tsc.parse_event_end(line, self.today), date(2026, 7, 7))

    def test_timezone_five_letters_rejected(self):
        line = "- [ ] Call — 2026-07-06 10:00-11:00 ABCDE"
        self.assertIsNone(tsc.parse_event_end(line, self.today))

    def test_lowercase_timezone_rejected(self):
        line = "- [ ] Call — 2026-07-06 10:00-11:00 pdt"
        self.assertIsNone(tsc.parse_event_end(line, self.today))

    def test_missing_em_dash_returns_none(self):
        line = "- [ ] Call - 2026-07-06 10:00-11:00 PDT"
        self.assertIsNone(tsc.parse_event_end(line, self.today))

    def test_invalid_calendar_date_returns_none(self):
        for bad_date in ("2026-02-30", "2026-13-01", "2026-00-10"):
            with self.subTest(bad_date=bad_date):
                line = f"- [ ] Bad — {bad_date} 09:00-10:00 UTC"
                self.assertIsNone(tsc.parse_event_end(line, self.today))

    def test_leap_day_valid(self):
        line = "- [ ] Leap check — 2024-02-29 12:00-13:00 EST"
        self.assertEqual(tsc.parse_event_end(line, self.today), date(2024, 2, 29))

    def test_multiple_spaces_after_em_dash(self):
        line = "- [ ] Sync —   2026-07-01 08:00-08:30 CST."
        self.assertEqual(tsc.parse_event_end(line, self.today), date(2026, 7, 1))

    def test_plain_task_without_timestamp(self):
        self.assertIsNone(tsc.parse_event_end("- [ ] Write unit tests", self.today))


class TestCarryoverRegex(unittest.TestCase):
    def test_matches_case_insensitively(self):
        self.assertIsNotNone(tsc.CARRYOVER_RE.search("task (carryover from 2026-07-06)"))
        self.assertIsNotNone(tsc.CARRYOVER_RE.search("CARRYOVER   FROM 2026-01-01"))

    def test_requires_iso_date(self):
        self.assertIsNone(tsc.CARRYOVER_RE.search("carryover from yesterday"))


class TestMainCLI(unittest.TestCase):
    def _run_main(self, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch("sys.argv", ["today-stale-check.py", *argv]),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = tsc.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_missing_file_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist.md"
            code, out, err = self._run_main(["--path", str(missing), "--today", "2026-07-07"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("not found", err)

    def test_empty_file_returns_0_zero_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "current.md"
            p.write_text("", encoding="utf-8")
            code, out, err = self._run_main(["--path", str(p), "--today", "2026-07-07"])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertIn("=== today-stale-check — today=2026-07-07 ===", out)
        self.assertIn("stale (remove): 0", out)
        self.assertIn("kept: 0", out)

    def test_classifies_stale_kept_carryover_and_sections(self):
        content = "\n".join(
            [
                "## Backlog",
                "- [ ] Old backlog item — 2026-06-01 09:00-10:00 PDT",
                "## Today",
                "Plain note line without checkbox — 2026-06-01 09:00-10:00 PDT",
                "- [ ] Past meeting — 2026-07-06 09:00-10:00 PDT",
                "  - [x] Indented past — 2026-07-05 11:00–12:00 PST",
                "- [ ] Same day — 2026-07-07 08:00-09:00 PDT",
                "- [ ] Future — 2026-07-08 10:00-11:00 UTC",
                "- [ ] Carryover from 2026-07-01 — 2026-07-01 09:00-10:00 PDT",
                "- [ ] No timestamp task",
                "- [ ] Invalid date — 2026-02-30 09:00-10:00 PDT",
                "## Tomorrow",
                "- [ ] Outside today — 2026-07-01 09:00-10:00 PDT",
                "## Today",
                "- [ ] Resumed past — 2026-07-04 15:00-16:00 EST",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "current.md"
            p.write_text(content, encoding="utf-8")
            code, out, err = self._run_main(["--path", str(p), "--today", "2026-07-07"])

        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertIn("stale (remove): 3", out)
        self.assertIn("kept: 5", out)
        self.assertIn("  - - [ ] Past meeting — 2026-07-06 09:00-10:00 PDT", out)
        self.assertIn("  - - [x] Indented past — 2026-07-05 11:00–12:00 PST", out)
        self.assertIn("  - - [ ] Resumed past — 2026-07-04 15:00-16:00 EST", out)
        self.assertIn("  + - [ ] Same day — 2026-07-07 08:00-09:00 PDT", out)
        self.assertIn("  + - [ ] Future — 2026-07-08 10:00-11:00 UTC", out)
        self.assertIn("  + - [ ] Carryover from 2026-07-01 — 2026-07-01 09:00-10:00 PDT", out)
        self.assertIn("  + - [ ] No timestamp task", out)
        self.assertIn("  + - [ ] Invalid date — 2026-02-30 09:00-10:00 PDT", out)
        self.assertNotIn("Old backlog item", out)
        self.assertNotIn("Outside today", out)
        self.assertNotIn("Plain note line", out)

    def test_defaults_to_date_today_when_omitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "current.md"
            p.write_text("## Today\n- [ ] Task\n", encoding="utf-8")
            with mock.patch.object(tsc, "date") as mock_date:
                mock_date.today.return_value = date(2026, 12, 28)
                mock_date.fromisoformat.side_effect = date.fromisoformat
                code, out, _ = self._run_main(["--path", str(p)])
        self.assertEqual(code, 0)
        self.assertIn("today=2026-12-28", out)


if __name__ == "__main__":
    unittest.main()
