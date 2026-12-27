"""Offline unit tests for hermes/skills/daily-task-prep/scripts/today-stale-check.py."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import date
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = (
    REPO_ROOT
    / "hermes"
    / "skills"
    / "daily-task-prep"
    / "scripts"
    / "today-stale-check.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("today_stale_check", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


mod = _load_module()


class TestParseEventEnd(unittest.TestCase):
    def test_em_dash_hyphen_range(self):
        line = "- [ ] Standup — 2026-07-06 09:00-09:30 PDT"
        self.assertEqual(mod.parse_event_end(line, date(2026, 7, 7)), date(2026, 7, 6))

    def test_em_dash_en_dash_range_and_tz_variants(self):
        line_pt = "- [ ] Review — 2026-07-08 14:00–15:00 PT"
        line_cest = "- [ ] Sync — 2026-07-09 18:00–19:00 CEST"
        self.assertEqual(mod.parse_event_end(line_pt, date(2026, 7, 7)), date(2026, 7, 8))
        self.assertEqual(
            mod.parse_event_end(line_cest, date(2026, 7, 7)), date(2026, 7, 9)
        )

    def test_returns_none_without_matching_timestamp(self):
        self.assertIsNone(mod.parse_event_end("- [ ] Write docs", date(2026, 7, 7)))
        self.assertIsNone(
            mod.parse_event_end(
                "- [ ] ASCII dash - 2026-07-06 09:00-10:00 PST", date(2026, 7, 7)
            )
        )

    def test_returns_none_for_invalid_calendar_date(self):
        line = "- [ ] Impossible — 2026-02-30 10:00-11:00 PST"
        self.assertIsNone(mod.parse_event_end(line, date(2026, 7, 7)))


class TestMainCLI(unittest.TestCase):
    def _run_main(self, argv):
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with patch.object(sys, "argv", ["today-stale-check.py", *argv]):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = mod.main()
        return rc, stdout_buf.getvalue(), stderr_buf.getvalue()

    def test_missing_file_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist.md"
            rc, out, err = self._run_main(["--today", "2026-07-07", "--path", str(missing)])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("not found", err)

    def test_classifies_stale_and_kept_bullets(self):
        content = "\n".join(
            [
                "# Tasks",
                "",
                "## Backlog",
                "- [ ] Old backlog item — 2026-07-01 09:00-10:00 PDT",
                "",
                "## Today",
                "- [ ] Yesterday call — 2026-07-06 09:00-09:30 PDT",
                "  - [x] Earlier indented block — 2026-07-05 11:00–12:00 PST",
                "- [ ] Follow up (Carryover from 2026-07-04) — 2026-07-04 13:00-14:00 PDT",
                "- [ ] Today meeting — 2026-07-07 10:00-11:00 PDT",
                "- [ ] Tomorrow meeting — 2026-07-08 10:00-11:00 PDT",
                "- [ ] Untimed task",
                "- Plain note without checkbox — 2026-07-01 08:00-09:00 PDT",
                "",
                "## Later",
                "- [ ] Past later item — 2026-07-02 09:00-10:00 PDT",
                "",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            tasks_md = Path(tmp) / "current.md"
            tasks_md.write_text(content, encoding="utf-8")
            rc, out, err = self._run_main(
                ["--today", "2026-07-07", "--path", str(tasks_md)]
            )

        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertIn("=== today-stale-check — today=2026-07-07 ===", out)
        self.assertIn("stale (remove): 2", out)
        self.assertIn("  - - [ ] Yesterday call — 2026-07-06 09:00-09:30 PDT", out)
        self.assertIn("  - - [x] Earlier indented block — 2026-07-05 11:00–12:00 PST", out)
        self.assertIn("kept: 4", out)
        self.assertIn("Carryover from 2026-07-04", out)
        self.assertIn("Today meeting", out)
        self.assertIn("Tomorrow meeting", out)
        self.assertIn("Untimed task", out)
        self.assertNotIn("Old backlog item", out)
        self.assertNotIn("Plain note without checkbox", out)
        self.assertNotIn("Past later item", out)

    def test_empty_or_no_today_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks_md = Path(tmp) / "current.md"
            tasks_md.write_text("## Inbox\n- [ ] Item — 2020-01-01 09:00-10:00 UTC\n", encoding="utf-8")
            rc, out, err = self._run_main(
                ["--today", "2026-07-07", "--path", str(tasks_md)]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertIn("stale (remove): 0", out)
        self.assertIn("kept: 0", out)

    def test_subprocess_cli_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks_md = Path(tmp) / "current.md"
            tasks_md.write_text(
                "## Today\n"
                "- [ ] Past — 2026-01-01 08:00-09:00 UTC\n"
                "- [ ] Current — 2026-01-02 08:00-09:00 UTC\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT_PATH),
                    "--today",
                    "2026-01-02",
                    "--path",
                    str(tasks_md),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stderr, "")
        self.assertIn("stale (remove): 1", proc.stdout)
        self.assertIn("kept: 1", proc.stdout)


if __name__ == "__main__":
    unittest.main()
