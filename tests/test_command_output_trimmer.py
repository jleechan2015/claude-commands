#!/usr/bin/env python3
"""Offline unit tests for .claude/hooks/command_output_trimmer.py."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HOOK_PATH = Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "command_output_trimmer.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("command_output_trimmer", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cot = _load_module()


class CommandOutputTrimmerTest(unittest.TestCase):
    def setUp(self):
        cot.OptimizedCommandOutputTrimmer._reset_singleton_for_testing()
        self._env_patch = mock.patch.dict(os.environ, {}, clear=False)
        self._env_patch.start()
        os.environ.pop("CLAUDE_TRIMMER_DISABLE", None)
        os.environ.pop("CLAUDE_TRIMMER_MODE", None)

    def tearDown(self):
        self._env_patch.stop()
        cot.OptimizedCommandOutputTrimmer._reset_singleton_for_testing()

    def _make_trimmer(self):
        # Point HOME to a clean temp dir so ~/.claude/settings.json is isolated.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {"HOME": tmp.name}):
            return cot.OptimizedCommandOutputTrimmer()

    def test_compression_stats_edge_cases(self):
        empty = cot.CompressionStats.from_compression("", "")
        self.assertEqual(empty.original_size, 0)
        self.assertEqual(empty.bytes_saved, 0)
        self.assertEqual(empty.lines_saved, 0)
        self.assertEqual(empty.compression_ratio, 0.0)

        expanded = cot.CompressionStats.from_compression("a", "abcdef\nline2")
        self.assertEqual(expanded.bytes_saved, 0)
        self.assertEqual(expanded.lines_saved, 0)
        self.assertEqual(expanded.compression_ratio, 0.0)

        utf8 = cot.CompressionStats.from_compression("héllo\nworld\n", "héllo\n")
        self.assertGreater(utf8.original_size, len("héllo\nworld\n"))
        self.assertEqual(utf8.lines_saved, 1)
        self.assertGreater(utf8.compression_ratio, 0.0)
        self.assertLessEqual(utf8.compression_ratio, 1.0)

    def test_validate_config_rejects_invalid_and_keeps_valid(self):
        trimmer = self._make_trimmer()
        stderr = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr):
            validated = trimmer._validate_config(
                {
                    "enabled": "yes",
                    "compression_threshold": 1.5,
                    "max_output_lines": 0,
                    "log_statistics": True,
                    "performance_mode": False,
                    "extra_flag": 42,
                },
                "/tmp/settings.json",
            )
        self.assertNotIn("enabled", validated)
        self.assertNotIn("compression_threshold", validated)
        self.assertNotIn("max_output_lines", validated)
        self.assertIs(validated["log_statistics"], True)
        self.assertIs(validated["performance_mode"], False)
        self.assertEqual(validated["extra_flag"], 42)
        self.assertIn("enabled", stderr.getvalue())
        self.assertIn("compression_threshold", stderr.getvalue())
        self.assertIn("max_output_lines", stderr.getvalue())

    def test_load_config_handles_invalid_json(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        claude_dir = Path(tmp.name) / ".claude"
        claude_dir.mkdir()
        (claude_dir / "settings.json").write_text("{not valid json")

        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": tmp.name}), mock.patch.object(
            sys, "stderr", stderr
        ):
            trimmer = cot.OptimizedCommandOutputTrimmer()

        self.assertTrue(trimmer.config["enabled"])
        self.assertIn("CONFIG ERROR", stderr.getvalue())

    def test_detect_command_type_and_sample_limit(self):
        trimmer = self._make_trimmer()
        self.assertEqual(trimmer.detect_command_type("pytest -q test_foo.py"), "test")
        self.assertEqual(trimmer.detect_command_type("Pushing to origin/main PR #12"), "pushl")
        self.assertEqual(trimmer.detect_command_type("TOTAL 100 10 90%"), "coverage")
        self.assertEqual(trimmer.detect_command_type("TODO: finish task"), "execute")
        self.assertEqual(trimmer.detect_command_type("Cerebras speed report"), "cerebras")
        self.assertEqual(trimmer.detect_command_type("plain log output"), "generic")

        # Pattern after DETECTION_SAMPLE_SIZE must not match.
        padded = ("x" * (cot.Config.DETECTION_SAMPLE_SIZE + 20)) + " pytest PASSED"
        self.assertEqual(trimmer.detect_command_type(padded), "generic")

    def test_bypass_env_markers_and_requests(self):
        trimmer = self._make_trimmer()
        long_output = "\n".join(f"line {i}" for i in range(120))

        with mock.patch.dict(os.environ, {"CLAUDE_TRIMMER_DISABLE": "true"}):
            self.assertEqual(trimmer.process_output(long_output), long_output)

        with mock.patch.dict(os.environ, {"CLAUDE_TRIMMER_MODE": "passthrough"}):
            self.assertEqual(trimmer.process_output(long_output), long_output)

        marked = "[CLAUDE:NO-TRIM]\n" + long_output
        self.assertEqual(trimmer.process_output(marked), marked)

        # Collapsed whitespace match + invalid regex ignored safely.
        trimmer.config["passthrough_requests"] = [
            "please show full output",
            {"regex": "[unclosed"},
            {"regex": r"raw\s+dump"},
        ]
        self.assertTrue(trimmer._contains_passthrough_requests("please show   full\noutput"))
        self.assertTrue(trimmer._contains_passthrough_requests("here is a raw  dump"))
        self.assertFalse(trimmer._contains_passthrough_requests("normal output"))

    def test_fast_trim_and_middle_summary(self):
        trimmer = self._make_trimmer()
        short = [f"line {i}" for i in range(10)]
        self.assertEqual(trimmer.fast_trim(short), short)

        lines = [f"head {i}" for i in range(30)]
        lines += [
            "ERROR: something broke",
            "See https://example.com/details for info",
            "✅ PASSED check",
            "Merged PR #99 on branch main",
        ]
        lines += [f"tail {i}" for i in range(30)]
        trimmed = trimmer.fast_trim(lines, max_lines=50)
        joined = "\n".join(trimmed)
        self.assertIn("SUMMARY of", joined)
        self.assertIn("ERROR: something broke", joined)
        self.assertIn("https://example.com/details", joined)
        self.assertIn("PR #99", joined)

        # Fallback basic stats when middle has no special markers.
        basic = trimmer._summarize_middle_content([f"alpha beta {i}" for i in range(10)])
        self.assertTrue(any("Content types found:" in line for line in basic))

        # Truncation when max_summary_lines is tight.
        capped = trimmer._summarize_middle_content(
            ["ERROR " + str(i) for i in range(20)], max_summary_lines=3
        )
        self.assertEqual(len(capped), 3)
        self.assertIn("SUMMARY TRUNCATED", capped[-1])

    def test_summarize_hook_payload_edit_tool(self):
        trimmer = self._make_trimmer()
        self.assertIsNone(trimmer._summarize_hook_payload("not json"))
        self.assertIsNone(trimmer._summarize_hook_payload("[1, 2, 3]"))
        self.assertIsNone(
            trimmer._summarize_hook_payload(
                json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Edit"})
            )
        )
        self.assertIsNone(
            trimmer._summarize_hook_payload(
                json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash"})
            )
        )

        big_payload = json.dumps(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "Edit",
                "session_id": "s1",
                "tool_input": {
                    "file_path": "/tmp/file.py",
                    "old_string": "a" * 500,
                    "new_string": "b" * 500,
                    "replace_all": True,
                },
                "tool_response": {"items": list(range(20)), "nested": {"x": "y" * 400}},
            }
        )
        summarized = trimmer.process_output(big_payload)
        parsed = json.loads(summarized)
        self.assertEqual(parsed["summary_version"], 1)
        self.assertTrue(parsed["truncated"])
        self.assertTrue(parsed["tool_input"]["old_string"]["truncated"])
        self.assertIs(parsed["tool_input"]["replace_all"], True)
        self.assertLess(len(summarized), len(big_payload))

    def test_trim_test_and_pushl_and_coverage_and_execute(self):
        trimmer = self._make_trimmer()
        test_lines = [f"test_{i} PASSED" for i in range(10)] + ["test_bad FAILED", "ERROR boom"]
        trimmed_test = trimmer.trim_test_output(test_lines)
        self.assertIn("test_bad FAILED", trimmed_test)
        self.assertIn("ERROR boom", trimmed_test)
        self.assertTrue(any("7 more passed tests compressed" in l for l in trimmed_test))

        pushl_lines = [f"git step {i}" for i in range(15)] + ["PR #42 https://github.com/org/repo/pull/42"]
        trimmed_pushl = trimmer.trim_pushl_output(pushl_lines)
        self.assertIn("PR #42 https://github.com/org/repo/pull/42", trimmed_pushl)

        cov = ["header"] + [f"mod{i}.py" for i in range(10)] + ["TOTAL 10 0 100%"]
        self.assertIn("TOTAL 10 0 100%", trimmer.compress_coverage_output(cov))

        exe = [f"noise {i}" for i in range(15)] + ["TODO: write docs", "- [ ] check"]
        exe_trimmed = trimmer.compress_execute_output(exe)
        self.assertIn("TODO: write docs", exe_trimmed)
        self.assertIn("- [ ] check", exe_trimmed)

    def test_trim_args_truncation_and_key_collisions(self):
        trimmer = self._make_trimmer()
        limit = cot.Config.ARG_LENGTH_LIMIT
        self.assertIsNone(trimmer.trim_args(None))
        self.assertEqual(trimmer.trim_args(42), 42)
        self.assertEqual(len(trimmer.trim_args("x" * (limit + 50))), limit)

        # Colliding keys after truncation get __dup1 / __dup2 suffixes.
        prefix = "k" * limit
        result = trimmer.trim_args(
            {
                prefix + "A": ["v" * (limit + 5), 1],
                prefix + "B": "short",
                prefix + "C": "also_short",
            }
        )
        self.assertEqual(len(result), 3)
        keys = list(result.keys())
        self.assertTrue(any(k.endswith("__dup1") for k in keys))
        self.assertTrue(any(k.endswith("__dup2") for k in keys))
        first_val = result[keys[0]]
        self.assertEqual(len(first_val[0]), limit)

    def test_process_output_modes_and_stats_reset(self):
        trimmer = self._make_trimmer()
        # Under 20 lines returns unchanged.
        small = "\n".join(f"line {i}" for i in range(15))
        self.assertEqual(trimmer.process_output(small), small)

        # Standard mode dispatches to test trimmer.
        trimmer.config["performance_mode"] = False
        test_output = "\n".join([f"test_{i} PASSED" for i in range(30)] + ["test_fail FAILED"])
        out = trimmer.process_output(test_output)
        self.assertIn("test_fail FAILED", out)
        self.assertIn("more passed tests compressed", out)

        # Stats reset past STATS_RESET_THRESHOLD.
        trimmer.stats_summary["count"] = cot.Config.STATS_RESET_THRESHOLD
        trimmer._update_stats(100, 40)
        self.assertEqual(trimmer.stats_summary["count"], 0)
        self.assertEqual(trimmer.stats_summary["total_saved"], 0)

    def test_main_stdin_buffer_and_text_fallback_truncation(self):
        self._make_trimmer()

        class FakeBufferStdin:
            def __init__(self, data: bytes):
                self.buffer = io.BytesIO(data)

        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(cot.Config, "MAX_INPUT_SIZE", 10), mock.patch.object(
            sys, "stdin", FakeBufferStdin(b"0123456789EXTRA")
        ), mock.patch.object(sys, "stdout", stdout), mock.patch.object(
            sys, "stderr", stderr
        ):
            rc = cot.main()
        self.assertEqual(rc, 0)
        self.assertEqual(stdout.getvalue(), "0123456789")
        self.assertIn("truncating", stderr.getvalue())

        stdout2 = io.StringIO()
        stderr2 = io.StringIO()
        text_only = io.StringIO("abcdefghijklmno")
        with mock.patch.object(cot.Config, "MAX_INPUT_SIZE", 8), mock.patch.object(
            sys, "stdin", text_only
        ), mock.patch.object(sys, "stdout", stdout2), mock.patch.object(
            sys, "stderr", stderr2
        ):
            rc2 = cot.main()
        self.assertEqual(rc2, 0)
        self.assertEqual(stdout2.getvalue(), "abcdefgh")
        self.assertIn("truncating", stderr2.getvalue())


if __name__ == "__main__":
    unittest.main()
