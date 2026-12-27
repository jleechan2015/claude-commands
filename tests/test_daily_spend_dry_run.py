"""Offline unit tests for scripts/daily_spend_dry_run.py."""

import contextlib
import importlib.util
import io
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "daily_spend_dry_run.py"
FIXTURE_PATH = REPO_ROOT / "tests" / "daily_spend_synthetic.json"


def _load_module(flag_line_fn, forecast_fn, render_email_fn):
    fake_forecast = types.ModuleType("month_forecast")
    fake_forecast.flag_line = flag_line_fn
    fake_forecast.forecast = forecast_fn
    fake_forecast.render_email = render_email_fn

    spec = importlib.util.spec_from_file_location(
        "daily_spend_dry_run_under_test", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"month_forecast": fake_forecast}):
        spec.loader.exec_module(module)
    return module


class DailySpendDryRunTests(unittest.TestCase):
    def setUp(self):
        self.fixtures = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    def _run_main(self, module, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["daily_spend_dry_run.py", *argv]),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = module.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_over_scenario_succeeds_and_simulates_text(self):
        calls = {}

        def fake_forecast(data):
            calls["forecast_data"] = data
            return {"status": "over"}

        def fake_render_email(result, data):
            calls["render_args"] = (result, data)
            return ("Budget Alert", "Plain body", "<p>HTML body</p>")

        def fake_flag_line(result):
            calls["flag_arg"] = result
            return "FLAG: OVER by 2000"

        mod = _load_module(fake_flag_line, fake_forecast, fake_render_email)
        code, out, err = self._run_main(mod, ["--scenario", "over"])

        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(
            out.strip(),
            "daily-spend dry-run: render ok; email=simulated; over-target-text=simulated",
        )
        self.assertEqual(calls["forecast_data"], self.fixtures["over"])
        self.assertEqual(
            calls["render_args"], ({"status": "over"}, self.fixtures["over"])
        )
        self.assertEqual(calls["flag_arg"], {"status": "over"})

    def test_on_track_scenario_succeeds_and_skips_text(self):
        mod = _load_module(
            flag_line_fn=lambda _r: "OK: on track",
            forecast_fn=lambda _d: {"status": "on-track"},
            render_email_fn=lambda _r, _d: ("Daily Spend", "Plain", "<p>HTML</p>"),
        )
        code, out, err = self._run_main(mod, ["--scenario", "on-track"])

        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(
            out.strip(),
            "daily-spend dry-run: render ok; email=simulated; over-target-text=skipped",
        )

    def test_over_scenario_without_over_flag_fails(self):
        mod = _load_module(
            flag_line_fn=lambda _r: "OK: under",
            forecast_fn=lambda _d: {"status": "unexpected"},
            render_email_fn=lambda _r, _d: ("Subject", "Plain", "<p>HTML</p>"),
        )
        code, out, _ = self._run_main(mod, ["--scenario", "over"])

        self.assertEqual(code, 1)
        self.assertEqual(out.strip(), "daily-spend dry-run: failed")

    def test_on_track_scenario_with_over_flag_fails(self):
        mod = _load_module(
            flag_line_fn=lambda _r: "FLAG: OVER",
            forecast_fn=lambda _d: {"status": "unexpected"},
            render_email_fn=lambda _r, _d: ("Subject", "Plain", "<p>HTML</p>"),
        )
        code, out, _ = self._run_main(mod, ["--scenario", "on-track"])

        self.assertEqual(code, 1)
        self.assertEqual(out.strip(), "daily-spend dry-run: failed")

    def test_empty_email_fields_fail(self):
        for email_tuple in (
            ("", "Plain", "<p>HTML</p>"),
            ("Subject", "", "<p>HTML</p>"),
            ("Subject", "Plain", ""),
        ):
            with self.subTest(email_tuple=email_tuple):
                mod = _load_module(
                    flag_line_fn=lambda _r: "OK",
                    forecast_fn=lambda _d: {},
                    render_email_fn=lambda _r, _d, t=email_tuple: t,
                )
                code, out, _ = self._run_main(mod, ["--scenario", "on-track"])
                self.assertEqual(code, 1)
                self.assertEqual(out.strip(), "daily-spend dry-run: failed")

    def test_forecast_exceptions_return_failure(self):
        for exc in (OSError("disk"), KeyError("k"), TypeError("t"), ValueError("v")):
            with self.subTest(exc=type(exc).__name__):

                def boom(_d, err=exc):
                    raise err

                mod = _load_module(
                    flag_line_fn=lambda _r: "OK",
                    forecast_fn=boom,
                    render_email_fn=lambda _r, _d: ("S", "P", "H"),
                )
                code, out, _ = self._run_main(mod, ["--scenario", "on-track"])
                self.assertEqual(code, 1)
                self.assertEqual(out.strip(), "daily-spend dry-run: failed")

    def test_missing_fixture_returns_failure(self):
        mod = _load_module(
            flag_line_fn=lambda _r: "OK",
            forecast_fn=lambda _d: {},
            render_email_fn=lambda _r, _d: ("S", "P", "H"),
        )
        with mock.patch.object(Path, "read_text", side_effect=OSError("missing")):
            code, out, _ = self._run_main(mod, ["--scenario", "on-track"])

        self.assertEqual(code, 1)
        self.assertEqual(out.strip(), "daily-spend dry-run: failed")

    def test_invalid_or_missing_scenario_exits_2(self):
        mod = _load_module(
            flag_line_fn=lambda _r: "OK",
            forecast_fn=lambda _d: {},
            render_email_fn=lambda _r, _d: ("S", "P", "H"),
        )
        for bad_argv in ([], ["--scenario", "invalid"]):
            with self.subTest(argv=bad_argv):
                with self.assertRaises(SystemExit) as ctx:
                    self._run_main(mod, bad_argv)
                self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
