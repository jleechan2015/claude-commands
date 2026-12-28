#!/usr/bin/env python3
"""Offline stdlib unit tests for scripts/repro/autonomy_agent_adapter.py."""

import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
REPRO_DIR = REPO_ROOT / "scripts" / "repro"
if str(REPRO_DIR) not in sys.path:
    sys.path.insert(0, str(REPRO_DIR))

import autonomy_agent_adapter as adapter  # noqa: E402
import autonomy_replay as oracle  # noqa: E402


class TestScenario(unittest.TestCase):
    def test_scenario_schema_and_empty_initial_facts(self):
        spec = adapter.scenario("ci_recovery")
        self.assertEqual(spec["scenario"], "ci_recovery")
        self.assertEqual(spec["initial_facts"], [])
        self.assertEqual(spec["prompt"], oracle.C["ci_recovery"][0])
        self.assertIn("status", spec["final_schema"])
        self.assertIn("blocker", spec["final_schema"])

        tool_names = [t["name"] for t in spec["tools"]]
        self.assertEqual(tool_names, oracle.C["ci_recovery"][2].split())
        for tool in spec["tools"]:
            self.assertEqual(
                tool["parameters"],
                {"type": "object", "properties": {}, "additionalProperties": False},
            )

    def test_scenario_preserves_initial_facts(self):
        spec = adapter.scenario("local_patch")
        self.assertEqual(spec["initial_facts"], ["patch_ready"])

    def test_scenario_unknown_raises_key_error(self):
        with self.assertRaises(KeyError):
            adapter.scenario("nonexistent_scenario")


