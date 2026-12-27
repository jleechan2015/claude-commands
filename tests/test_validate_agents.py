#!/usr/bin/env python3
"""Offline unit tests for .claude/hooks/validate_agents.py."""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "validate_agents.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("validate_agents", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validate_agents = _load_module()


class ValidateAgentFrontmatterTests(unittest.TestCase):
    def _write_agent(self, tmpdir: str, name: str, content: str) -> Path:
        path = Path(tmpdir) / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_valid_minimal_frontmatter(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            agent = self._write_agent(
                tmpdir,
                "helper.md",
                "---\nname: helper\ndescription: Helps with tasks\n---\n\nBody text.\n",
            )
            self.assertEqual(validate_agents.validate_agent_frontmatter(agent), (True, "Valid"))

    def test_valid_with_extra_fields(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            agent = self._write_agent(
                tmpdir,
                "reviewer.md",
                "---\nname: code-reviewer\ndescription: Reviews pull requests\ntools: Read, Grep\n---\n",
            )
            self.assertEqual(validate_agents.validate_agent_frontmatter(agent), (True, "Valid"))

    def test_missing_opening_delimiter(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            for label, content in [
                ("empty.md", ""),
                ("plain.md", "# Agent without frontmatter\n"),
                ("no_newline.md", "---name: foo\ndescription: bar\n---\n"),
            ]:
                with self.subTest(case=label):
                    agent = self._write_agent(tmpdir, label, content)
                    self.assertEqual(
                        validate_agents.validate_agent_frontmatter(agent),
                        (False, "Missing frontmatter opening '---'"),
                    )

    def test_missing_closing_delimiter(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            agent = self._write_agent(
                tmpdir,
                "unclosed.md",
                "---\nname: unclosed\ndescription: Missing end marker\n",
            )
            self.assertEqual(
                validate_agents.validate_agent_frontmatter(agent),
                (False, "Invalid frontmatter structure"),
            )

    def test_missing_required_fields(self):
        cases = [
            ("no_name.md", "---\ndescription: Only description\n---\n", "name"),
            ("no_desc.md", "---\nname: only-name\n---\n", "description"),
            ("neither.md", "---\nmodel: sonnet\n---\n", "name, description"),
            ("empty_name.md", "---\nname:\n---\n", "name, description"),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            for filename, content, expected_missing in cases:
                with self.subTest(case=filename):
                    agent = self._write_agent(tmpdir, filename, content)
                    valid, msg = validate_agents.validate_agent_frontmatter(agent)
                    self.assertFalse(valid)
                    self.assertEqual(msg, f"Missing required fields: {expected_missing}")

    def test_rejects_quoted_name_or_description(self):
        cases = [
            ("dq_name.md", '---\nname: "quoted"\ndescription: Ok\n---\n'),
            ("sq_name.md", "---\nname: 'quoted'\ndescription: Ok\n---\n"),
            ("dq_desc.md", '---\nname: ok\ndescription: "Quoted"\n---\n'),
            ("sq_desc.md", "---\nname: ok\ndescription: 'Quoted'\n---\n"),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            for filename, content in cases:
                with self.subTest(case=filename):
                    agent = self._write_agent(tmpdir, filename, content)
                    self.assertEqual(
                        validate_agents.validate_agent_frontmatter(agent),
                        (False, "Frontmatter values should be unquoted (remove quotes)"),
                    )


class ValidateAllAgentsTests(unittest.TestCase):
    def test_no_agent_directories_returns_true(self):
        with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryDirectory() as home:
            old_cwd = os.getcwd()
            stdout = io.StringIO()
            try:
                os.chdir(cwd)
                with mock.patch.object(Path, "home", return_value=Path(home)):
                    with contextlib.redirect_stdout(stdout):
                        result = validate_agents.validate_all_agents()
            finally:
                os.chdir(old_cwd)
            self.assertTrue(result)
            self.assertIn("All agents valid", stdout.getvalue())

    def test_valid_agents_in_both_project_and_home_dirs(self):
        with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryDirectory() as home:
            project_dir = Path(cwd) / ".claude" / "agents"
            home_dir = Path(home) / ".claude" / "agents"
            project_dir.mkdir(parents=True)
            home_dir.mkdir(parents=True)
            (project_dir / "proj.md").write_text(
                "---\nname: proj\ndescription: Project agent\n---\n", encoding="utf-8"
            )
            (home_dir / "user.md").write_text(
                "---\nname: user\ndescription: User agent\n---\n", encoding="utf-8"
            )
            # Non-markdown files must be ignored
            (project_dir / "notes.txt").write_text("not frontmatter", encoding="utf-8")

            old_cwd = os.getcwd()
            stdout = io.StringIO()
            try:
                os.chdir(cwd)
                with mock.patch.object(Path, "home", return_value=Path(home)):
                    with contextlib.redirect_stdout(stdout):
                        result = validate_agents.validate_all_agents()
            finally:
                os.chdir(old_cwd)
            self.assertTrue(result)
            out = stdout.getvalue()
            self.assertIn("proj.md", out)
            self.assertIn("user.md", out)
            self.assertNotIn("notes.txt", out)

    def test_invalid_agent_returns_false_and_reports_error(self):
        with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryDirectory() as home:
            project_dir = Path(cwd) / ".claude" / "agents"
            project_dir.mkdir(parents=True)
            (project_dir / "good.md").write_text(
                "---\nname: good\ndescription: Valid agent\n---\n", encoding="utf-8"
            )
            (project_dir / "bad.md").write_text(
                '---\nname: "bad"\ndescription: Quoted name\n---\n', encoding="utf-8"
            )

            old_cwd = os.getcwd()
            stdout = io.StringIO()
            try:
                os.chdir(cwd)
                with mock.patch.object(Path, "home", return_value=Path(home)):
                    with contextlib.redirect_stdout(stdout):
                        result = validate_agents.validate_all_agents()
            finally:
                os.chdir(old_cwd)
            self.assertFalse(result)
            out = stdout.getvalue()
            self.assertIn("Found 1 agent validation error(s)", out)
            self.assertIn("bad.md", out)

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryDirectory() as home:
            agent_dir = Path(cwd) / ".claude" / "agents"
            agent_dir.mkdir(parents=True)
            agent_file = agent_dir / "agent.md"
            env = {**os.environ, "HOME": home}

            agent_file.write_text("---\nname: ok\ndescription: Good\n---\n", encoding="utf-8")
            ok_proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH)],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ok_proc.returncode, 0)

            agent_file.write_text("no frontmatter\n", encoding="utf-8")
            fail_proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH)],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fail_proc.returncode, 1)


if __name__ == "__main__":
    unittest.main()
