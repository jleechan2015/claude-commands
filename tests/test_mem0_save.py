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

HOOK_PATH = pathlib.Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "mem0_save.py"


def _load_mem0_save(
    *,
    hooks_enabled: bool = True,
    hooks_enabled_error: Exception | None = None,
    mem0_config: dict | None = None,
    user_id: str = "test-user",
):
    """Load mem0_save.py with a stubbed mem0_config module."""
    stub_cfg = types.ModuleType("mem0_config")
    stub_cfg.MEM0_CONFIG = mem0_config if mem0_config is not None else {"vector_store": {}}
    stub_cfg.USER_ID = user_id

    if hooks_enabled_error is not None:
        def _fail():
            raise hooks_enabled_error
        stub_cfg.mem0_hooks_enabled = _fail
    else:
        stub_cfg.mem0_hooks_enabled = lambda: hooks_enabled

    spec = importlib.util.spec_from_file_location("mem0_save_under_test", HOOK_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"mem0_config": stub_cfg}):
        spec.loader.exec_module(module)
    return module


def _make_stub_mem0(add_return=None, from_config_error=None, add_error=None):
    """Build a stub mem0 module and return (module, mock_memory_cls, mock_instance)."""
    stub_mem0 = types.ModuleType("mem0")
    mock_instance = mock.MagicMock()
    if add_error is not None:
        mock_instance.add.side_effect = add_error
    else:
        mock_instance.add.return_value = add_return

    mock_memory_cls = mock.MagicMock()
    if from_config_error is not None:
        mock_memory_cls.from_config.side_effect = from_config_error
    else:
        mock_memory_cls.from_config.return_value = mock_instance

    stub_mem0.Memory = mock_memory_cls
    return stub_mem0, mock_memory_cls, mock_instance


def _valid_message(extra: str = "") -> str:
    base = (
        "We updated the deployment script to validate environment variables. "
        "It now exits early when required keys are missing. "
        "Unit tests cover all edge cases."
    )
    return f"{base}{extra}"


