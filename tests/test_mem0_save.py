#!/usr/bin/env python3
"""Offline unit tests for .claude/hooks/mem0_save.py."""
from __future__ import annotations

import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / ".claude" / "hooks"
MODULE_PATH = HOOKS_DIR / "mem0_save.py"


def _load_mem0_save():
    hooks_str = str(HOOKS_DIR)
    if hooks_str not in sys.path:
        sys.path.insert(0, hooks_str)
    spec = importlib.util.spec_from_file_location("mem0_save", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mem0_save = _load_mem0_save()


class TestProjectMemoryDir(unittest.TestCase):
    def test_none_or_empty_returns_none(self) -> None:
        self.assertIsNone(mem0_save._project_memory_dir(None))
        self.assertIsNone(mem0_save._project_memory_dir(""))

    def test_standard_transcript_path(self) -> None:
        path = "/home/user/.claude/projects/-tmp-myrepo/sessions/abc123.jsonl"
        expected = pathlib.Path("/home/user/.claude/projects/-tmp-myrepo/memory")
        self.assertEqual(mem0_save._project_memory_dir(path), expected)

    def test_deeply_nested_transcript_path(self) -> None:
        path = "/a/projects/slug-dir/sub/nested/dir/session.jsonl"
        expected = pathlib.Path("/a/projects/slug-dir/memory")
        self.assertEqual(mem0_save._project_memory_dir(path), expected)

    def test_path_without_projects_parent_returns_none(self) -> None:
        self.assertIsNone(mem0_save._project_memory_dir("/tmp/sessions/abc.jsonl"))


class TestAppendToMarkdown(unittest.TestCase):
    def test_creates_directory_and_appends_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem_dir = pathlib.Path(tmp) / "nested" / "memory"
            mem0_save._append_to_markdown(mem_dir, ["fact one", "fact two"])
            mem0_save._append_to_markdown(mem_dir, ["fact three"])

            md_path = mem_dir / "mem0_extractions.md"
            self.assertTrue(md_path.exists())
            content = md_path.read_text(encoding="utf-8")
            self.assertIn("- fact one\n- fact two", content)
            self.assertIn("- fact three", content)
            self.assertEqual(content.count("## "), 2)
            self.assertIn(" UTC", content)


class TestMainGuardsAndDualWrite(unittest.TestCase):
    def _run_main(
        self,
        raw_stdin: str,
        *,
        hooks_enabled: bool | Exception = True,
        fake_memory_cls=None,
    ) -> tuple[int, str]:
        stderr_buf = io.StringIO()
        modules_patch = {}
        if fake_memory_cls is not None:
            fake_mem0 = types.ModuleType("mem0")
            fake_mem0.Memory = fake_memory_cls
            modules_patch["mem0"] = fake_mem0

        enabled_patch = (
            mock.patch.object(mem0_save, "mem0_hooks_enabled", side_effect=hooks_enabled)
            if isinstance(hooks_enabled, Exception)
            else mock.patch.object(mem0_save, "mem0_hooks_enabled", return_value=hooks_enabled)
        )

        with (
            mock.patch.object(sys, "stdin", io.StringIO(raw_stdin)),
            mock.patch.object(sys, "stderr", stderr_buf),
            mock.patch.dict(sys.modules, modules_patch),
            enabled_patch,
        ):
            with self.assertRaises(SystemExit) as ctx:
                mem0_save.main()
        return int(ctx.exception.code), stderr_buf.getvalue()

    def test_invalid_json_exits_zero(self) -> None:
        code, _ = self._run_main("{not valid json")
        self.assertEqual(code, 0)

    def test_stop_hook_active_skips(self) -> None:
        fake_mem = mock.MagicMock()
        payload = json.dumps({
            "stop_hook_active": True,
            "last_assistant_message": "A" * 150,
        })
        code, _ = self._run_main(payload, fake_memory_cls=fake_mem)
        self.assertEqual(code, 0)
        fake_mem.from_config.assert_not_called()

    def test_hooks_disabled_skips(self) -> None:
        fake_mem = mock.MagicMock()
        payload = json.dumps({"last_assistant_message": "Sentence one. Sentence two. " * 10})
        code, _ = self._run_main(payload, hooks_enabled=False, fake_memory_cls=fake_mem)
        self.assertEqual(code, 0)
        fake_mem.from_config.assert_not_called()

    def test_hooks_enabled_error_fails_open(self) -> None:
        fake_mem = mock.MagicMock()
        payload = json.dumps({"last_assistant_message": "Sentence one. Sentence two. " * 10})
        code, stderr = self._run_main(
            payload,
            hooks_enabled=RuntimeError("boom"),
            fake_memory_cls=fake_mem,
        )
        self.assertEqual(code, 0)
        self.assertIn("mem0_hooks_enabled failed: boom", stderr)
        fake_mem.from_config.assert_not_called()

    def test_short_message_skips(self) -> None:
        fake_mem = mock.MagicMock()
        payload = json.dumps({"last_assistant_message": "Too short."})
        code, _ = self._run_main(payload, fake_memory_cls=fake_mem)
        self.assertEqual(code, 0)
        fake_mem.from_config.assert_not_called()

    def test_code_only_heuristic_skips(self) -> None:
        fake_mem = mock.MagicMock()
        code_block = "\n".join(f"line_{i} = {i}" for i in range(25))
        payload = json.dumps({"last_assistant_message": code_block})
        code, _ = self._run_main(payload, fake_memory_cls=fake_mem)
        self.assertEqual(code, 0)
        fake_mem.from_config.assert_not_called()

    def test_dual_write_dict_results_filters_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            transcript = f"{tmp}/projects/demo/sessions/s1.jsonl"
            instance = mock.MagicMock()
            instance.add.return_value = {
                "results": [
                    {"event": "ADD", "memory": "User prefers offline unittest."},
                    {"event": "UPDATE", "data": "Repo uses pytest and unittest."},
                    {"event": "DELETE", "memory": "Should be ignored."},
                    {"event": "ADD", "memory": ""},
                ]
            }
            fake_mem = mock.MagicMock()
            fake_mem.from_config.return_value = instance

            msg = "First sentence here. Second sentence here. " + ("Extra context. " * 8)
            payload = json.dumps({
                "last_assistant_message": msg,
                "transcript_path": transcript,
            })
            code, _ = self._run_main(payload, fake_memory_cls=fake_mem)
            self.assertEqual(code, 0)
            instance.add.assert_called_once_with(msg.strip(), user_id=mem0_save.USER_ID, infer=True)

            md_path = pathlib.Path(tmp) / "projects" / "demo" / "memory" / "mem0_extractions.md"
            self.assertTrue(md_path.exists())
            content = md_path.read_text(encoding="utf-8")
            self.assertIn("- User prefers offline unittest.", content)
            self.assertIn("- Repo uses pytest and unittest.", content)
            self.assertNotIn("Should be ignored.", content)

    def test_dual_write_list_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            transcript = f"{tmp}/projects/demo/sessions/s2.jsonl"
            instance = mock.MagicMock()
            instance.add.return_value = [
                {"event": "ADD", "memory": "List-shaped fact."},
                {"event": "NONE", "memory": "Ignored none event."},
            ]
            fake_mem = mock.MagicMock()
            fake_mem.from_config.return_value = instance

            msg = "First sentence here. Second sentence here. " + ("More details. " * 8)
            payload = json.dumps({
                "last_assistant_message": msg,
                "transcript_path": transcript,
            })
            code, _ = self._run_main(payload, fake_memory_cls=fake_mem)
            self.assertEqual(code, 0)
            md_path = pathlib.Path(tmp) / "projects" / "demo" / "memory" / "mem0_extractions.md"
            content = md_path.read_text(encoding="utf-8")
            self.assertIn("- List-shaped fact.", content)
            self.assertNotIn("Ignored none event.", content)

    def test_mem0_exception_fails_open(self) -> None:
        fake_mem = mock.MagicMock()
        fake_mem.from_config.side_effect = RuntimeError("qdrant unavailable")
        msg = "First sentence here. Second sentence here. " + ("More details. " * 8)
        payload = json.dumps({"last_assistant_message": msg})
        code, _ = self._run_main(payload, fake_memory_cls=fake_mem)
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
