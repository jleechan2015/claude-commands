"""Offline stdlib unittest edge-case coverage for .claude/hooks/command_output_trimmer.py."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

_MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / ".claude"
    / "hooks"
    / "command_output_trimmer.py"
)


def _load_trimmer_module():
    spec = importlib.util.spec_from_file_location("command_output_trimmer", _MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


trimmer_mod = _load_trimmer_module()
Config = trimmer_mod.Config
CompressionStats = trimmer_mod.CompressionStats
OptimizedCommandOutputTrimmer = trimmer_mod.OptimizedCommandOutputTrimmer


class CommandOutputTrimmerTestBase(unittest.TestCase):
    def setUp(self) -> None:
        OptimizedCommandOutputTrimmer._reset_singleton_for_testing()
        self.env_patcher = mock.patch.dict(os.environ, {}, clear=False)
        self.env_patcher.start()
        os.environ.pop("CLAUDE_TRIMMER_DISABLE", None)
        os.environ.pop("CLAUDE_TRIMMER_MODE", None)
        # Ensure tests never depend on a host ~/.claude/settings.json file.
        self.exists_patcher = mock.patch.object(os.path, "exists", return_value=False)
        self.exists_patcher.start()
        self.trimmer = OptimizedCommandOutputTrimmer()

    def tearDown(self) -> None:
        self.exists_patcher.stop()
        self.env_patcher.stop()
        OptimizedCommandOutputTrimmer._reset_singleton_for_testing()


class TestCompressionStats(unittest.TestCase):
    def test_post_init_clamps_negative_savings_and_zero_original(self) -> None:
        expanded = CompressionStats(
            original_size=10,
            compressed_size=25,
            original_lines=2,
            compressed_lines=5,
        )
        self.assertEqual(expanded.bytes_saved, 0)
        self.assertEqual(expanded.lines_saved, 0)
        self.assertEqual(expanded.compression_ratio, 0.0)

        empty = CompressionStats(original_size=0, compressed_size=0)
        self.assertEqual(empty.compression_ratio, 0.0)

    def test_from_compression_uses_utf8_byte_lengths(self) -> None:
        original = "✅ line one\n✅ line two\n"
        compressed = "✅ ok"
        stats = CompressionStats.from_compression(
            original_output=original,
            compressed_output=compressed,
            command_type="test",
        )
        self.assertEqual(stats.original_size, len(original.encode("utf-8")))
        self.assertEqual(stats.compressed_size, len(compressed.encode("utf-8")))
        self.assertEqual(stats.original_lines, 2)
        self.assertEqual(stats.compressed_lines, 1)
        self.assertEqual(stats.lines_saved, 1)
        self.assertEqual(stats.command_type, "test")
        self.assertGreater(stats.compression_ratio, 0.0)
        self.assertLessEqual(stats.compression_ratio, 1.0)


class TestConfigValidationAndDetection(CommandOutputTrimmerTestBase):
    def test_validate_config_rejects_bad_types_and_out_of_range_values(self) -> None:
        stderr_buf = io.StringIO()
        with redirect_stderr(stderr_buf):
            validated = self.trimmer._validate_config(
                {
                    "enabled": "yes",
                    "compression_threshold": 1.5,
                    "log_statistics": 1,
                    "preserve_errors": "true",
                    "max_output_lines": 0,
                    "performance_mode": "fast",
                },
                "/fake/settings.json",
            )
        self.assertEqual(validated, {})
        warning_text = stderr_buf.getvalue()
        self.assertIn("enabled", warning_text)
        self.assertIn("compression_threshold", warning_text)
        self.assertIn("max_output_lines", warning_text)

    def test_validate_config_accepts_boundary_values(self) -> None:
        validated = self.trimmer._validate_config(
            {
                "enabled": False,
                "compression_threshold": 0.0,
                "max_output_lines": 1,
                "custom_extra": {"k": "v"},
            },
            "/fake/settings.json",
        )
        self.assertEqual(validated["enabled"], False)
        self.assertEqual(validated["compression_threshold"], 0.0)
        self.assertEqual(validated["max_output_lines"], 1)
        self.assertEqual(validated["custom_extra"], {"k": "v"})

    def test_detect_command_type_checks_only_sample_prefix(self) -> None:
        self.assertEqual(self.trimmer.detect_command_type("pytest -q"), "test")
        self.assertEqual(self.trimmer.detect_command_type("Pushing to origin/main"), "pushl")
        self.assertEqual(self.trimmer.detect_command_type("TOTAL 88%"), "coverage")
        self.assertEqual(self.trimmer.detect_command_type("TODO: finish"), "execute")
        self.assertEqual(self.trimmer.detect_command_type("Cerebras run"), "cerebras")
        self.assertEqual(self.trimmer.detect_command_type("tmux session"), "orchestrate")
        self.assertEqual(self.trimmer.detect_command_type("plain output"), "generic")

        late_keyword = ("x" * (Config.DETECTION_SAMPLE_SIZE + 5)) + "pytest"
        self.assertEqual(self.trimmer.detect_command_type(late_keyword), "generic")


class TestPassthroughAndBypass(CommandOutputTrimmerTestBase):
    def test_env_toggles_disable_trimming(self) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_TRIMMER_DISABLE": "TRUE"}):
            self.assertTrue(self.trimmer._should_bypass("x\n" * 120))
        with mock.patch.dict(os.environ, {"CLAUDE_TRIMMER_MODE": "  Raw "}):
            self.assertTrue(self.trimmer._should_bypass("x\n" * 120))

    def test_marker_and_whitespace_collapsed_requests_bypass(self) -> None:
        long_lines = "\n".join(f"line {i}" for i in range(150))
        marked = f"{long_lines}\n[CLAUDE:NO-TRIM]"
        self.assertEqual(self.trimmer.process_output(marked), marked)

        multiline_req = f"{long_lines}\nplease show   \n  full output"
        self.assertEqual(self.trimmer.process_output(multiline_req), multiline_req)

    def test_invalid_regex_passthrough_request_is_ignored(self) -> None:
        self.trimmer.config["passthrough_requests"] = [
            {"regex": "[unclosed"},
            {"regex": r"override\s+me"},
            "ignored_non_dict_entry" if False else 123,
        ]
        self.assertFalse(self.trimmer._contains_passthrough_requests("normal output"))
        self.assertTrue(self.trimmer._contains_passthrough_requests("override\nme"))


class TestHookPayloadSummarization(CommandOutputTrimmerTestBase):
    def test_truncate_text_boundaries(self) -> None:
        self.assertEqual(OptimizedCommandOutputTrimmer._truncate_text("abcdef", 0), "")
        self.assertEqual(OptimizedCommandOutputTrimmer._truncate_text("abcdef", 3), "abc")
        self.assertEqual(OptimizedCommandOutputTrimmer._truncate_text("abc", 3), "abc")
        self.assertEqual(OptimizedCommandOutputTrimmer._truncate_text("abcdef", 5), "ab...")

    def test_summarize_hook_payload_ignores_invalid_and_non_target_events(self) -> None:
        self.assertIsNone(self.trimmer._summarize_hook_payload("{not-json"))
        self.assertIsNone(self.trimmer._summarize_hook_payload(json.dumps([1, 2, 3])))
        self.assertIsNone(
            self.trimmer._summarize_hook_payload(
                json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Edit"})
            )
        )
        self.assertIsNone(
            self.trimmer._summarize_hook_payload(
                json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash"})
            )
        )

    def test_summarize_hook_payload_compacts_large_edit_payload(self) -> None:
        payload = {
            "session_id": "s1",
            "hook_event_name": "PostToolUse",
            "tool_name": "Edit",
            "tool_input": {
                "file_path": "/tmp/example.py",
                "replace_all": True,
                "old_string": "a" * 800,
                "new_string": "b" * 800,
                "extra_list": list(range(10)),
            },
            "tool_response": {"nested": {"k" + str(i): "v" * 100 for i in range(8)}},
        }
        raw = json.dumps(payload)
        result = self.trimmer.process_output(raw)
        self.assertLess(len(result.encode("utf-8")), len(raw.encode("utf-8")))
        parsed = json.loads(result)
        self.assertEqual(parsed["summary_version"], 1)
        self.assertTrue(parsed["truncated"])
        self.assertTrue(parsed["tool_input"]["replace_all"])
        self.assertTrue(parsed["tool_input"]["old_string"]["truncated"])
        self.assertEqual(parsed["tool_input"]["old_string"]["bytes"], 800)


class TestTrimmingAndEdgeCases(CommandOutputTrimmerTestBase):
    def test_fast_trim_returns_unchanged_when_within_limit(self) -> None:
        lines = [f"line {i}" for i in range(Config.FAST_TRIM_MAX_LINES)]
        self.assertEqual(self.trimmer.fast_trim(lines), lines)

    def test_summarize_middle_content_extracts_signals_and_truncates(self) -> None:
        self.assertEqual(self.trimmer._summarize_middle_content([]), [])

        middle = [
            "ERROR: boom",
            "See https://example.com/details",
            "✅ step finished",
            "Updated PR #42 on branch main",
        ] * 4
        summary = self.trimmer._summarize_middle_content(middle, max_summary_lines=8)
        self.assertEqual(len(summary), 8)
        self.assertEqual(summary[-1], "... [SUMMARY TRUNCATED] ...\n")
        joined = "\n".join(summary)
        self.assertIn("Errors/Warnings found:", joined)

        generic_summary = self.trimmer._summarize_middle_content(["alpha beta gamma"])
        self.assertIn("Content types found:", "\n".join(generic_summary))

    def test_trim_test_output_preserves_failures_and_caps_passed(self) -> None:
        lines = [
            "test_1 PASSED",
            "test_2 PASSED",
            "test_3 PASSED",
            "test_4 PASSED",
            "test_5 PASSED",
            "test_6 FAILED",
            "ERROR: traceback here",
        ]
        result = self.trimmer.trim_test_output(lines)
        self.assertIn("test_6 FAILED", result)
        self.assertIn("ERROR: traceback here", result)
        self.assertEqual(sum(1 for line in result if "PASSED" in line), 3)
        self.assertIn("... [2 more passed tests compressed] ...", result)

    def test_trim_pushl_coverage_and_execute_outputs(self) -> None:
        pushl_lines = [f"git step {i}" for i in range(12)] + [
            "PR #99 https://github.com/org/repo/pull/99"
        ]
        pushl_out = self.trimmer.trim_pushl_output(pushl_lines)
        self.assertIn("PR #99 https://github.com/org/repo/pull/99", pushl_out)
        # First 5 match max_git_lines; lines 5-9 are kept by the len(trimmed) < 10 fallback.
        self.assertEqual(sum(1 for line in pushl_out if line.startswith("git step")), 10)
        self.assertNotIn("git step 10", pushl_out)

        cov_lines = [f"header {i}" for i in range(6)] + ["foo.py 10 2 80%", "TOTAL 80%"]
        cov_out = self.trimmer.compress_coverage_output(cov_lines)
        self.assertNotIn("header 5", cov_out)
        self.assertIn("foo.py 10 2 80%", cov_out)
        self.assertIn("TOTAL 80%", cov_out)

        exec_lines = [f"note {i}" for i in range(12)] + [
            "TODO: verify",
            "- [x] done",
            "❌ broken",
        ]
        exec_out = self.trimmer.compress_execute_output(exec_lines)
        self.assertNotIn("note 11", exec_out)
        self.assertIn("TODO: verify", exec_out)
        self.assertIn("- [x] done", exec_out)
        self.assertIn("❌ broken", exec_out)

    def test_trim_args_truncates_values_and_resolves_key_collisions(self) -> None:
        self.assertIsNone(self.trimmer.trim_args(None))
        limit = Config.ARG_LENGTH_LIMIT
        prefix = "k" * limit
        args = {
            prefix + "_a": "x" * (limit + 50),
            prefix + "_b": ["y" * (limit + 10), 42],
            prefix + "_c": "ok",
        }
        trimmed = self.trimmer.trim_args(args)
        self.assertEqual(len(trimmed), 3)
        for key in trimmed:
            self.assertLessEqual(len(key), limit)
        self.assertIn(prefix, trimmed)
        self.assertEqual(trimmed[prefix], "x" * limit)
        dup_keys = [k for k in trimmed if "__dup" in k]
        self.assertEqual(len(dup_keys), 2)

    def test_process_output_short_aggressive_and_stats_reset(self) -> None:
        self.assertEqual(self.trimmer.get_performance_report(), "No performance data")

        short_output = "\n".join(f"line {i}" for i in range(10))
        self.assertEqual(self.trimmer.process_output(short_output), short_output)

        long_output = "\n".join(f"line {i}" for i in range(150))
        compressed, stats = self.trimmer.compress_output(long_output)
        self.assertLess(len(compressed.splitlines()), len(long_output.splitlines()))
        self.assertGreater(stats.lines_saved, 0)
        self.assertIn("Avg:", self.trimmer.get_performance_report())

        self.trimmer.stats_summary["count"] = Config.STATS_RESET_THRESHOLD
        self.trimmer._update_stats(100, 50)
        self.assertEqual(self.trimmer.stats_summary["count"], 0)
        self.assertEqual(self.trimmer.stats_summary["total_saved"], 0)


if __name__ == "__main__":
    unittest.main()