class TestProjectMemoryDir(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mem0_save()

    def test_standard_sessions_path(self) -> None:
        path = "/home/user/.claude/projects/-tmp-repo/sessions/abc123.jsonl"
        self.assertEqual(
            self.mod._project_memory_dir(path),
            pathlib.Path("/home/user/.claude/projects/-tmp-repo/memory"),
        )

    def test_nested_transcript_path(self) -> None:
        path = "/home/user/.claude/projects/my-proj/sessions/sub/deep/s.jsonl"
        self.assertEqual(
            self.mod._project_memory_dir(path),
            pathlib.Path("/home/user/.claude/projects/my-proj/memory"),
        )

    def test_none_and_empty_return_none(self) -> None:
        self.assertIsNone(self.mod._project_memory_dir(None))
        self.assertIsNone(self.mod._project_memory_dir(""))

    def test_path_without_projects_ancestor_returns_none(self) -> None:
        self.assertIsNone(self.mod._project_memory_dir("/tmp/random/sessions/s.jsonl"))


class TestAppendToMarkdown(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_mem0_save()

    def test_creates_dir_and_appends_multiple_batches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem_dir = pathlib.Path(tmp) / "nested" / "memory"
            self.mod._append_to_markdown(mem_dir, ["Fact one.", "Fact two."])
            self.mod._append_to_markdown(mem_dir, ["Fact three."])

            md_path = mem_dir / "mem0_extractions.md"
            self.assertTrue(md_path.exists())
            content = md_path.read_text(encoding="utf-8")
            self.assertEqual(content.count("## "), 2)
            self.assertIn("- Fact one.", content)
            self.assertIn("- Fact two.", content)
            self.assertIn("- Fact three.", content)
            self.assertIn("UTC", content)


class TestMainGuardsAndDualWrite(unittest.TestCase):
    def _run_main(self, module, stdin_text: str, stub_mem0=None):
        modules = {"mem0": stub_mem0} if stub_mem0 is not None else {}
        stderr_buf = io.StringIO()
        with (
            mock.patch.dict(sys.modules, modules),
            mock.patch.object(sys, "stdin", io.StringIO(stdin_text)),
            mock.patch.object(sys, "stderr", stderr_buf),
        ):
            with self.assertRaises(SystemExit) as ctx:
                module.main()
        return ctx.exception.code, stderr_buf.getvalue()

    def test_invalid_json_exits_zero_without_calling_mem0(self) -> None:
        mod = _load_mem0_save()
        stub_mem0, mock_cls, _ = _make_stub_mem0()
        code, _ = self._run_main(mod, "{not valid json", stub_mem0)
        self.assertEqual(code, 0)
        mock_cls.from_config.assert_not_called()

    def test_stop_hook_active_skips_extraction(self) -> None:
        mod = _load_mem0_save()
        stub_mem0, mock_cls, _ = _make_stub_mem0()
        payload = json.dumps({"stop_hook_active": True, "last_assistant_message": _valid_message()})
        code, _ = self._run_main(mod, payload, stub_mem0)
        self.assertEqual(code, 0)
        mock_cls.from_config.assert_not_called()

    def test_hooks_disabled_skips_extraction(self) -> None:
        mod = _load_mem0_save(hooks_enabled=False)
        stub_mem0, mock_cls, _ = _make_stub_mem0()
        payload = json.dumps({"last_assistant_message": _valid_message()})
        code, _ = self._run_main(mod, payload, stub_mem0)
        self.assertEqual(code, 0)
        mock_cls.from_config.assert_not_called()

    def test_hooks_enabled_exception_fails_open_and_logs_stderr(self) -> None:
        mod = _load_mem0_save(hooks_enabled_error=RuntimeError("gate boom"))
        stub_mem0, mock_cls, _ = _make_stub_mem0()
        payload = json.dumps({"last_assistant_message": _valid_message()})
        code, stderr = self._run_main(mod, payload, stub_mem0)
        self.assertEqual(code, 0)
        self.assertIn("gate boom", stderr)
        mock_cls.from_config.assert_not_called()

    def test_short_message_skips_extraction(self) -> None:
        mod = _load_mem0_save()
        stub_mem0, mock_cls, _ = _make_stub_mem0()
        payload = json.dumps({"last_assistant_message": "   " + "x" * 99 + "   "})
        code, _ = self._run_main(mod, payload, stub_mem0)
        self.assertEqual(code, 0)
        mock_cls.from_config.assert_not_called()

    def test_code_heavy_message_heuristic_skips_extraction(self) -> None:
        mod = _load_mem0_save()
        stub_mem0, mock_cls, _ = _make_stub_mem0()
        code_block = "\n".join(f"line_{i} = {i}" for i in range(25))
        payload = json.dumps({"last_assistant_message": code_block})
        code, _ = self._run_main(mod, payload, stub_mem0)
        self.assertEqual(code, 0)
        mock_cls.from_config.assert_not_called()

    def test_dict_results_dual_write_filters_add_and_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            transcript = pathlib.Path(tmp) / "projects" / "demo" / "sessions" / "s1.jsonl"
            cfg = {"vector_store": {"provider": "qdrant"}}
            mod = _load_mem0_save(mem0_config=cfg, user_id="u42")
            result = {
                "results": [
                    {"event": "ADD", "memory": "Prefers stdlib unittest."},
                    {"event": "UPDATE", "data": "Uses shallow clones in /tmp."},
                    {"event": "DELETE", "memory": "Should be ignored."},
                    {"event": "NOOP", "memory": "Also ignored."},
                    {"event": "ADD", "memory": ""},
                ]
            }
            stub_mem0, mock_cls, mock_inst = _make_stub_mem0(add_return=result)
            msg = _valid_message()
            payload = json.dumps({"last_assistant_message": msg, "transcript_path": str(transcript)})
            code, _ = self._run_main(mod, payload, stub_mem0)

            self.assertEqual(code, 0)
            mock_cls.from_config.assert_called_once_with(cfg)
            mock_inst.add.assert_called_once_with(msg, user_id="u42", infer=True)

            md_path = pathlib.Path(tmp) / "projects" / "demo" / "memory" / "mem0_extractions.md"
            text = md_path.read_text(encoding="utf-8")
            self.assertIn("- Prefers stdlib unittest.", text)
            self.assertIn("- Uses shallow clones in /tmp.", text)
            self.assertNotIn("Should be ignored.", text)
            self.assertNotIn("Also ignored.", text)

    def test_list_results_dual_write_supported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            transcript = pathlib.Path(tmp) / "projects" / "demo" / "sessions" / "s2.jsonl"
            mod = _load_mem0_save()
            result = [{"event": "ADD", "memory": "List response works."}]
            stub_mem0, _, _ = _make_stub_mem0(add_return=result)
            payload = json.dumps({"last_assistant_message": _valid_message(), "transcript_path": str(transcript)})
            code, _ = self._run_main(mod, payload, stub_mem0)

            self.assertEqual(code, 0)
            md_path = pathlib.Path(tmp) / "projects" / "demo" / "memory" / "mem0_extractions.md"
            self.assertIn("- List response works.", md_path.read_text(encoding="utf-8"))

    def test_empty_or_unrecognized_results_skip_markdown_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            transcript = pathlib.Path(tmp) / "projects" / "demo" / "sessions" / "s3.jsonl"
            mod = _load_mem0_save()
            stub_mem0, _, _ = _make_stub_mem0(add_return="unexpected-string")
            payload = json.dumps({"last_assistant_message": _valid_message(), "transcript_path": str(transcript)})
            code, _ = self._run_main(mod, payload, stub_mem0)

            self.assertEqual(code, 0)
            md_path = pathlib.Path(tmp) / "projects" / "demo" / "memory" / "mem0_extractions.md"
            self.assertFalse(md_path.exists())

    def test_no_memory_dir_still_calls_mem0_without_writing_file(self) -> None:
        mod = _load_mem0_save()
        stub_mem0, _, mock_inst = _make_stub_mem0(add_return=[{"event": "ADD", "memory": "Kept in qdrant only."}])
        msg = _valid_message()
        payload = json.dumps({"last_assistant_message": msg, "transcript_path": "/tmp/no-projects/s.jsonl"})
        code, _ = self._run_main(mod, payload, stub_mem0)
        self.assertEqual(code, 0)
        mock_inst.add.assert_called_once()

    def test_mem0_exception_swallowed_and_exits_zero(self) -> None:
        mod = _load_mem0_save()
        stub_mem0, _, _ = _make_stub_mem0(add_error=RuntimeError("qdrant unavailable"))
        payload = json.dumps({"last_assistant_message": _valid_message()})
        code, _ = self._run_main(mod, payload, stub_mem0)
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
