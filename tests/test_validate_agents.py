"""Offline unit tests for .claude/hooks/validate_agents.py edge cases."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / ".claude" / "hooks" / "validate_agents.py"


def _load_validate_agents():
    spec = importlib.util.spec_from_file_location("validate_agents", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validate_agents = _load_validate_agents()


class TestValidateAgentFrontmatter(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _write_agent(self, name: str, content: str) -> Path:
        path = self.tmpdir / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_valid_minimal_frontmatter(self) -> None:
        agent = self._write_agent(
            "minimal.md",
            "---\nname: helper\ndescription: Runs quick checks\n---\n\nBody text.\n",
        )
        valid, msg = validate_agents.validate_agent_frontmatter(agent)
        self.assertTrue(valid)
        self.assertEqual(msg, "Valid")

    def test_valid_with_crlf_line_endings(self) -> None:
        agent = self.tmpdir / "crlf.md"
        agent.write_bytes(b"---\r\nname: helper\r\ndescription: CRLF agent\r\n---\r\n")
        valid, msg = validate_agents.validate_agent_frontmatter(agent)
        self.assertTrue(valid)
        self.assertEqual(msg, "Valid")

    def test_valid_with_extra_fields_colons_and_body_rule(self) -> None:
        agent = self._write_agent(
            "rich.md",
            (
                "---\n"
                "name: reviewer\n"
                "description: Checks PRs: style, tests, and safety\n"
                "tools: Read, Bash\n"
                "---\n"
                "\n"
                "Section A\n"
                "---\n"
                'name: "should-not-be-checked"\n'
            ),
        )
        valid, msg = validate_agents.validate_agent_frontmatter(agent)
        self.assertTrue(valid)
        self.assertEqual(msg, "Valid")

    def test_valid_with_internal_quotes_when_unquoted(self) -> None:
        agent = self._write_agent(
            "internal-quotes.md",
            '---\nname: checker\ndescription: Runs "fast" offline checks\n---\n',
        )
        valid, msg = validate_agents.validate_agent_frontmatter(agent)
        self.assertTrue(valid)
        self.assertEqual(msg, "Valid")

    def test_missing_opening_frontmatter_variants(self) -> None:
        cases = {
            "empty.md": "",
            "plain.md": "# Heading\nname: a\ndescription: b\n",
            "leading-newline.md": "\n---\nname: a\ndescription: b\n---\n",
        }
        for filename, content in cases.items():
            with self.subTest(filename=filename):
                agent = self._write_agent(filename, content)
                valid, msg = validate_agents.validate_agent_frontmatter(agent)
                self.assertFalse(valid)
                self.assertEqual(msg, "Missing frontmatter opening '---'")

    def test_unclosed_frontmatter_fails(self) -> None:
        agent = self._write_agent(
            "unclosed.md",
            "---\nname: helper\ndescription: Missing closing delimiter\n",
        )
        valid, msg = validate_agents.validate_agent_frontmatter(agent)
        self.assertFalse(valid)
        self.assertEqual(msg, "Invalid frontmatter structure")

    def test_empty_frontmatter_reports_both_missing_fields(self) -> None:
        agent = self._write_agent("empty-fm.md", "---\n\n---\n")
        valid, msg = validate_agents.validate_agent_frontmatter(agent)
        self.assertFalse(valid)
        self.assertEqual(msg, "Missing required fields: name, description")

    def test_missing_single_required_field(self) -> None:
        missing_desc = self._write_agent(
            "no-desc.md",
            "---\nname: helper\n---\n",
        )
        valid, msg = validate_agents.validate_agent_frontmatter(missing_desc)
        self.assertFalse(valid)
        self.assertEqual(msg, "Missing required fields: description")

        missing_name = self._write_agent(
            "no-name.md",
            "---\ndescription: Does stuff\n---\n",
        )
        valid, msg = validate_agents.validate_agent_frontmatter(missing_name)
        self.assertFalse(valid)
        self.assertEqual(msg, "Missing required fields: name")

    def test_prefixed_field_names_do_not_satisfy_required_fields(self) -> None:
        agent = self._write_agent(
            "prefixed.md",
            "---\nmy_name: helper\nmy_description: Not the required keys\n---\n",
        )
        valid, msg = validate_agents.validate_agent_frontmatter(agent)
        self.assertFalse(valid)
        self.assertEqual(msg, "Missing required fields: name, description")

    def test_quoted_name_or_description_rejected(self) -> None:
        cases = [
            ("dq-name.md", '---\nname: "helper"\ndescription: Ok\n---\n'),
            ("sq-name.md", "---\nname: 'helper'\ndescription: Ok\n---\n"),
            ("dq-desc.md", '---\nname: helper\ndescription: "Quoted desc"\n---\n'),
            ("sq-desc.md", "---\nname: helper\ndescription: 'Quoted desc'\n---\n"),
        ]
        for filename, content in cases:
            with self.subTest(filename=filename):
                agent = self._write_agent(filename, content)
                valid, msg = validate_agents.validate_agent_frontmatter(agent)
                self.assertFalse(valid)
                self.assertIn("unquoted", msg)

    def test_nonexistent_file_raises_file_not_found(self) -> None:
        with self.assertRaises(FileNotFoundError):
            validate_agents.validate_agent_frontmatter(self.tmpdir / "does-not-exist.md")


class TestValidateAllAgents(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)
        self.project_dir = self.root / "project"
        self.home_dir = self.root / "home"
        self.project_dir.mkdir()
        self.home_dir.mkdir()
        self._prev_cwd = os.getcwd()
        os.chdir(self.project_dir)

    def tearDown(self) -> None:
        os.chdir(self._prev_cwd)
        self._tmpdir.cleanup()

    def _run_with_mocked_home(self) -> tuple[bool, str]:
        buf = io.StringIO()
        with mock.patch.object(validate_agents.Path, "home", return_value=self.home_dir):
            with contextlib.redirect_stdout(buf):
                result = validate_agents.validate_all_agents()
        return result, buf.getvalue()

    def test_no_agent_directories_returns_true(self) -> None:
        ok, out = self._run_with_mocked_home()
        self.assertTrue(ok)
        self.assertIn("All agents valid", out)

    def test_valid_agents_in_both_dirs_and_ignores_non_markdown(self) -> None:
        proj_agents = self.project_dir / ".claude" / "agents"
        home_agents = self.home_dir / ".claude" / "agents"
        proj_agents.mkdir(parents=True)
        home_agents.mkdir(parents=True)

        (proj_agents / "alpha.md").write_text(
            "---\nname: alpha\ndescription: Alpha agent\n---\n", encoding="utf-8"
        )
        (proj_agents / "notes.txt").write_text("not frontmatter", encoding="utf-8")
        (home_agents / "beta.md").write_text(
            "---\nname: beta\ndescription: Beta agent\n---\n", encoding="utf-8"
        )

        ok, out = self._run_with_mocked_home()
        self.assertTrue(ok)
        self.assertIn("alpha.md", out)
        self.assertIn("beta.md", out)
        self.assertNotIn("notes.txt", out)
        self.assertIn("All agents valid", out)

    def test_invalid_project_agent_returns_false_and_lists_error(self) -> None:
        proj_agents = self.project_dir / ".claude" / "agents"
        proj_agents.mkdir(parents=True)
        (proj_agents / "good.md").write_text(
            "---\nname: good\ndescription: Valid agent\n---\n", encoding="utf-8"
        )
        (proj_agents / "bad.md").write_text(
            '---\nname: "quoted"\ndescription: Invalid\n---\n', encoding="utf-8"
        )

        ok, out = self._run_with_mocked_home()
        self.assertFalse(ok)
        self.assertIn("1 agent validation error(s)", out)
        self.assertIn("bad.md", out)

    def test_invalid_home_agent_returns_false(self) -> None:
        proj_agents = self.project_dir / ".claude" / "agents"
        home_agents = self.home_dir / ".claude" / "agents"
        proj_agents.mkdir(parents=True)
        home_agents.mkdir(parents=True)
        (proj_agents / "ok.md").write_text(
            "---\nname: ok\ndescription: Valid project agent\n---\n", encoding="utf-8"
        )
        (home_agents / "broken.md").write_text("no frontmatter here", encoding="utf-8")

        ok, out = self._run_with_mocked_home()
        self.assertFalse(ok)
        self.assertIn("broken.md", out)
        self.assertIn("Missing frontmatter opening '---'", out)


if __name__ == "__main__":
    unittest.main()
