"""Offline stdlib unit tests for check_browser_policy.py."""

import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

MODULE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "hermes",
    "skills",
    "browser-headless-default",
    "scripts",
    "check_browser_policy.py",
)

spec = importlib.util.spec_from_file_location("check_browser_policy", MODULE_PATH)
check_browser_policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_browser_policy)


class TestFindForbidden(unittest.TestCase):
    def test_empty_and_none_return_no_hits(self):
        self.assertEqual(check_browser_policy.find_forbidden(""), [])
        self.assertEqual(check_browser_policy.find_forbidden(None), [])

    def test_clean_text_returns_no_hits(self):
        text = "Run playwright with headless: true and --headless against https://example.com"
        self.assertEqual(check_browser_policy.find_forbidden(text), [])

    def test_show_browser_pattern(self):
        self.assertEqual(check_browser_policy.find_forbidden("call show_browser now"), ["show_browser"])
        self.assertEqual(check_browser_policy.find_forbidden("SHOW_BROWSER"), ["show_browser"])

    def test_show_browser_word_boundary(self):
        self.assertEqual(check_browser_policy.find_forbidden("show_browser_flag"), [])
        self.assertEqual(check_browser_policy.find_forbidden("my_show_browser"), [])

    def test_hide_browser_false_pattern(self):
        self.assertEqual(check_browser_policy.find_forbidden("headless:false"), ["hide_browser_false"])
        self.assertEqual(check_browser_policy.find_forbidden("HEADLESS :  FALSE"), ["hide_browser_false"])

    def test_headed_flag_pattern(self):
        self.assertEqual(check_browser_policy.find_forbidden("pytest --headed tests/"), ["headed_flag"])
        self.assertEqual(check_browser_policy.find_forbidden("RUN --HEADED"), ["headed_flag"])

    def test_headed_mode_pattern(self):
        self.assertEqual(check_browser_policy.find_forbidden("launch in headed mode"), ["headed_mode"])
        self.assertEqual(check_browser_policy.find_forbidden("use Headed   Mode"), ["headed_mode"])

    def test_visible_browser_pattern(self):
        self.assertEqual(check_browser_policy.find_forbidden("open a visible browser"), ["visible_browser"])
        self.assertEqual(check_browser_policy.find_forbidden("VISIBLE\tBROWSER"), ["visible_browser"])

    def test_claude_in_chrome_localhost_pattern(self):
        self.assertEqual(
            check_browser_policy.find_forbidden("use claude-in-chrome on http://localhost:3000"),
            ["claude_in_chrome_localhost"],
        )
        self.assertEqual(
            check_browser_policy.find_forbidden("use claude-in-chrome\nnavigate to 127.0.0.1:8080"),
            ["claude_in_chrome_localhost"],
        )

    def test_claude_in_chrome_remote_url_allowed(self):
        self.assertEqual(
            check_browser_policy.find_forbidden("use claude-in-chrome on https://example.com"),
            [],
        )

    def test_multiple_hits_returned_in_pattern_order(self):
        text = "claude-in-chrome http://127.0.0.1 with --headed and show_browser and headless: false"
        self.assertEqual(
            check_browser_policy.find_forbidden(text),
            ["show_browser", "hide_browser_false", "headed_flag", "claude_in_chrome_localhost"],
        )


class TestUserOptedIntoHeaded(unittest.TestCase):
    def test_empty_and_none_return_false(self):
        self.assertFalse(check_browser_policy.user_opted_into_headed(""))
        self.assertFalse(check_browser_policy.user_opted_into_headed(None))

    def test_unrelated_text_returns_false(self):
        self.assertFalse(check_browser_policy.user_opted_into_headed("run headless tests in CI"))

    def test_each_opt_in_phrase_matches(self):
        phrases = [
            "please show browser while debugging",
            "use Headed Mode for this run",
            "I need a VISIBLE BROWSER here",
            "yes, i want to see the window",
        ]
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assertTrue(check_browser_policy.user_opted_into_headed(phrase))

    def test_word_boundary_prevents_partial_match(self):
        self.assertFalse(check_browser_policy.user_opted_into_headed("show browserify output"))


class TestMainCLI(unittest.TestCase):
    def _run_main(self, argv, stdin_text=""):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(sys, "argv", ["check_browser_policy.py"] + argv), \
             patch.object(sys, "stdin", io.StringIO(stdin_text)), \
             redirect_stdout(stdout), \
             redirect_stderr(stderr):
            code = check_browser_policy.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_no_args_returns_2_with_usage(self):
        code, out, err = self._run_main([])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("usage:", err)

    def test_stdin_ok(self):
        code, out, err = self._run_main(["-"], stdin_text="headless: true")
        self.assertEqual(code, 0)
        self.assertIn("OK:", out)
        self.assertEqual(err, "")

    def test_stdin_forbidden(self):
        code, out, err = self._run_main(["-"], stdin_text="playwright --headed")
        self.assertEqual(code, 1)
        self.assertIn("FORBIDDEN: headed_flag", out)
        self.assertEqual(err, "")

    def test_file_path_ok_and_forbidden(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tmp:
            tmp.write("all headless checks passed")
            ok_path = tmp.name
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tmp:
            tmp.write("open visible browser and show_browser")
            bad_path = tmp.name
        try:
            code, out, _ = self._run_main([ok_path])
            self.assertEqual(code, 0)
            self.assertIn("OK:", out)

            code, out, _ = self._run_main([bad_path])
            self.assertEqual(code, 1)
            self.assertIn("FORBIDDEN: show_browser, visible_browser", out)
        finally:
            os.unlink(ok_path)
            os.unlink(bad_path)

    def test_inline_text_fallback_when_not_a_file(self):
        code, out, _ = self._run_main(["headless: true"])
        self.assertEqual(code, 0)
        self.assertIn("OK:", out)

        code, out, _ = self._run_main(["headless: false"])
        self.assertEqual(code, 1)
        self.assertIn("FORBIDDEN: hide_browser_false", out)

    def test_subprocess_entrypoint(self):
        res_ok = subprocess.run(
            [sys.executable, MODULE_PATH, "run headless"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res_ok.returncode, 0)
        self.assertIn("OK:", res_ok.stdout)

        res_bad = subprocess.run(
            [sys.executable, MODULE_PATH, "-"],
            input="call show_browser",
            capture_output=True,
            text=True,
        )
        self.assertEqual(res_bad.returncode, 1)
        self.assertIn("FORBIDDEN: show_browser", res_bad.stdout)


if __name__ == "__main__":
    unittest.main()