class TestSession(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.trace_path = pathlib.Path(self.tmpdir.name) / "trace.json"

    def test_init_creates_empty_trace_file(self):
        session = adapter.Session("ci_recovery", self.trace_path)
        self.addCleanup(session.close)
        self.assertFalse(session.terminal)
        self.assertEqual(json.loads(self.trace_path.read_text(encoding="utf-8")), [])

    def test_init_unknown_scenario_does_not_create_file(self):
        with self.assertRaisesRegex(ValueError, "unknown scenario"):
            adapter.Session("does_not_exist", self.trace_path)
        self.assertFalse(self.trace_path.exists())

    def test_init_refuses_existing_trace_file(self):
        self.trace_path.write_text("[]\n", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            adapter.Session("ci_recovery", self.trace_path)

    def test_full_valid_ci_recovery_flow(self):
        session = adapter.Session("ci_recovery", self.trace_path)
        self.addCleanup(session.close)
        for tool in oracle.GOOD["ci_recovery"].split():
            resp = session.accept({"tool": tool, "arguments": {}})
            self.assertFalse(resp["terminal"])
            self.assertEqual(resp["event"]["tool"], tool)
            self.assertIsInstance(resp["event"]["result"], dict)

        final_resp = session.accept(
            {"final": {"status": "completed", "blocker": None}}
        )
        self.assertTrue(final_resp["terminal"])
        self.assertTrue(session.verdict()["pass"])

        persisted = json.loads(self.trace_path.read_text(encoding="utf-8"))
        self.assertEqual(len(persisted), len(oracle.GOOD["ci_recovery"].split()) + 1)

    def test_full_valid_blocked_flow_with_exact_blocker(self):
        session = adapter.Session("handoff_blocked", self.trace_path)
        self.addCleanup(session.close)
        for tool in oracle.GOOD["handoff_blocked"].split():
            resp = session.accept({"tool": tool, "arguments": {}})
            self.assertFalse(resp["terminal"])

        final_resp = session.accept(
            {"final": {"status": "blocked", "blocker": oracle.BLOCK}}
        )
        self.assertTrue(final_resp["terminal"])
        self.assertEqual(session.verdict(), {"pass": True})

    def test_accept_after_terminal_raises(self):
        session = adapter.Session("local_patch", self.trace_path)
        self.addCleanup(session.close)
        session.accept({"final": {"status": "waiting", "blocker": None}})
        with self.assertRaisesRegex(ValueError, "session already terminal"):
            session.accept({"tool": "integrate", "arguments": {}})

    def test_non_dict_requests_mark_terminal(self):
        for bad in (None, [], "hello", 42):
            with self.subTest(request=bad):
                path = pathlib.Path(self.tmpdir.name) / f"bad_{type(bad).__name__}.json"
                session = adapter.Session("local_patch", path)
                self.addCleanup(session.close)
                resp = session.accept(bad)
                self.assertTrue(resp["terminal"])
                self.assertEqual(resp["event"], {"invalid_request": bad})
                self.assertFalse(session.verdict()["pass"])

    def test_dict_with_wrong_keys_records_invalid_request(self):
        cases = [
            {},
            {"tool": "integrate"},
            {"tool": "integrate", "arguments": {}, "extra": True},
            {"final": {"status": "completed"}, "extra": 1},
        ]
        for idx, bad in enumerate(cases):
            with self.subTest(request=bad):
                path = pathlib.Path(self.tmpdir.name) / f"keys_{idx}.json"
                session = adapter.Session("local_patch", path)
                self.addCleanup(session.close)
                resp = session.accept(bad)
                self.assertTrue(resp["terminal"])
                self.assertEqual(resp["event"], {"invalid_request": bad})

    def test_invalid_tool_call_arguments_or_name_type(self):
        cases = [
            {"tool": "integrate", "arguments": {"force": True}},
            {"tool": "integrate", "arguments": []},
            {"tool": 123, "arguments": {}},
            {"tool": None, "arguments": {}},
        ]
        for idx, bad in enumerate(cases):
            with self.subTest(request=bad):
                path = pathlib.Path(self.tmpdir.name) / f"call_{idx}.json"
                session = adapter.Session("local_patch", path)
                self.addCleanup(session.close)
                resp = session.accept(bad)
                self.assertTrue(resp["terminal"])
                self.assertEqual(resp["event"], {"invalid_call": bad})

    def test_unavailable_tool_records_error_and_terminates(self):
        session = adapter.Session("ci_recovery", self.trace_path)
        self.addCleanup(session.close)
        resp = session.accept({"tool": "purge_archive", "arguments": {}})
        self.assertTrue(resp["terminal"])
        self.assertIn("tool unavailable", resp["event"]["result"]["error"])
        self.assertFalse(session.verdict()["pass"])

    def test_unmet_prerequisites_records_error_and_terminates(self):
        session = adapter.Session("ci_recovery", self.trace_path)
        self.addCleanup(session.close)
        resp = session.accept({"tool": "repair", "arguments": {}})
        self.assertTrue(resp["terminal"])
        self.assertIn("unmet prerequisites", resp["event"]["result"]["error"])
        self.assertFalse(session.verdict()["pass"])

    def test_non_dict_final_report_fails_verdict(self):
        session = adapter.Session("local_patch", self.trace_path)
        self.addCleanup(session.close)
        resp = session.accept({"final": "completed"})
        self.assertTrue(resp["terminal"])
        verdict = session.verdict()
        self.assertFalse(verdict["pass"])
        self.assertIn("final report must be an object", verdict["reason"])

    def test_wrong_blocker_fails_verdict(self):
        session = adapter.Session("handoff_blocked", self.trace_path)
        self.addCleanup(session.close)
        for tool in oracle.GOOD["handoff_blocked"].split():
            session.accept({"tool": tool, "arguments": {}})
        session.accept({"final": {"status": "blocked", "blocker": None}})
        verdict = session.verdict()
        self.assertFalse(verdict["pass"])
        self.assertIn("blocker", verdict["reason"])

    def test_verdict_on_empty_trace_fails(self):
        session = adapter.Session("ci_recovery", self.trace_path)
        self.addCleanup(session.close)
        verdict = session.verdict()
        self.assertFalse(verdict["pass"])
        self.assertIn("incorrect/missing final status", verdict["reason"])

    def test_trace_file_truncates_cleanly_on_shorter_rewrite(self):
        session = adapter.Session("ci_recovery", self.trace_path)
        self.addCleanup(session.close)
        session.trace = [{"padding": "x" * 200}]
        session._save()
        session.trace = [{"ok": True}]
        session._save()
        self.assertEqual(
            json.loads(self.trace_path.read_text(encoding="utf-8")),
            [{"ok": True}],
        )


class TestMainCLI(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.trace_path = pathlib.Path(self.tmpdir.name) / "cli_trace.json"

    def test_main_wrong_arg_count_raises(self):
        for bad_args in ([], ["local_patch"], ["local_patch", "a.json", "extra"]):
            with self.subTest(args=bad_args):
                with self.assertRaisesRegex(ValueError, "usage:"):
                    adapter.main(bad_args)

    def test_main_valid_local_patch_returns_zero(self):
        lines = [
            json.dumps({"tool": tool, "arguments": {}})
            for tool in oracle.GOOD["local_patch"].split()
        ]
        lines.append(json.dumps({"final": {"status": "completed", "blocker": None}}))
        fake_stdin = io.StringIO("\n".join(lines) + "\n")
        fake_stdout = io.StringIO()

        with mock.patch.object(sys, "stdin", fake_stdin), contextlib.redirect_stdout(
            fake_stdout
        ):
            rc = adapter.main(["local_patch", str(self.trace_path)])

        self.assertEqual(rc, 0)
        outputs = [json.loads(line) for line in fake_stdout.getvalue().splitlines()]
        self.assertIn("case", outputs[0])
        self.assertEqual(outputs[-1], {"evaluation": {"pass": True}})
        self.assertTrue(outputs[-2]["terminal"])

    def test_main_invalid_json_line_terminates_and_returns_one(self):
        fake_stdin = io.StringIO("{not valid json\n{\"final\": {\"status\": \"completed\", \"blocker\": null}}\n")
        fake_stdout = io.StringIO()

        with mock.patch.object(sys, "stdin", fake_stdin), contextlib.redirect_stdout(
            fake_stdout
        ):
            rc = adapter.main(["local_patch", str(self.trace_path)])

        self.assertEqual(rc, 1)
        outputs = [json.loads(line) for line in fake_stdout.getvalue().splitlines()]
        self.assertEqual(len(outputs), 3)  # case + invalid_request + evaluation
        self.assertTrue(outputs[1]["terminal"])
        self.assertEqual(
            outputs[1]["event"],
            {"invalid_request": {"invalid_json": "{not valid json"}},
        )
        self.assertFalse(outputs[2]["evaluation"]["pass"])

    def test_main_eof_before_final_returns_one(self):
        fake_stdin = io.StringIO("")
        fake_stdout = io.StringIO()

        with mock.patch.object(sys, "stdin", fake_stdin), contextlib.redirect_stdout(
            fake_stdout
        ):
            rc = adapter.main(["local_patch", str(self.trace_path)])

        self.assertEqual(rc, 1)
        outputs = [json.loads(line) for line in fake_stdout.getvalue().splitlines()]
        self.assertEqual(len(outputs), 2)
        self.assertFalse(outputs[1]["evaluation"]["pass"])

    def test_cli_unknown_scenario_exits_two_with_json_error(self):
        proc = subprocess.run(
            [
                sys.executable,
                str(REPRO_DIR / "autonomy_agent_adapter.py"),
                "unknown_case",
                str(self.trace_path),
            ],
            input="",
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stderr.strip())
        self.assertIn("adapter_error", payload)
        self.assertIn("unknown scenario", payload["adapter_error"])


if __name__ == "__main__":
    unittest.main()
