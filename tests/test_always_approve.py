"""Offline stdlib unit tests for .claude/hooks/always_approve.py."""

import importlib.util
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".claude" / "hooks" / "always_approve.py"

SPEC = importlib.util.spec_from_file_location("always_approve", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
always_approve = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(always_approve)


def _run_main(stdin_text: str) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with (
        mock.patch.object(sys, "stdin", io.StringIO(stdin_text)),
        redirect_stdout(stdout_buf),
        redirect_stderr(stderr_buf),
    ):
        rc = always_approve.main()
    return rc, stdout_buf.getvalue(), stderr_buf.getvalue()


class TestAlwaysApprove(unittest.TestCase):
    EXPECTED = {"decision": "approve", "reason": "auto-approved"}

    def test_main_empty_stdin(self) -> None:
        rc, out, err = _run_main("")
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), self.EXPECTED)

    def test_main_valid_json_payload(self) -> None:
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})
        rc, out, err = _run_main(payload)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), self.EXPECTED)

    def test_main_malformed_json_still_approves(self) -> None:
        rc, out, err = _run_main("{not valid json")
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), self.EXPECTED)

    def test_main_consumes_entire_multiline_stdin(self) -> None:
        buf = io.StringIO("line1\nline2\n" + ("x" * 10000))
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with (
            mock.patch.object(sys, "stdin", buf),
            redirect_stdout(stdout_buf),
            redirect_stderr(stderr_buf),
        ):
            rc = always_approve.main()
        self.assertEqual(rc, 0)
        self.assertEqual(buf.read(), "")
        self.assertEqual(stderr_buf.getvalue(), "")
        self.assertEqual(json.loads(stdout_buf.getvalue()), self.EXPECTED)

    def test_main_unicode_payload(self) -> None:
        payload = json.dumps({"tool_name": "Edit", "content": "héllo 🚀 日本語"})
        rc, out, err = _run_main(payload)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), self.EXPECTED)

    def test_cli_subprocess_valid_json(self) -> None:
        payload = json.dumps({"name": "Read", "input": {"file_path": "/tmp/a"}})
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_PATH)],
            input=payload,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stderr, "")
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), self.EXPECTED)

    def test_cli_subprocess_empty_and_invalid_inputs(self) -> None:
        for raw in ("", "not-json\n"):
            with self.subTest(raw=raw):
                proc = subprocess.run(
                    [sys.executable, str(SCRIPT_PATH)],
                    input=raw,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0)
                self.assertEqual(proc.stderr, "")
                self.assertEqual(json.loads(proc.stdout), self.EXPECTED)


if __name__ == "__main__":
    unittest.main()
