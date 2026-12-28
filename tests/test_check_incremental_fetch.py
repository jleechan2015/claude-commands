"""Offline stdlib unit tests for .claude/commands/check_incremental_fetch.py."""

import io
import importlib.util
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / ".claude" / "commands" / "check_incremental_fetch.py"


def _load_module():
    """Load check_incremental_fetch with a stubbed CommentFetch dependency."""
    fake_pkg = types.ModuleType("_copilot_modules")
    fake_commentfetch = types.ModuleType("_copilot_modules.commentfetch")

    class _StubCommentFetch:
        def __init__(self, pr_number):
            self.pr_number = pr_number

        def check_for_new_comments(self, since):
            raise NotImplementedError

        def execute(self):
            raise NotImplementedError

        def get_execution_time(self):
            return 0.0

    fake_commentfetch.CommentFetch = _StubCommentFetch
    fake_pkg.commentfetch = fake_commentfetch

    spec = importlib.util.spec_from_file_location("check_incremental_fetch", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(
        sys.modules,
        {
            "_copilot_modules": fake_pkg,
            "_copilot_modules.commentfetch": fake_commentfetch,
        },
    ):
        spec.loader.exec_module(module)
    return module


cif = _load_module()


def _make_fetcher(
    check_results=None,
    full_result=None,
    exec_time=1.25,
):
    fetcher = mock.Mock()
    if check_results is not None:
        fetcher.check_for_new_comments.side_effect = check_results
    if full_result is not None:
        if isinstance(full_result, Exception):
            fetcher.execute.side_effect = full_result
        else:
            fetcher.execute.return_value = full_result
    fetcher.get_execution_time.return_value = exec_time
    return fetcher


class TestIncrementalFetch(unittest.TestCase):
    def _run_fetch(self, pr_number, fetcher):
        buf = io.StringIO()
        with mock.patch.object(cif, "CommentFetch", return_value=fetcher) as cls_mock:
            with redirect_stdout(buf):
                cif.test_incremental_fetch(pr_number)
        return cls_mock, buf.getvalue()

    def test_no_new_comments_early_exit_path(self):
        fetcher = _make_fetcher(
            check_results=[
                {"has_new_comments": False, "new_count": 0, "checked_at": "2026-12-28T00:00:00Z"},
                {"has_new_comments": False, "new_count": 0},
                {"new_count": 0},
            ],
            full_result={"data": {"metadata": {"total": 4, "unresponded_count": 1}}},
            exec_time=2.345,
        )
        cls_mock, out = self._run_fetch("42", fetcher)

        cls_mock.assert_called_once_with("42")
        self.assertEqual(fetcher.check_for_new_comments.call_count, 3)
        self.assertIn("PR Number: 42", out)
        self.assertIn("Has new comments: False", out)
        self.assertIn("Checked at: 2026-12-28T00:00:00Z", out)
        self.assertIn("Would skip fetch (cache fresh - early exit!)", out)
        self.assertIn("Skipped full fetch entirely", out)
        self.assertIn("Total comments: 4", out)
        self.assertIn("Unresponded: 1", out)
        self.assertIn("Execution time: 2.35s", out)

    def test_new_comments_detected_triggers_refresh_path(self):
        fetcher = _make_fetcher(
            check_results=[
                {"has_new_comments": True, "new_count": 3, "checked_at": "2026-12-28T01:00:00Z"},
                {"has_new_comments": True, "new_count": 2},
                {"new_count": 1},
            ],
            full_result={"data": {"metadata": {"total": 10, "unresponded_count": 5}}},
            exec_time=0.5,
        )
        _, out = self._run_fetch("100", fetcher)

        self.assertIn("New comment count: 3", out)
        self.assertIn("Would trigger full fetch (cache stale)", out)
        self.assertIn("Cache needs refresh (new comments detected)", out)
        self.assertIn("Total comments: 10", out)
        self.assertIn("Unresponded: 5", out)
        self.assertIn("Execution time: 0.50s", out)

    def test_handles_exceptions_in_all_four_steps(self):
        fetcher = _make_fetcher(
            check_results=[
                RuntimeError("boom-1"),
                RuntimeError("boom-2"),
                RuntimeError("boom-3"),
            ],
            full_result=RuntimeError("boom-4"),
        )
        _, out = self._run_fetch("7", fetcher)

        for idx in range(1, 5):
            self.assertIn(f"Error: boom-{idx}", out)
        self.assertIn("Test Summary", out)

    def test_passes_iso_timestamps_to_check_for_new_comments(self):
        fetcher = _make_fetcher(
            check_results=[
                {"has_new_comments": False, "new_count": 0, "checked_at": "now"},
                {"has_new_comments": False, "new_count": 0},
                {"new_count": 0},
            ],
            full_result={"data": {"metadata": {"total": 0, "unresponded_count": 0}}},
        )
        self._run_fetch("12", fetcher)

        since_args = [call.args[0] for call in fetcher.check_for_new_comments.call_args_list]
        self.assertEqual(len(since_args), 3)
        for ts in since_args:
            self.assertIsInstance(ts, str)
            self.assertIn("T", ts)
            self.assertTrue(ts.endswith("+00:00"))

    def test_partial_failure_does_not_abort_remaining_steps(self):
        fetcher = _make_fetcher(
            check_results=[
                RuntimeError("first-failed"),
                {"has_new_comments": False, "new_count": 0},
                {"new_count": 2},
            ],
            full_result={"data": {"metadata": {"total": 2, "unresponded_count": 0}}},
        )
        _, out = self._run_fetch("99", fetcher)

        self.assertIn("Error: first-failed", out)
        self.assertIn("Would skip fetch (cache fresh - early exit!)", out)
        self.assertIn("Cache needs refresh (new comments detected)", out)
        self.assertIn("Total comments: 2", out)

    def test_missing_metadata_key_in_full_fetch_is_caught(self):
        fetcher = _make_fetcher(
            check_results=[
                {"has_new_comments": False, "new_count": 0, "checked_at": "ts"},
                {"has_new_comments": False, "new_count": 0},
                {"new_count": 0},
            ],
            full_result={"data": {}},
        )
        _, out = self._run_fetch("55", fetcher)

        self.assertIn("Error: 'metadata'", out)


class TestMainCLI(unittest.TestCase):
    def test_main_uses_default_pr_number(self):
        with mock.patch.object(sys, "argv", ["check_incremental_fetch.py"]):
            with mock.patch.object(cif, "test_incremental_fetch") as mock_fn:
                cif.main()
        mock_fn.assert_called_once_with("3781")

    def test_main_uses_provided_pr_number(self):
        with mock.patch.object(sys, "argv", ["check_incremental_fetch.py", "1234"]):
            with mock.patch.object(cif, "test_incremental_fetch") as mock_fn:
                cif.main()
        mock_fn.assert_called_once_with("1234")

    def test_main_handles_keyboard_interrupt(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["check_incremental_fetch.py", "1"]):
            with mock.patch.object(cif, "test_incremental_fetch", side_effect=KeyboardInterrupt):
                with redirect_stdout(buf):
                    with self.assertRaises(SystemExit) as ctx:
                        cif.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("Test interrupted by user", buf.getvalue())

    def test_main_handles_unexpected_exception(self):
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["check_incremental_fetch.py", "1"]):
            with mock.patch.object(cif, "test_incremental_fetch", side_effect=ValueError("fatal")):
                with redirect_stdout(buf):
                    with mock.patch("traceback.print_exc") as mock_tb:
                        with self.assertRaises(SystemExit) as ctx:
                            cif.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("Test failed: fatal", buf.getvalue())
        mock_tb.assert_called_once()


if __name__ == "__main__":
    unittest.main()
