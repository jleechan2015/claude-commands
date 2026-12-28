"""Offline stdlib unit tests for .claude/commands/list.py."""

import importlib.util
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parent.parent / ".claude" / "commands" / "list.py"


def _load_list_module():
    spec = importlib.util.spec_from_file_location("claude_list_command", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


list_mod = _load_list_module()


class TestReadCommandInfo(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def _write(self, name: str, content: str, encoding: str = "utf-8") -> str:
        path = self.tmpdir / name
        path.write_text(content, encoding=encoding)
        return str(path)

    def test_extracts_title_and_purpose(self):
        path = self._write(
            "deploy.md",
            "# Deploy Command\n\n**Purpose**: Ship builds safely\n",
        )
        self.assertEqual(
            list_mod.read_command_info(path),
            ("Deploy Command", "Ship builds safely"),
        )

    def test_strips_whitespace_around_title_and_purpose(self):
        path = self._write(
            "spaced.md",
            "#   Spaced Title   \n**Purpose**:   Lots of spaces   \n",
        )
        self.assertEqual(
            list_mod.read_command_info(path),
            ("Spaced Title", "Lots of spaces"),
        )

    def test_uses_first_h1_title_and_ignores_subheadings(self):
        path = self._write(
            "headings.md",
            "## Subheading Before\n# First Title\n# Second Title\n**Purpose**: Real purpose\n",
        )
        self.assertEqual(
            list_mod.read_command_info(path),
            ("First Title", "Real purpose"),
        )

    def test_stops_at_first_purpose_line(self):
        path = self._write(
            "multi_purpose.md",
            "# Multi\n**Purpose**: First purpose\n**Purpose**: Second purpose\n",
        )
        self.assertEqual(
            list_mod.read_command_info(path),
            ("Multi", "First purpose"),
        )

    def test_title_only_returns_empty_purpose(self):
        path = self._write("title_only.md", "# Only Title\nSome body text.\n")
        self.assertEqual(list_mod.read_command_info(path), ("Only Title", ""))

    def test_purpose_only_returns_empty_title(self):
        path = self._write("purpose_only.md", "**Purpose**: Only purpose\n")
        self.assertEqual(list_mod.read_command_info(path), ("", "Only purpose"))

    def test_empty_file_returns_empty_strings(self):
        path = self._write("empty.md", "")
        self.assertEqual(list_mod.read_command_info(path), ("", ""))

    def test_purpose_before_title_breaks_before_capturing_title(self):
        path = self._write(
            "reversed.md",
            "**Purpose**: Comes first\n# Title After\n",
        )
        self.assertEqual(list_mod.read_command_info(path), ("", "Comes first"))

    def test_purpose_removes_all_purpose_marker_occurrences(self):
        path = self._write(
            "repeat_marker.md",
            "# Marker\n**Purpose**: Explain **Purpose**: syntax\n",
        )
        self.assertEqual(
            list_mod.read_command_info(path),
            ("Marker", "Explain  syntax"),
        )

    def test_missing_file_returns_none_tuple_and_logs_stderr(self):
        missing = str(self.tmpdir / "does_not_exist.md")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            result = list_mod.read_command_info(missing)
        self.assertEqual(result, (None, None))
        self.assertIn("Error reading file", stderr.getvalue())
        self.assertIn(missing, stderr.getvalue())

    def test_directory_path_returns_none_tuple_and_logs_stderr(self):
        subdir = self.tmpdir / "subdir"
        subdir.mkdir()
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            result = list_mod.read_command_info(str(subdir))
        self.assertEqual(result, (None, None))
        self.assertIn("Error reading file", stderr.getvalue())

    def test_unicode_decode_error_returns_none_tuple_and_logs_stderr(self):
        bad_path = self.tmpdir / "bad_utf8.md"
        bad_path.write_bytes(b"\xff\xfe\x00\x01")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            with mock.patch("builtins.open", side_effect=UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte")):
                result = list_mod.read_command_info(str(bad_path))
        self.assertEqual(result, (None, None))
        self.assertIn("Error reading file", stderr.getvalue())

    def test_handles_unicode_content(self):
        path = self._write(
            "unicode.md",
            "# Café\n**Purpose**: Brew résumé checks ☕\n",
        )
        self.assertEqual(
            list_mod.read_command_info(path),
            ("Café", "Brew résumé checks ☕"),
        )


class TestMain(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def _run_main_in_tmpdir(self) -> tuple[str, str]:
        fake_file = str(self.tmpdir / "list.py")
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(list_mod, "__file__", fake_file):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                list_mod.main()
        return stdout.getvalue(), stderr.getvalue()

    def test_lists_commands_sorted_and_skips_list_md(self):
        (self.tmpdir / "zeta.md").write_text("# Zeta\n**Purpose**: Last alphabetically\n", encoding="utf-8")
        (self.tmpdir / "alpha.md").write_text("# Alpha\n**Purpose**: First alphabetically\n", encoding="utf-8")
        (self.tmpdir / "list.md").write_text("# List\n**Purpose**: Should be skipped\n", encoding="utf-8")
        (self.tmpdir / "notes.txt").write_text("# Notes\n**Purpose**: Ignored extension\n", encoding="utf-8")

        out, err = self._run_main_in_tmpdir()
        self.assertEqual(err, "")

        lines = out.splitlines()
        self.assertEqual(lines[0], "# Available Slash Commands")
        alpha_idx = out.index("- `/alpha` - First alphabetically")
        zeta_idx = out.index("- `/zeta` - Last alphabetically")
        self.assertLess(alpha_idx, zeta_idx)
        self.assertNotIn("/list`", out)
        self.assertNotIn("/notes`", out)
        self.assertIn("Use `/command_name` to execute any of these commands.", out)
        self.assertIn("Add `--help` to any command for detailed usage information.", out)

    def test_skips_incomplete_and_unreadable_markdown_files(self):
        (self.tmpdir / "valid.md").write_text("# Valid\n**Purpose**: Works\n", encoding="utf-8")
        (self.tmpdir / "no_title.md").write_text("**Purpose**: Missing title\n", encoding="utf-8")
        (self.tmpdir / "no_purpose.md").write_text("# No Purpose\nBody only\n", encoding="utf-8")
        (self.tmpdir / "broken.md").mkdir()

        out, err = self._run_main_in_tmpdir()
        self.assertIn("- `/valid` - Works", out)
        self.assertNotIn("/no_title`", out)
        self.assertNotIn("/no_purpose`", out)
        self.assertNotIn("/broken`", out)
        self.assertIn("Error reading file", err)

    def test_empty_directory_prints_header_and_footer(self):
        out, err = self._run_main_in_tmpdir()
        self.assertEqual(err, "")
        self.assertIn("# Available Slash Commands", out)
        self.assertNotIn("- `/", out)
        self.assertIn("Use `/command_name` to execute any of these commands.", out)

    def test_command_name_strips_md_suffix_only_via_replace(self):
        (self.tmpdir / "cmd.md").write_text("# Cmd\n**Purpose**: Simple command\n", encoding="utf-8")
        fake_file = str(self.tmpdir / "list.py")
        real_glob = list_mod.glob.glob

        with mock.patch.object(list_mod, "__file__", fake_file):
            with mock.patch.object(list_mod.glob, "glob", wraps=real_glob) as spy_glob:
                stdout = io.StringIO()
                with redirect_stdout(stdout):
                    list_mod.main()

        expected_pattern = os.path.join(str(self.tmpdir), "*.md")
        spy_glob.assert_called_once_with(expected_pattern)
        self.assertIn("- `/cmd` - Simple command", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
