"""Offline unit tests for .claude/hooks/mem0_recall.py."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HOOK_PATH = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "mem0_recall.py"


def _load_hook():
    stub_cfg = SimpleNamespace(
        MEM0_CONFIG={"vector_store": {"provider": "stub"}},
        USER_ID="test-user",
        mem0_hooks_enabled=lambda: True,
    )
    spec = importlib.util.spec_from_file_location("claude_mem0_recall", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"mem0_config": stub_cfg}):
        spec.loader.exec_module(module)
    return module


hook = _load_hook()


class TestClaudeMem0Recall(unittest.TestCase):
    def _run_main(
        self,
        raw_stdin: str,
        *,
        enabled=True,
        enabled_exc=None,
        search_result=None,
        search_exc=None,
        throttle_path=None,
    ):
        stdout = io.StringIO()
        stderr = io.StringIO()
        calls = []

        def fake_enabled():
            if enabled_exc is not None:
                raise enabled_exc
            return enabled

        def fake_search(query, **kwargs):
            calls.append((query, kwargs))
            if search_exc is not None:
                raise search_exc
            return search_result if search_result is not None else {"results": []}

        fake_memory = SimpleNamespace(search=fake_search)
        fake_mem0 = SimpleNamespace(
            Memory=SimpleNamespace(from_config=lambda cfg: fake_memory)
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            tfile = throttle_path or os.path.join(tmpdir, "mem0_recall_last")
            with patch("sys.stdin", io.StringIO(raw_stdin)), \
                 patch.object(hook, "mem0_hooks_enabled", side_effect=fake_enabled), \
                 patch.object(hook, "_THROTTLE_FILE", tfile), \
                 patch.dict(sys.modules, {"mem0": fake_mem0}), \
                 contextlib.redirect_stdout(stdout), \
                 contextlib.redirect_stderr(stderr):
                with self.assertRaises(SystemExit) as ctx:
                    hook.main()
            self.assertEqual(ctx.exception.code, 0)
            return stdout.getvalue(), stderr.getvalue(), calls

    def test_invalid_json_exits_silently(self):
        out, err, calls = self._run_main("{not json")
        self.assertEqual(out, "")
        self.assertEqual(err, "")
        self.assertEqual(calls, [])

    def test_short_or_empty_prompt_skips_search(self):
        for payload in [{}, {"prompt": ""}, {"prompt": "   "}, {"prompt": "too short"}]:
            with self.subTest(payload=payload):
                out, err, calls = self._run_main(json.dumps(payload))
                self.assertEqual(out, "")
                self.assertEqual(err, "")
                self.assertEqual(calls, [])

    def test_slash_command_skips_search(self):
        prompt = "/status check everything in the repository right now"
        out, _, calls = self._run_main(json.dumps({"prompt": prompt}))
        self.assertEqual(out, "")
        self.assertEqual(calls, [])

    def test_hooks_disabled_skips_search_and_throttle(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tfile = os.path.join(tmpdir, "mem0_recall_last")
            prompt = "Please review the current architecture and suggest improvements"
            out, err, calls = self._run_main(
                json.dumps({"prompt": prompt}),
                enabled=False,
                throttle_path=tfile,
            )
            self.assertEqual(out, "")
            self.assertEqual(err, "")
            self.assertEqual(calls, [])
            self.assertFalse(os.path.exists(tfile))

    def test_hooks_enabled_exception_fails_open_with_stderr(self):
        prompt = "Please explain how the retry loop handles transient errors"
        out, err, calls = self._run_main(
            json.dumps({"prompt": prompt}),
            enabled_exc=RuntimeError("gate boom"),
        )
        self.assertEqual(out, "")
        self.assertIn("gate boom", err)
        self.assertEqual(calls, [])

    def test_throttle_active_skips_search(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tfile = os.path.join(tmpdir, "mem0_recall_last")
            Path(tfile).touch()
            prompt = "Tell me about the deployment pipeline for staging builds"
            out, _, calls = self._run_main(
                json.dumps({"prompt": prompt}),
                throttle_path=tfile,
            )
            self.assertEqual(out, "")
            self.assertEqual(calls, [])

    def test_throttle_expired_runs_search(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tfile = os.path.join(tmpdir, "mem0_recall_last")
            Path(tfile).touch()
            old_time = time.time() - (hook._THROTTLE_SECS + 10)
            os.utime(tfile, (old_time, old_time))
            prompt = "Tell me about the deployment pipeline for staging builds"
            out, _, calls = self._run_main(
                json.dumps({"prompt": prompt}),
                throttle_path=tfile,
                search_result={"results": [{"score": 0.85, "memory": "Use staging tag"}]},
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], prompt)
            self.assertEqual(calls[0][1]["limit"], hook.TOP_K)
            self.assertEqual(calls[0][1]["user_id"], "test-user")
            data = json.loads(out)
            ctx = data["hookSpecificOutput"]["additionalContext"]
            self.assertIn("- [0.85] Use staging tag", ctx)

    def test_dict_and_list_search_results_with_data_fallback(self):
        prompt = "Summarize the repository test layout and conventions"
        out, _, _ = self._run_main(
            json.dumps({"prompt": prompt}),
            search_result=[
                {"score": 0.72, "data": "Fallback data field"},
                {"score": 0.91, "memory": "  Preferred memory field  "},
            ],
        )
        parsed = json.loads(out)
        self.assertEqual(parsed["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        ctx = parsed["hookSpecificOutput"]["additionalContext"]
        self.assertIn("## Relevant memories (from past sessions)", ctx)
        self.assertIn("- [0.72] Fallback data field", ctx)
        self.assertIn("- [0.91] Preferred memory field", ctx)

    def test_score_threshold_and_non_numeric_scores_filtered(self):
        prompt = "Explain how scoring filters low relevance results"
        out, _, _ = self._run_main(
            json.dumps({"prompt": prompt}),
            search_result={
                "results": [
                    {"score": hook.SCORE_THRESHOLD - 0.01, "memory": "below threshold"},
                    {"score": "0.99", "memory": "string score ignored"},
                    {"score": None, "memory": "none score ignored"},
                    {"score": hook.SCORE_THRESHOLD, "memory": "at threshold kept"},
                ]
            },
        )
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("below threshold", ctx)
        self.assertNotIn("string score ignored", ctx)
        self.assertNotIn("none score ignored", ctx)
        self.assertIn(f"- [{hook.SCORE_THRESHOLD:.2f}] at threshold kept", ctx)

    def test_cr_denylist_skipped_and_reported_when_valid_hit_exists(self):
        prompt = "Check what stale code review memories get filtered out"
        out, _, _ = self._run_main(
            json.dumps({"prompt": prompt}),
            search_result={
                "results": [
                    {
                        "score": 0.95,
                        "memory": "The code review status is CHANGES_REQUESTED right now",
                    },
                    {
                        "score": 0.92,
                        "memory": "Already posted review command to @coderabbitai yesterday",
                    },
                    {"score": 0.80, "memory": "Valid architectural decision"},
                ]
            },
        )
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("- [0.80] Valid architectural decision", ctx)
        self.assertNotIn("CHANGES_REQUESTED", ctx)
        self.assertNotIn("@coderabbitai", ctx)
        self.assertIn("- (skipped 2 stale CR-denylist memory entries)", ctx)

    def test_all_filtered_or_empty_exits_without_stdout(self):
        prompt = "Check early exit when every returned item is unusable"
        out, _, _ = self._run_main(
            json.dumps({"prompt": prompt}),
            search_result={
                "results": [
                    {"score": 0.95, "memory": "Waiting for CR to respond"},
                    {"score": 0.90, "memory": "   "},
                    {"score": 0.10, "memory": "too low"},
                ]
            },
        )
        self.assertEqual(out, "")

    def test_search_exception_swallowed_gracefully(self):
        prompt = "Verify that a backend search failure never blocks the prompt"
        out, err, calls = self._run_main(
            json.dumps({"prompt": prompt}),
            search_exc=RuntimeError("qdrant unavailable"),
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(out, "")
        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()
