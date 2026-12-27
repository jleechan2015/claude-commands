"""Offline edge-case unit tests for scripts/pr_nudger_intake.py."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pr_nudger_intake as intake_mod  # noqa: E402


def _memory_db(*, with_binding: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    if with_binding:
        conn.execute(
            "CREATE TABLE binding ("
            "cwd TEXT, repo TEXT, number INTEGER, branch TEXT, data TEXT, "
            "PRIMARY KEY (cwd, repo, number, branch))"
        )
    return conn


class TestIntakeNoneDb(unittest.TestCase):
    def test_none_db_methods_are_safe_noops(self):
        intake = intake_mod.Intake(None, Path(tempfile.gettempdir()), now=1000.0)
        key = ("org/repo", 42)
        intake.prepare([key])
        row = intake.row(key)
        self.assertEqual(row["attempts"], 0)
        self.assertEqual(row["next_due"], 0)
        self.assertIsNone(row["head"])
        intake.set(key, head="abc")
        self.assertFalse(intake.ci_observation(key, "abc", "reported_success"))
        self.assertIsNone(intake.begin(key, ("org/repo", 42, "org/repo", "feat", "abc"), {}))
        intake.rate_limit(1500.0)
        self.assertEqual(intake.budget_until(), 1500.0)
        self.assertEqual(intake.budget_until("search"), 0)


class TestPrepareMigrationAndErrors(unittest.TestCase):
    def test_migrates_legacy_target_table_adding_expired_and_closed_at(self):
        db = _memory_db()
        db.execute(
            "CREATE TABLE target ("
            "repo TEXT, number INTEGER, next_action TEXT, observed_status TEXT, "
            "reason TEXT, attempts INTEGER DEFAULT 0, next_due REAL DEFAULT 0, "
            "head TEXT, observed_at REAL, stage TEXT, remote_push_at REAL, "
            "bootstrap TEXT, owner_session TEXT, PRIMARY KEY (repo, number))"
        )
        intake = intake_mod.Intake(db, Path(tempfile.gettempdir()), now=100.0)
        intake.prepare([("org/repo", 1), ("org/repo", 1), ("org/repo", 2)])
        cols = {col[1] for col in db.execute("PRAGMA table_info(target)").fetchall()}
        self.assertIn("expired_at", cols)
        self.assertIn("closed_at", cols)
        count = db.execute("SELECT COUNT(*) FROM target").fetchone()[0]
        self.assertEqual(count, 2)

    def test_prepare_empty_keys_creates_tables_without_transaction_error(self):
        db = _memory_db()
        intake = intake_mod.Intake(db, Path(tempfile.gettempdir()), now=100.0)
        intake.prepare([])
        tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        self.assertTrue({"target", "target_ci", "github_budget"}.issubset(tables))


class TestObservationEdges(unittest.TestCase):
    def setUp(self):
        self.db = _memory_db()
        self.key = ("org/repo", 7)
        self.intake = intake_mod.Intake(self.db, Path(tempfile.gettempdir()), now=1000.0)
        self.intake.prepare([self.key])

    def test_observation_stage_transition_only_when_same_head(self):
        self.assertFalse(self.intake.observation(self.key, "sha1", "open", "review"))
        self.assertTrue(self.intake.observation(self.key, "sha1", "open", "merge"))
        self.assertFalse(self.intake.observation(self.key, "sha1", "open", "merge"))
        self.assertFalse(self.intake.observation(self.key, "sha1", "open", ""))
        self.assertFalse(self.intake.observation(self.key, "sha2", "open", "review"))

    def test_observation_resets_backoff_on_head_or_status_change(self):
        self.intake.observation(self.key, "sha1", "open", "review")
        self.intake.set(self.key, attempts=3, next_due=9999.0, remote_push_at=500.0)

        # Same head and status preserves retry state.
        self.intake.observation(self.key, "sha1", "open", "review")
        row = self.intake.row(self.key)
        self.assertEqual(row["attempts"], 3)
        self.assertEqual(row["next_due"], 9999.0)
        self.assertEqual(row["remote_push_at"], 500.0)

        # Changing status resets retry state.
        self.intake.observation(self.key, "sha1", "draft", "review")
        row = self.intake.row(self.key)
        self.assertEqual(row["attempts"], 0)
        self.assertEqual(row["next_due"], 0)
        self.assertIsNone(row["remote_push_at"])

    def test_ci_observation_only_flags_pending_or_failing_to_success_on_same_head(self):
        self.assertFalse(self.intake.ci_observation(self.key, "h1", "reported_success"))
        self.assertFalse(self.intake.ci_observation(self.key, "h1", "pending"))
        self.assertTrue(self.intake.ci_observation(self.key, "h1", "reported_success"))
        self.assertFalse(self.intake.ci_observation(self.key, "h1", "reported_success"))
        # Failing -> reported_success on the same head flags transition.
        self.assertFalse(self.intake.ci_observation(self.key, "h2", "failing"))
        self.assertTrue(self.intake.ci_observation(self.key, "h2", "reported_success"))
        # Different head after failing does not flag transition.
        self.assertFalse(self.intake.ci_observation(self.key, "h3", "failing"))
        self.assertFalse(self.intake.ci_observation(self.key, "h4", "reported_success"))


class TestScheduleAndTimestamps(unittest.TestCase):
    def setUp(self):
        self.db = _memory_db()
        self.key = ("org/repo", 9)
        self.intake = intake_mod.Intake(self.db, Path(tempfile.gettempdir()), now=1000.0)
        self.intake.prepare([self.key])

    def test_is_due_slack_boundary(self):
        self.assertTrue(self.intake.is_due({"next_due": 1000.0 + intake_mod.DUE_SLACK_SECONDS}))
        self.assertFalse(
            self.intake.is_due({"next_due": 1000.0 + intake_mod.DUE_SLACK_SECONDS + 0.1})
        )

    def test_backoff_ladder_caps_at_3600_and_honors_earliest(self):
        expected_delays = [600, 1200, 2400, 3600, 3600]
        for idx, delay in enumerate(expected_delays, start=1):
            self.intake.set(self.key, next_due=0)
            result = self.intake.schedule(self.key, "waiting", "refresh_pr")
            self.assertEqual(result["attempts"], idx)
            self.assertEqual(result["next_due"], 1000.0 + delay)

        self.intake.set(self.key, next_due=0)
        result = self.intake.schedule(self.key, "waiting", "refresh_pr", earliest=9000.0)
        self.assertEqual(result["next_due"], 9000.0)

    def test_progress_resets_attempts_and_due_to_earliest(self):
        self.intake.set(self.key, attempts=4, next_due=5000.0)
        res = self.intake.schedule(self.key, "nudged", "wait", progress=True, earliest=1234.0)
        self.assertEqual(res["attempts"], 0)
        self.assertEqual(res["next_due"], 1234.0)

    def test_slack_window_rate_limit_wait_does_not_increment_attempts(self):
        self.intake.set(self.key, attempts=2, next_due=1030.0)
        res = self.intake.schedule(self.key, "rate_limited", "refresh_pr", earliest=1050.0)
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(res["next_due"], 1050.0)

    def test_expired_and_closed_timestamp_transitions(self):
        self.intake.schedule(self.key, "expired", "stop")
        self.assertEqual(self.intake.row(self.key)["expired_at"], 1000.0)
        self.assertIsNone(self.intake.row(self.key)["closed_at"])

        # Subsequent expired preserves original expired_at.
        self.intake.now = 1200.0
        self.intake.schedule(self.key, "expired", "stop")
        self.assertEqual(self.intake.row(self.key)["expired_at"], 1000.0)

        # Transitioning to closed clears expired_at and sets closed_at.
        self.intake.schedule(self.key, "closed", "stop")
        row = self.intake.row(self.key)
        self.assertIsNone(row["expired_at"])
        self.assertEqual(row["closed_at"], 1200.0)

        # blocked_* preserves closed_at when observed_status is closed.
        self.intake.now = 1300.0
        self.intake.set(self.key, observed_status="closed")
        self.intake.schedule(self.key, "blocked_auth", "wait")
        self.assertEqual(self.intake.row(self.key)["closed_at"], 1200.0)

        # Normal reason clears both timestamps.
        self.intake.schedule(self.key, "waiting", "refresh_pr")
        row = self.intake.row(self.key)
        self.assertIsNone(row["expired_at"])
        self.assertIsNone(row["closed_at"])


class TestBudgetBootstrapAndBind(unittest.TestCase):
    def test_rate_limit_is_monotonic_per_bucket(self):
        db = _memory_db()
        intake = intake_mod.Intake(db, Path(tempfile.gettempdir()), now=100.0)
        intake.prepare([])
        intake.rate_limit(500.0, bucket="core")
        intake.rate_limit(300.0, bucket="core")
        intake.rate_limit(200.0, bucket="graphql")
        self.assertEqual(intake.budget_until("core"), 500.0)
        self.assertEqual(intake.budget_until("graphql"), 200.0)
        self.assertEqual(intake.budget_until("search"), 0)

    def test_begin_creates_jsonl_and_refuses_duplicate_bootstrap(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = _memory_db(with_binding=True)
            key = ("org/repo", 11)
            expected = ("org/repo", 11, "org/repo", "feat/x", "deadbeef")
            intake = intake_mod.Intake(db, Path(tmp), now=200.0)
            intake.prepare([key])

            events_path = intake.begin(key, expected, {"mode": "test"})
            self.assertIsNotNone(events_path)
            self.assertTrue(events_path.exists())
            self.assertEqual(events_path.parent, Path(tmp))
            self.assertEqual(intake.row(key)["next_action"], "reconcile_bootstrap")

            stored = json.loads(intake.row(key)["bootstrap"])
            self.assertEqual(stored["sha"], "deadbeef")
            self.assertEqual(stored["events_path"], str(events_path))

            # Second begin while bootstrap active returns None.
            self.assertIsNone(intake.begin(key, expected, {"mode": "test"}))

            owner = {"cwd": "/repo", "session": "sess-1"}
            intake.bind(key, expected, owner)
            row = intake.row(key)
            self.assertIsNone(row["bootstrap"])
            self.assertEqual(row["owner_session"], "sess-1")
            raw = db.execute("SELECT data FROM binding").fetchone()[0]
            binding = json.loads(raw)
            self.assertEqual(binding["binding_source"], "bootstrap")
            self.assertEqual(binding["head_repo"], "org/repo")


class TestLaunchCapacityEdges(unittest.TestCase):
    def test_linux_cpu_rejects_missing_aggregate_header(self):
        with patch.object(Path, "read_text", return_value="intr 0 0 0\n"):
            with self.assertRaises(ValueError):
                intake_mod._linux_cpu()

    def test_launch_capacity_darwin_thresholds_and_errors(self):
        ok_top = "CPU usage: 10.0% user, 5.0% sys, 85.0% idle\nCPU usage: 12.0% user, 3.0% sys, 85.0% idle\n"
        low_cpu_top = "CPU usage: 50.0% user, 40.0% sys, 10.0% idle\nCPU usage: 50.0% user, 46.0% sys, 4.0% idle\n"
        ok_vm = "Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free: 200000.\nPages inactive: 100000.\n"
        low_vm = "Mach Virtual Memory Statistics: (page size of 4096 bytes)\nPages free: 1000.\n"

        with patch("pr_nudger_intake.platform.system", return_value="Darwin"):
            with patch("pr_nudger_intake.subprocess.check_output", side_effect=[ok_top, ok_vm]):
                self.assertTrue(intake_mod.launch_capacity())
            with patch("pr_nudger_intake.subprocess.check_output", side_effect=[low_cpu_top]):
                self.assertFalse(intake_mod.launch_capacity())
            with patch("pr_nudger_intake.subprocess.check_output", side_effect=[ok_top, low_vm]):
                self.assertFalse(intake_mod.launch_capacity())
            with patch(
                "pr_nudger_intake.subprocess.check_output",
                side_effect=subprocess.SubprocessError("boom"),
            ):
                self.assertFalse(intake_mod.launch_capacity())

    def test_launch_capacity_unsupported_platform_returns_false(self):
        with patch("pr_nudger_intake.platform.system", return_value="Windows"):
            self.assertFalse(intake_mod.launch_capacity())


if __name__ == "__main__":
    unittest.main()
