"""Offline stdlib unit tests for .claude/commands/cerebras/extract_conversation_context.py."""

import hashlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

MODULE_PATH = (
    Path(__file__).resolve().parent.parent
    / ".claude"
    / "commands"
    / "cerebras"
    / "extract_conversation_context.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("extract_conversation_context", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


ecc = _load_module()


class TestRedact(unittest.TestCase):
    def test_redacts_sk_api_key(self):
        key = "sk-" + "aB12" * 6
        result = ecc._redact(f"Using key {key} now")
        self.assertNotIn(key, result)
        self.assertIn("[REDACTED]", result)

    def test_leaves_short_sk_prefix_alone(self):
        text = "prefix sk-short12345 end"
        self.assertEqual(ecc._redact(text), text)

    def test_redacts_jwt_like_token(self):
        jwt = f"{'a' * 24}.{'b' * 6}.{'c' * 27}"
        result = ecc._redact(f"Authorization: {jwt}")
        self.assertNotIn(jwt, result)
        self.assertIn("[REDACTED]", result)

    def test_redacts_key_value_variants_case_insensitive(self):
        samples = [
            "api_key=supersecret123",
            "API-KEY: another_secret",
            "Api Key: thirdsecret",
            "TOKEN=tok_abc123",
            "secret: my_secret_val",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                result = ecc._redact(f"line {sample} end")
                self.assertIn("[REDACTED]", result)
                self.assertNotIn("secret", result.lower().replace("[redacted]", "")) if "secret" in sample.lower() and not sample.lower().startswith("secret:") else None

    def test_plain_text_unchanged(self):
        text = "Normal conversation about refactoring tests."
        self.assertEqual(ecc._redact(text), text)


class TestFilterMcpContamination(unittest.TestCase):
    def test_removes_mcp_patterns(self):
        raw = (
            "Hello\n"
            "[Used Bash tool]\n"
            "[Used mcp__github__list_issues]\n"
            "[Used custom_marker]\n"
            "Call mcp__server__action done\n"
            "[some mcp note]\n"
            "World"
        )
        filtered = ecc._filter_mcp_contamination(raw)
        self.assertIn("Hello", filtered)
        self.assertIn("World", filtered)
        self.assertNotIn("[Used", filtered)
        self.assertNotIn("mcp__", filtered)
        self.assertNotIn("some mcp note", filtered)

    def test_removes_meta_patterns(self):
        raw = (
            "Start\n"
            "🔍 Detected slash commands: /pr /fix\n"
            "🎯 Multi-Player Intelligence: full line\n"
            "Before 🎯 Multi-Player Intelligence: inline\n"
            "Keep this 🎯 Multi-Player Intelligence trailing\n"
            "📋 Automatically tell the user: do X\n"
            "End"
        )
        filtered = ecc._filter_mcp_contamination(raw)
        self.assertIn("Start", filtered)
        self.assertIn("End", filtered)
        self.assertNotIn("Detected slash commands", filtered)
        self.assertNotIn("Multi-Player Intelligence", filtered)
        self.assertNotIn("Automatically tell the user", filtered)

    def test_collapses_blank_lines_and_strips_edges(self):
        raw = "\n\n\nAlpha\n\n\n\nBeta\n  \n\nGamma\n\n"
        filtered = ecc._filter_mcp_contamination(raw)
        self.assertFalse(filtered.startswith("\n"))
        self.assertFalse(filtered.endswith("\n"))
        self.assertNotIn("\n\n\n", filtered)
        self.assertIn("Alpha", filtered)
        self.assertIn("Beta", filtered)
        self.assertIn("Gamma", filtered)

    def test_only_contamination_returns_empty(self):
        self.assertEqual(ecc._filter_mcp_contamination("[Used Read tool]\n[Used Write tool]"), "")


class TestHelpers(unittest.TestCase):
    def test_sanitize_path_includes_basename_and_sha256_prefix(self):
        path = "/tmp/some/project_dir"
        expected_hash = hashlib.sha256(path.encode("utf-8")).hexdigest()[:12]
        self.assertEqual(ecc._sanitize_path(path), f"project_dir-{expected_hash}")

    def test_sanitize_path_avoids_basename_collisions(self):
        self.assertNotEqual(ecc._sanitize_path("/a/app"), ecc._sanitize_path("/b/app"))

    def test_estimate_tokens(self):
        self.assertEqual(ecc.estimate_tokens(""), 0)
        self.assertEqual(ecc.estimate_tokens("abc"), 0)
        self.assertEqual(ecc.estimate_tokens("abcd"), 1)
        self.assertEqual(ecc.estimate_tokens("a" * 10), 2)

    def test_extract_content_text_formats(self):
        self.assertEqual(ecc._extract_content_text("hello"), "hello")
        self.assertEqual(ecc._extract_content_text(123), "123")
        self.assertEqual(ecc._extract_content_text({"raw": True}), "{'raw': True}")
        structured = [
            {"type": "text", "text": "first"},
            {"type": "tool_use", "name": "Read"},
            {"type": "tool_use"},
            {"type": "image", "source": "ignored"},
            "plain item",
        ]
        self.assertEqual(
            ecc._extract_content_text(structured),
            "first\n[Used Read tool]\n[Used unknown_tool tool]\nplain item",
        )

    def test_format_message_text_with_and_without_timestamp(self):
        with_ts = ecc._format_message_text(
            {"role": "user", "content": "hi", "timestamp": "2026-12-28T00:00:00Z"}
        )
        self.assertEqual(with_ts, "\n## User (2026-12-28T00:00:00Z)\nhi\n")
        without_ts = ecc._format_message_text({"role": "assistant", "content": "yo"})
        self.assertEqual(without_ts, "\n## Assistant\nyo\n")


class TestExtractConversationContext(unittest.TestCase):
    def _write_jsonl(self, path: Path, records):
        lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_missing_project_dir_returns_empty_and_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cwd = Path(tmp) / "my_unique_proj"
            home.mkdir()
            cwd.mkdir()
            stderr = io.StringIO()
            with mock.patch.object(Path, "home", return_value=home), mock.patch(
                "os.getcwd", return_value=str(cwd)
            ), redirect_stderr(stderr):
                result = ecc.extract_conversation_context()
            self.assertEqual(result, "")
            self.assertIn("No conversation history found", stderr.getvalue())

    def test_empty_project_dir_returns_empty_and_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cwd = Path(tmp) / "proj"
            cwd.mkdir(parents=True)
            project_dir = home / ".claude" / "projects" / ecc._sanitize_path(str(cwd))
            project_dir.mkdir(parents=True)
            stderr = io.StringIO()
            with mock.patch.object(Path, "home", return_value=home), mock.patch(
                "os.getcwd", return_value=str(cwd)
            ), redirect_stderr(stderr):
                result = ecc.extract_conversation_context()
            self.assertEqual(result, "")
            self.assertIn("No conversation files found", stderr.getvalue())

    def test_exact_match_filters_redacts_skips_bad_lines_and_sorts(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cwd = Path(tmp) / "proj"
            cwd.mkdir(parents=True)
            project_dir = home / ".claude" / "projects" / ecc._sanitize_path(str(cwd))
            project_dir.mkdir(parents=True)

            older = project_dir / "old.jsonl"
            latest = project_dir / "latest.jsonl"
            self._write_jsonl(older, [{"type": "user", "message": {"content": "old file msg"}}])
            secret_key = "sk-" + "Z9y8" * 6
            self._write_jsonl(
                latest,
                [
                    "{bad json",
                    {"type": "system", "message": {"content": "ignore system"}},
                    {"type": "user"},
                    {"type": "user", "message": {"content": "   "}},
                    {
                        "type": "user",
                        "message": {"content": [{"type": "tool_use", "name": "Bash"}]},
                        "timestamp": "2026-12-28T01:00:00Z",
                    },
                    {
                        "type": "assistant",
                        "message": {"content": f"Second reply {secret_key}"},
                        "timestamp": "2026-12-28T03:00:00Z",
                    },
                    {
                        "type": "user",
                        "message": {
                            "content": [
                                {"type": "text", "text": "First ask [Used Read tool]"},
                            ]
                        },
                        "timestamp": "2026-12-28T02:00:00Z",
                    },
                ],
            )
            os.utime(older, (1000, 1000))
            os.utime(latest, (2000, 2000))

            with mock.patch.object(Path, "home", return_value=home), mock.patch(
                "os.getcwd", return_value=str(cwd)
            ):
                result = ecc.extract_conversation_context()

            self.assertNotIn("old file msg", result)
            self.assertNotIn("ignore system", result)
            self.assertNotIn(secret_key, result)
            self.assertIn("[REDACTED]", result)
            self.assertNotIn("[Used Read tool]", result)
            self.assertIn("latest.jsonl", result)
            self.assertIn("*Estimated tokens:", result)
            # Chronological order: First ask (02:00) before Second reply (03:00)
            self.assertLess(result.index("First ask"), result.index("Second reply"))

    def test_fallback_glob_hyphenated_picks_most_recent_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cwd = Path(tmp) / "worktree_cereb"
            cwd.mkdir(parents=True)
            projects_dir = home / ".claude" / "projects"
            older_dir = projects_dir / "old-worktree-cereb"
            newer_dir = projects_dir / "new-worktree-cereb"
            older_dir.mkdir(parents=True)
            newer_dir.mkdir(parents=True)
            self._write_jsonl(
                older_dir / "a.jsonl",
                [{"type": "user", "message": {"content": "from older dir"}}],
            )
            self._write_jsonl(
                newer_dir / "b.jsonl",
                [{"type": "user", "message": {"content": "from newer dir"}}],
            )
            os.utime(older_dir, (1000, 1000))
            os.utime(newer_dir, (2000, 2000))

            with mock.patch.object(Path, "home", return_value=home), mock.patch(
                "os.getcwd", return_value=str(cwd)
            ):
                result = ecc.extract_conversation_context()

            self.assertIn("from newer dir", result)
            self.assertNotIn("from older dir", result)

    def test_max_tokens_keeps_only_most_recent_fitting_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cwd = Path(tmp) / "proj"
            cwd.mkdir(parents=True)
            project_dir = home / ".claude" / "projects" / ecc._sanitize_path(str(cwd))
            project_dir.mkdir(parents=True)
            self._write_jsonl(
                project_dir / "chat.jsonl",
                [
                    {
                        "type": "user",
                        "message": {"content": "OLD " + ("x" * 200)},
                        "timestamp": "2026-12-28T01:00:00Z",
                    },
                    {
                        "type": "assistant",
                        "message": {"content": "NEW short"},
                        "timestamp": "2026-12-28T02:00:00Z",
                    },
                ],
            )

            with mock.patch.object(Path, "home", return_value=home), mock.patch(
                "os.getcwd", return_value=str(cwd)
            ):
                # Header is ~22 tokens; NEW short message is ~12 tokens; OLD is ~58 tokens.
                result = ecc.extract_conversation_context(max_tokens=50)
                tiny_result = ecc.extract_conversation_context(max_tokens=5)

            self.assertIn("NEW short", result)
            self.assertNotIn("OLD ", result)
            self.assertEqual(tiny_result, "")

    def test_read_error_returns_empty_and_logs_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            cwd = Path(tmp) / "proj"
            cwd.mkdir(parents=True)
            project_dir = home / ".claude" / "projects" / ecc._sanitize_path(str(cwd))
            project_dir.mkdir(parents=True)
            (project_dir / "chat.jsonl").write_text("{}", encoding="utf-8")
            stderr = io.StringIO()
            with mock.patch.object(Path, "home", return_value=home), mock.patch(
                "os.getcwd", return_value=str(cwd)
            ), mock.patch("builtins.open", side_effect=OSError("disk read failed")), redirect_stderr(stderr):
                result = ecc.extract_conversation_context()
            self.assertEqual(result, "")
            self.assertIn("Error extracting conversation context", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
