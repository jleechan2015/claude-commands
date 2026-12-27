"""Offline unit tests for .codex/hooks/path-deletion-guard.py."""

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

MODULE_PATH = (
    Path(__file__).resolve().parent.parent / ".codex" / "hooks" / "path-deletion-guard.py"
)


def _load_guard_module():
    spec = importlib.util.spec_from_file_location("path_deletion_guard", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load_guard_module()


class TestPathDeletionGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmpdir.name).resolve()
        self.allowed_dir = self.tmp_root / "allowed"
        self.allowed_dir.mkdir()
        self.outside_dir = self.tmp_root / "outside"
        self.outside_dir.mkdir()
        self.log_dir = self.tmp_root / "logs"

        # Isolate tests from host /tmp being in DEFAULT_ALLOW_ROOTS.
        self._roots_patch = mock.patch.object(guard, "DEFAULT_ALLOW_ROOTS", ())
        self._roots_patch.start()

    def tearDown(self) -> None:
        self._roots_patch.stop()
        self._tmpdir.cleanup()

    def _env(self, extra_allow: str = "") -> dict[str, str]:
        return {
            "HOME": str(self.outside_dir / "fakehome"),
            "TMPDIR": str(self.allowed_dir),
            "PATH_DELETION_GUARD_ALLOW": extra_allow,
            "CODEX_PATH_GUARD_LOG_DIR": str(self.log_dir),
        }

    def test_unwatched_tool_allows(self) -> None:
        self.assertIsNone(guard.evaluate({"tool_name": "Read", "tool_input": {}}))
        self.assertIsNone(guard.evaluate({"name": "Grep", "tool_input": "rm -rf /etc"}))

    def test_watched_tool_empty_or_unreadable_input_fails_closed(self) -> None:
        for bad_input in (None, {}, "", [], [1, 2], 42, True):
            with self.subTest(tool_input=bad_input):
                decision = guard.evaluate({"tool_name": "Bash", "tool_input": bad_input})
                self.assertIsNotNone(decision)
                out = decision["hookSpecificOutput"]
                self.assertEqual(out["hookEventName"], "PreToolUse")
                self.assertEqual(out["permissionDecision"], "deny")
                self.assertIn("fail-closed", out["permissionDecisionReason"])

    def test_is_under_allowed_prefix_boundaries(self) -> None:
        roots = ("/tmp", "/var/folders")
        self.assertTrue(guard._is_under_allowed("/tmp", roots))
        self.assertTrue(guard._is_under_allowed("/tmp/", roots))
        self.assertTrue(guard._is_under_allowed("/tmp/sub/file.txt", roots))
        self.assertFalse(guard._is_under_allowed("/tmp2/file.txt", roots))
        self.assertFalse(guard._is_under_allowed("", roots))
        self.assertFalse(guard._is_under_allowed("/etc/passwd", roots))

    def test_shell_rm_inside_and_outside_allowlist(self) -> None:
        with mock.patch.dict(os.environ, self._env(), clear=False):
            safe_target = self.allowed_dir / "scratch"
            self.assertIsNone(
                guard.evaluate(
                    {"tool_name": "Bash", "tool_input": {"command": f"rm -rf {safe_target}"}}
                )
            )

            bad_target = self.outside_dir / "keep"
            decision = guard.evaluate(
                {"tool_name": "Bash", "tool_input": {"command": f"rm -rf {bad_target}"}}
            )
            self.assertIsNotNone(decision)
            self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertIn(str(bad_target), decision["hookSpecificOutput"]["permissionDecisionReason"])

    def test_mixed_targets_denies_and_truncates_reason(self) -> None:
        with mock.patch.dict(os.environ, self._env(), clear=False):
            targets = [str(self.outside_dir / f"d{i}") for i in range(4)]
            cmd = f"rm -rf {self.allowed_dir / 'ok'} " + " ".join(targets)
            decision = guard.evaluate({"tool_name": "shell", "tool_input": {"cmd": cmd}})
            self.assertIsNotNone(decision)
            reason = decision["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertIn("…", reason)
            self.assertIn(targets[0], reason)
            self.assertNotIn(targets[3], reason)

    def test_symlink_escape_is_blocked(self) -> None:
        escape_link = self.allowed_dir / "escape_link"
        escape_link.symlink_to(self.outside_dir)
        with mock.patch.dict(os.environ, self._env(), clear=False):
            decision = guard.evaluate(
                {
                    "tool_name": "exec_command",
                    "tool_input": {"shell_command": f"rm -rf {escape_link}/secret.txt"},
                }
            )
            self.assertIsNotNone(decision)
            self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertIn(
                str(self.outside_dir / "secret.txt"),
                decision["hookSpecificOutput"]["permissionDecisionReason"],
            )

    def test_relative_paths_use_root_and_nested_cwd(self) -> None:
        with mock.patch.dict(os.environ, self._env(), clear=False):
            # Nested tool_input.cwd inside allowed dir
            self.assertIsNone(
                guard.evaluate(
                    {
                        "tool_name": "Bash",
                        "tool_input": {"command": "rm -rf sub/dir", "cwd": str(self.allowed_dir)},
                    }
                )
            )
            # Root working_dir outside allowed dir
            decision = guard.evaluate(
                {
                    "tool_name": "Bash",
                    "working_dir": str(self.outside_dir),
                    "tool_input": {"command": "rm -rf sub/dir"},
                }
            )
            self.assertIsNotNone(decision)
            self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_cwd_targeting_git_commands(self) -> None:
        with mock.patch.dict(os.environ, self._env(), clear=False):
            for cmd in ("git clean -fdx", "git reset --hard HEAD"):
                with self.subTest(cmd=cmd):
                    self.assertIsNone(
                        guard.evaluate(
                            {
                                "tool_name": "Bash",
                                "working_dir": str(self.allowed_dir),
                                "tool_input": {"command": cmd},
                            }
                        )
                    )
                    decision = guard.evaluate(
                        {
                            "tool_name": "Bash",
                            "working_dir": str(self.outside_dir),
                            "tool_input": {"command": cmd},
                        }
                    )
                    self.assertIsNotNone(decision)
                    self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_apply_patch_only_checks_delete_file_headers(self) -> None:
        with mock.patch.dict(os.environ, self._env(), clear=False):
            benign_patch = (
                "*** Begin Patch\n"
                "*** Update File: src/app.py\n"
                "@@\n"
                "+# note: rm -rf /etc/passwd\n"
                "*** End Patch\n"
            )
            self.assertIsNone(
                guard.evaluate(
                    {"tool_name": "apply_patch", "tool_input": {"patch": benign_patch}}
                )
            )

            allowed_delete = (
                "*** Begin Patch\n"
                f"*** Delete File: {self.allowed_dir / 'temp.py'}\n"
                "*** End Patch\n"
            )
            self.assertIsNone(
                guard.evaluate(
                    {"tool_name": "apply_patch", "tool_input": {"patch": allowed_delete}}
                )
            )

            blocked_delete = (
                "*** Begin Patch\n"
                f"*** Delete File: {self.outside_dir / 'important.py'}\n"
                "*** End Patch\n"
            )
            decision = guard.evaluate(
                {"tool_name": "apply_patch", "tool_input": {"command": blocked_delete}}
            )
            self.assertIsNotNone(decision)
            self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_delete_tool_target_resolution_and_file_lists(self) -> None:
        with mock.patch.dict(os.environ, self._env(), clear=False):
            # Missing resolvable target denies
            missing = guard.evaluate({"tool_name": "Delete", "tool_input": {"reason": "cleanup"}})
            self.assertIsNotNone(missing)
            self.assertIn(
                "cannot resolve Delete target",
                missing["hookSpecificOutput"]["permissionDecisionReason"],
            )

            # Mixed files list (dict + str)
            decision = guard.evaluate(
                {
                    "tool_name": "mcp__filesystem__delete",
                    "tool_input": {
                        "files": [
                            {"path": str(self.allowed_dir / "a.txt")},
                            str(self.outside_dir / "b.txt"),
                        ]
                    },
                }
            )
            self.assertIsNotNone(decision)
            self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")

            # All inside allowlist
            self.assertIsNone(
                guard.evaluate(
                    {
                        "tool_name": "Delete",
                        "tool_input": {"file_path": str(self.allowed_dir / "ok.txt")},
                    }
                )
            )

    def test_edit_and_write_ignore_deletion_keywords_in_content(self) -> None:
        with mock.patch.dict(os.environ, self._env(), clear=False):
            for tool in ("Edit", "Write"):
                with self.subTest(tool=tool):
                    self.assertIsNone(
                        guard.evaluate(
                            {
                                "tool_name": tool,
                                "tool_input": {
                                    "file_path": str(self.outside_dir / "doc.md"),
                                    "content": "Example: rm -rf /etc/important\nDROP TABLE users;",
                                },
                            }
                        )
                    )

    def test_extra_allow_env_honors_only_absolute_paths(self) -> None:
        extra = self.tmp_root / "extra_scratch"
        extra.mkdir()
        env = self._env(extra_allow=f"relative/ignored: {extra} ")
        with mock.patch.dict(os.environ, env, clear=False):
            roots = guard._allow_roots()
            self.assertIn(str(extra), roots)
            self.assertNotIn("relative/ignored", roots)
            self.assertIsNone(
                guard.evaluate(
                    {"tool_name": "Bash", "tool_input": {"command": f"rm -rf {extra / 'tmp'}"}}
                )
            )

    def test_main_cli_empty_and_malformed_and_non_dict_stdin(self) -> None:
        cases = [
            ("", 0, False),
            ("{not json", 2, True),
            ('["list", "payload"]', 2, True),
        ]
        for raw, expected_rc, expect_deny in cases:
            with self.subTest(raw=raw):
                stdout, stderr = io.StringIO(), io.StringIO()
                with (
                    mock.patch.object(sys, "stdin", io.StringIO(raw)),
                    mock.patch.object(sys, "stdout", stdout),
                    mock.patch.object(sys, "stderr", stderr),
                ):
                    rc = guard.main()
                self.assertEqual(rc, expected_rc)
                if expect_deny:
                    parsed = json.loads(stdout.getvalue())
                    self.assertEqual(
                        parsed["hookSpecificOutput"]["permissionDecision"], "deny"
                    )
                else:
                    self.assertEqual(stdout.getvalue(), "")

    def test_main_cli_deny_writes_audit_log_and_stderr(self) -> None:
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": f"rm -rf {self.outside_dir / 'data'}"},
        }
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, self._env(), clear=False),
            mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))),
            mock.patch.object(sys, "stdout", stdout),
            mock.patch.object(sys, "stderr", stderr),
        ):
            rc = guard.main()

        self.assertEqual(rc, 2)
        parsed = json.loads(stdout.getvalue())
        self.assertEqual(parsed["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("Blocked rm -rf", stderr.getvalue())
        log_file = self.log_dir / "path-deletion-guard.log"
        self.assertTrue(log_file.exists())
        log_text = log_file.read_text(encoding="utf-8")
        self.assertIn("tool=Bash", log_text)
        self.assertIn("rm -rf", log_text)


if __name__ == "__main__":
    unittest.main()
