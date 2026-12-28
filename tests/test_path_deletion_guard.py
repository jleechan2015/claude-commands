"""Offline edge-case unit tests for .codex/hooks/path-deletion-guard.py."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HOOK_PATH = Path(__file__).resolve().parents[1] / ".codex" / "hooks" / "path-deletion-guard.py"
_SPEC = importlib.util.spec_from_file_location("path_deletion_guard", HOOK_PATH)
guard = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(guard)


def _assert_denied(tc: unittest.TestCase, decision: dict | None, substring: str = "") -> str:
    tc.assertIsInstance(decision, dict, "Expected deny dict, got None (allow)")
    out = decision.get("hookSpecificOutput", {})
    tc.assertEqual(out.get("hookEventName"), "PreToolUse")
    tc.assertEqual(out.get("permissionDecision"), "deny")
    reason = out.get("permissionDecisionReason", "")
    tc.assertTrue(reason, "Expected non-empty permissionDecisionReason")
    if substring:
        tc.assertIn(substring, reason)
    return reason


class PathDeletionGuardEvaluateTests(unittest.TestCase):
    def test_unwatched_tool_allowed(self):
        self.assertIsNone(guard.evaluate({"tool_name": "Read", "tool_input": {}}))
        self.assertIsNone(guard.evaluate({"tool_name": "Grep", "tool_input": None}))

    def test_fail_closed_on_missing_empty_or_non_dict_tool_input(self):
        bad_payloads = [
            {"tool_name": "Bash"},
            {"tool_name": "Bash", "tool_input": None},
            {"tool_name": "Bash", "tool_input": ""},
            {"tool_name": "Bash", "tool_input": {"command": ""}},
            {"tool_name": "Bash", "tool_input": [1, 2, 3]},
            {"tool_name": "shell", "tool_input": 42},
            {"tool_name": "exec_command", "tool_input": True},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                decision = guard.evaluate(payload)
                _assert_denied(self, decision, "fail-closed")

    def test_allow_safe_deletion_under_tmp_and_deny_outside(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            safe = f"{tmpdir}/artifact"
            self.assertIsNone(
                guard.evaluate({"tool_name": "Bash", "tool_input": {"command": f"rm -rf {safe}"}})
            )

        decision = guard.evaluate(
            {"tool_name": "Bash", "tool_input": {"command": "rm -rf /etc/important_dir"}}
        )
        _assert_denied(self, decision, "/etc/important_dir")

    def test_prefix_confusion_tmp_evil_denied(self):
        decision = guard.evaluate(
            {"tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp_evil/data"}}
        )
        _assert_denied(self, decision, "/tmp_evil/data")

    def test_mixed_targets_deny_entire_command(self):
        decision = guard.evaluate(
            {"tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/ok_dir /var/data/keep"}}
        )
        _assert_denied(self, decision, "/var/data/keep")

    def test_symlink_escaping_allowlist_denied(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
            link = Path(tmpdir) / "escape"
            link.symlink_to("/etc/hosts")
            decision = guard.evaluate(
                {"tool_name": "Bash", "tool_input": {"command": f"rm -f {link}"}}
            )
            _assert_denied(self, decision, "/etc/hosts")

    def test_relative_paths_honor_root_and_nested_cwd(self):
        # Claude-style top-level working_dir inside /tmp -> allow
        self.assertIsNone(
            guard.evaluate({
                "tool_name": "Bash",
                "working_dir": "/tmp/work",
                "tool_input": {"command": "rm -rf build/cache"},
            })
        )
        # Codex-style nested tool_input.cwd outside /tmp -> deny
        decision = guard.evaluate({
            "tool_name": "exec_command",
            "tool_input": {"cmd": "rm -rf build/cache", "cwd": "/opt/app"},
        })
        _assert_denied(self, decision, "/opt/app/build/cache")

    def test_cwd_targeting_git_commands_check_cwd(self):
        for cmd in ("git clean -fdx", "git clean -f", "git reset --hard"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(
                    guard.evaluate({
                        "tool_name": "Bash",
                        "working_dir": "/tmp/scratch_repo",
                        "tool_input": {"command": cmd},
                    })
                )
                decision = guard.evaluate({
                    "tool_name": "Bash",
                    "working_dir": "/opt/prod_repo",
                    "tool_input": {"command": cmd},
                })
                _assert_denied(self, decision, "/opt/prod_repo")

    def test_env_allow_roots_and_tmpdir_honored(self):
        with patch.dict(
            os.environ,
            {
                "TMPDIR": "/custom_tmp_root",
                "PATH_DELETION_GUARD_ALLOW": "relative_ignored : /opt/disposable : ",
            },
            clear=False,
        ):
            roots = guard._allow_roots()
            self.assertIn("/custom_tmp_root", roots)
            self.assertIn("/opt/disposable", roots)
            self.assertNotIn("relative_ignored", roots)

            self.assertIsNone(
                guard.evaluate({
                    "tool_name": "Bash",
                    "tool_input": {"command": "rm -rf /opt/disposable/item"},
                })
            )
            self.assertIsNone(
                guard.evaluate({
                    "tool_name": "Bash",
                    "tool_input": {"command": "rm -rf /custom_tmp_root/item"},
                })
            )

    def test_non_destructive_shell_command_allowed(self):
        self.assertIsNone(
            guard.evaluate({"tool_name": "Bash", "tool_input": {"command": "ls -la /etc"}})
        )

    def test_disk_level_and_sql_destructive_patterns_classified(self):
        for cmd, expected in (
            ("mkfs.ext4 /dev/sda1", "mkfs"),
            ("dd if=/dev/zero of=/dev/sda", "dd to disk"),
            ("psql -c 'DROP TABLE users;'", "DROP TABLE"),
            ("shutil.rmtree('/etc/foo')", "shutil.rmtree"),
        ):
            with self.subTest(cmd=cmd):
                hit = guard._classify(cmd)
                self.assertIsNotNone(hit)
                self.assertEqual(hit[0], expected)

    def test_edit_and_write_not_classified_as_shell_deletions(self):
        for tool in ("Edit", "Write"):
            with self.subTest(tool=tool):
                self.assertIsNone(
                    guard.evaluate({
                        "tool_name": tool,
                        "tool_input": {
                            "file_path": "/opt/docs/notes.md",
                            "content": "Example: rm -rf /etc/foo",
                        },
                    })
                )

    def test_apply_patch_only_checks_delete_file_targets(self):
        update_only = "*** Begin Patch\n*** Update File: /opt/app/main.py\n*** End Patch\n"
        self.assertIsNone(
            guard.evaluate({"tool_name": "apply_patch", "tool_input": {"patch": update_only}})
        )

        delete_tmp = "*** Begin Patch\n*** Delete File: /tmp/old_file.txt\n*** End Patch\n"
        self.assertIsNone(
            guard.evaluate({"tool_name": "apply_patch", "tool_input": {"patch": delete_tmp}})
        )

        delete_outside = "*** Begin Patch\n*** Delete File: /opt/app/secret.txt\n*** End Patch\n"
        decision = guard.evaluate(
            {"tool_name": "apply_patch", "tool_input": {"patch": delete_outside}}
        )
        _assert_denied(self, decision, "/opt/app/secret.txt")

    def test_delete_tool_target_resolution(self):
        # No resolvable target -> fail-closed deny
        decision = guard.evaluate({"tool_name": "Delete", "tool_input": {"note": "missing path"}})
        _assert_denied(self, decision, "cannot resolve Delete target")

        # Structured files list with dict and string entries
        decision = guard.evaluate({
            "tool_name": "mcp__filesystem__delete",
            "tool_input": {"files": [{"path": "/tmp/a"}, "/opt/b"]},
        })
        _assert_denied(self, decision, "/opt/b")

        self.assertIsNone(
            guard.evaluate({
                "tool_name": "Delete",
                "tool_input": {"file_path": "/tmp/safe_delete.txt"},
            })
        )


class PathDeletionGuardMainTests(unittest.TestCase):
    def _run_main(self, raw_stdin: str, log_dir: str) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.dict(os.environ, {"CODEX_PATH_GUARD_LOG_DIR": log_dir}, clear=False), \
             patch("sys.stdin", io.StringIO(raw_stdin)), \
             contextlib.redirect_stdout(stdout), \
             contextlib.redirect_stderr(stderr):
            code = guard.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_empty_stdin_allows_exit_zero(self):
        with tempfile.TemporaryDirectory() as log_dir:
            code, out, err = self._run_main("   \n", log_dir)
            self.assertEqual(code, 0)
            self.assertEqual(out, "")
            self.assertEqual(err, "")
            self.assertFalse((Path(log_dir) / "path-deletion-guard.log").exists())

    def test_malformed_and_non_object_json_fail_closed_exit_two(self):
        with tempfile.TemporaryDirectory() as log_dir:
            for raw, expected in (
                ("{bad json", "malformed JSON"),
                ("[]", "not a JSON object"),
                ('"hello"', "not a JSON object"),
            ):
                with self.subTest(raw=raw):
                    code, out, _ = self._run_main(raw, log_dir)
                    self.assertEqual(code, 2)
                    _assert_denied(self, json.loads(out), expected)

    def test_unreadable_stdin_fails_closed(self):
        stdout = io.StringIO()
        with patch("sys.stdin") as mock_stdin, contextlib.redirect_stdout(stdout):
            mock_stdin.read.side_effect = OSError("boom")
            code = guard.main()
        self.assertEqual(code, 2)
        _assert_denied(self, json.loads(stdout.getvalue()), "cannot read stdin")

    def test_deny_writes_stderr_and_sanitized_audit_log(self):
        with tempfile.TemporaryDirectory() as log_dir:
            payload = {
                "tool_name": "Bash",
                "tool_input": {"command": "rm -rf /etc/nope\necho done"},
            }
            code, out, err = self._run_main(json.dumps(payload), log_dir)
            self.assertEqual(code, 2)
            _assert_denied(self, json.loads(out), "/etc/nope")
            self.assertIn("/etc/nope", err)

            log_file = Path(log_dir) / "path-deletion-guard.log"
            self.assertTrue(log_file.exists())
            lines = log_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn("tool=Bash", lines[0])
            self.assertIn(r"\n", lines[0])

    def test_allow_exits_zero_with_no_stdout_or_audit_log(self):
        with tempfile.TemporaryDirectory() as log_dir:
            payload = {"tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/ok_target"}}
            code, out, err = self._run_main(json.dumps(payload), log_dir)
            self.assertEqual(code, 0)
            self.assertEqual(out, "")
            self.assertEqual(err, "")
            self.assertFalse((Path(log_dir) / "path-deletion-guard.log").exists())


if __name__ == "__main__":
    unittest.main()
