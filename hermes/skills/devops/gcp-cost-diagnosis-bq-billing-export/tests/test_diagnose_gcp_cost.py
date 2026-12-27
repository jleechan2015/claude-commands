"""Offline stdlib unit tests for diagnose_gcp_cost.py."""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import diagnose_gcp_cost  # noqa: E402


class TestIsFloor(unittest.TestCase):
    def test_matches_all_floor_patterns_case_insensitive(self):
        for pattern in diagnose_gcp_cost.FLOOR_SKU_PATTERNS:
            with self.subTest(pattern=pattern):
                self.assertTrue(diagnose_gcp_cost.is_floor(f"Cloud Run {pattern.lower()} (us-central1)"))
                self.assertTrue(diagnose_gcp_cost.is_floor(pattern.upper()))

    def test_variable_skus_return_false(self):
        self.assertFalse(diagnose_gcp_cost.is_floor("Cloud Run Request-based CPU"))
        self.assertFalse(diagnose_gcp_cost.is_floor("Network Internet Egress"))
        self.assertFalse(diagnose_gcp_cost.is_floor(""))


class TestAggregate(unittest.TestCase):
    def test_empty_rows_returns_empty_mapping(self):
        self.assertEqual(dict(diagnose_gcp_cost.aggregate([])), {})

    def test_merges_duplicate_skus_and_coerces_numbers(self):
        rows = [
            {"sku": "Requests", "cost": "1.25", "usage_qty": "10", "unit": "count"},
            {"sku": "Requests", "cost": 2.75, "usage_qty": 15, "unit": "count"},
            {"sku": "Idle VM Core", "cost": 5, "usage_qty": 24, "pricing_unit": "hour"},
            {"sku": "Misc Fee", "cost": 0.5, "usage_qty": 1},
        ]
        agg = diagnose_gcp_cost.aggregate(rows)
        self.assertEqual(len(agg), 3)
        self.assertAlmostEqual(agg["Requests"]["cost"], 4.0)
        self.assertAlmostEqual(agg["Requests"]["usage"], 25.0)
        self.assertEqual(agg["Requests"]["unit"], "count")
        self.assertEqual(agg["Requests"]["lines"], 2)
        self.assertEqual(agg["Idle VM Core"]["unit"], "hour")
        self.assertEqual(agg["Idle VM Core"]["lines"], 1)
        self.assertEqual(agg["Misc Fee"]["unit"], "")


class TestRender(unittest.TestCase):
    def _capture_render(self, skus: dict) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            diagnose_gcp_cost.render(skus)
        return buf.getvalue()

    def test_floor_dominates_above_70_percent(self):
        skus = {
            "Min Instance Memory (us-central1)": {"cost": 80.0, "usage": 100.0, "unit": "GiB-s", "lines": 4},
            "Requests": {"cost": 20.0, "usage": 500.0, "unit": "count", "lines": 2},
        }
        out = self._capture_render(skus)
        self.assertIn("Floor:  $80.00 (80%)", out)
        self.assertIn("Variable: $20.00 (20%)", out)
        self.assertIn("TOTAL", out)
        self.assertIn("$  100.00", out)
        self.assertIn("Floor dominates", out)
        # Highest-cost SKU should appear first
        self.assertLess(out.index("Min Instance Memory"), out.index("Requests"))

    def test_variable_dominates_at_or_below_70_percent(self):
        skus = {
            "Idle VM": {"cost": 70.0, "usage": 10.0, "unit": "hour", "lines": 1},
            "Egress": {"cost": 30.0, "usage": 50.0, "unit": "GiB", "lines": 3},
        }
        out = self._capture_render(skus)
        self.assertIn("Floor:  $70.00 (70%)", out)
        self.assertIn("Variable: $30.00 (30%)", out)
        self.assertIn("Variable dominates", out)

    def test_zero_total_handles_division_safely(self):
        out = self._capture_render({})
        self.assertIn("Floor:  $0.00 (0%)", out)
        self.assertIn("Variable: $0.00 (100%)", out)
        self.assertIn("Variable dominates", out)

    def test_truncates_long_sku_and_unit_labels(self):
        long_sku = "A" * 90
        long_unit = "U" * 25
        out = self._capture_render({
            long_sku: {"cost": 1.0, "usage": 1.0, "unit": long_unit, "lines": 1},
        })
        self.assertIn("A" * 71, out)
        self.assertNotIn("A" * 72, out)
        self.assertIn("U" * 14, out)
        self.assertNotIn("U" * 15, out)


class TestRunQuery(unittest.TestCase):
    def test_builds_sql_and_parses_json_stdout(self):
        payload = [{"sku": "Idle VM", "cost": "3.5", "usage_qty": "2", "unit": "hour"}]
        completed = subprocess.CompletedProcess(
            args="bq", returncode=0, stdout=json.dumps(payload), stderr=""
        )
        with mock.patch.object(diagnose_gcp_cost.subprocess, "run", return_value=completed) as run_mock:
            rows = diagnose_gcp_cost.run_query(
                "my-proj", "billing_export.gcp_billing_export_v1_ABC", "Cloud Run", "2026-12-27"
            )
        self.assertEqual(rows, payload)
        cmd = run_mock.call_args.args[0]
        self.assertIn("`my-proj.billing_export.gcp_billing_export_v1_ABC`", cmd)
        self.assertIn("TIMESTAMP('2026-12-27 00:00:00 UTC')", cmd)
        self.assertIn("service.description = 'Cloud Run'", cmd)

    def test_raises_runtime_error_on_nonzero_exit(self):
        failed = subprocess.CompletedProcess(
            args="bq", returncode=1, stdout="", stderr="Error in query string: table not found"
        )
        with mock.patch.object(diagnose_gcp_cost.subprocess, "run", return_value=failed):
            with self.assertRaises(RuntimeError) as ctx:
                diagnose_gcp_cost.run_query("my-proj", "ds.tbl", "Cloud Run", "2026-12-27")
        self.assertIn("bq query failed", str(ctx.exception))
        self.assertIn("table not found", str(ctx.exception))


class TestMain(unittest.TestCase):
    def test_main_runs_pipeline_and_renders_output(self):
        sample_rows = [
            {"sku": "Min Instance CPU", "cost": 9.0, "usage_qty": 10, "unit": "vCPU-s"},
            {"sku": "Requests", "cost": 1.0, "usage_qty": 100, "unit": "count"},
        ]
        argv = [
            "diagnose_gcp_cost.py",
            "--project", "demo-proj",
            "--dataset", "billing_export",
            "--table", "gcp_billing_export_v1_123",
            "--service", "Cloud Run",
            "--day", "2026-12-27",
        ]
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(diagnose_gcp_cost, "run_query", return_value=sample_rows) as rq_mock, \
             contextlib.redirect_stdout(buf):
            diagnose_gcp_cost.main()
        rq_mock.assert_called_once_with(
            "demo-proj", "billing_export.gcp_billing_export_v1_123", "Cloud Run", "2026-12-27"
        )
        self.assertIn("Floor dominates", buf.getvalue())

    def test_main_requires_arguments(self):
        with mock.patch.object(sys, "argv", ["diagnose_gcp_cost.py"]):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    diagnose_gcp_cost.main()
        self.assertNotEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
