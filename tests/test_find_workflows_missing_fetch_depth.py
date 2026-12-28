#!/usr/bin/env python3
"""Offline stdlib unit tests for hermes/skills/gh-actions-slow-runs/scripts/find-workflows-missing-fetch-depth.py."""

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = (
    REPO_ROOT
    / "hermes"
    / "skills"
    / "gh-actions-slow-runs"
    / "scripts"
    / "find-workflows-missing-fetch-depth.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "find_workflows_missing_fetch_depth", SCRIPT_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load module from {SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestScanFile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def _write_workflow(self, tmpdir: str, name: str, content: str) -> Path:
        path = Path(tmpdir) / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_returns_none_when_no_checkout_step(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            wf = self._write_workflow(
                tmpdir,
                "noop.yml",
                "name: noop\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
            )
            self.assertIsNone(self.mod.scan_file(wf))

    def test_fully_optimized_workflow_has_no_missing_keys(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            wf = self._write_workflow(
                tmpdir,
                "ok.yml",
                """
                steps:
                  - uses: actions/checkout@v4
                    with:
                      fetch-depth: 1
                      submodules: false
                      lfs: false
                """,
            )
            self.assertEqual(self.mod.scan_file(wf), (1, []))

    def test_missing_all_keys_with_multiple_checkouts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            wf = self._write_workflow(
                tmpdir,
                "slow.yml",
                """
                steps:
                  - uses: actions/checkout@v4
                  - uses: actions/checkout@abc123
                """,
            )
            self.assertEqual(
                self.mod.scan_file(wf),
                (2, ["fetch-depth", "submodules:false", "lfs:false"]),
            )

    def test_partial_missing_keys_fetch_depth_present(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            wf = self._write_workflow(
                tmpdir,
                "partial.yml",
                """
                steps:
                  - uses: actions/checkout@v4
                    with:
                      fetch-depth: 1
                """,
            )
            self.assertEqual(
                self.mod.scan_file(wf),
                (1, ["submodules:false", "lfs:false"]),
            )

    def test_partial_missing_only_lfs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            wf = self._write_workflow(
                tmpdir,
                "only_lfs.yml",
                """
                steps:
                  - uses: actions/checkout@v4
                    with:
                      fetch-depth: 1
                      submodules: false
                """,
            )
            self.assertEqual(self.mod.scan_file(wf), (1, ["lfs:false"]))

    def test_partial_missing_only_submodules(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            wf = self._write_workflow(
                tmpdir,
                "only_submodules.yml",
                """
                steps:
                  - uses: actions/checkout@v4
                    with:
                      fetch-depth: 0
                      lfs: false
                """,
            )
            self.assertEqual(self.mod.scan_file(wf), (1, ["submodules:false"]))


class TestMainCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def _run_main(self, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = self.mod.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_missing_directory_returns_2_with_stderr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "does-not-exist"
            code, out, err = self._run_main(["script.py", str(missing)])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("ERROR:", err)
            self.assertIn("does not exist", err)

    def test_all_workflows_optimized_returns_0(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            wf_dir = Path(tmpdir)
            (wf_dir / "a.yml").write_text(
                "uses: actions/checkout@v4\nfetch-depth: 1\nsubmodules: false\nlfs: false\n",
                encoding="utf-8",
            )
            (wf_dir / "b.yml").write_text(
                "steps:\n  - run: echo no checkout\n",
                encoding="utf-8",
            )
            code, out, err = self._run_main(["script.py", str(wf_dir)])
            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            self.assertIn("OK: all 2 workflows have fetch-depth optimization", out)

    def test_empty_directory_returns_0(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            code, out, err = self._run_main(["script.py", tmpdir])
            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            self.assertIn("OK: all 0 workflows have fetch-depth optimization", out)

    def test_reports_unoptimized_workflows_sorted_and_returns_1(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            wf_dir = Path(tmpdir)
            (wf_dir / "z_slow.yml").write_text(
                "uses: actions/checkout@v4\n",
                encoding="utf-8",
            )
            (wf_dir / "a_partial.yml").write_text(
                "uses: actions/checkout@v4\nfetch-depth: 1\nuses: actions/checkout@v3\n",
                encoding="utf-8",
            )
            (wf_dir / "m_ok.yml").write_text(
                "uses: actions/checkout@v4\nfetch-depth: 1\nsubmodules: false\nlfs: false\n",
                encoding="utf-8",
            )
            # Non-.yml files should be ignored
            (wf_dir / "ignored.yaml").write_text(
                "uses: actions/checkout@v4\n",
                encoding="utf-8",
            )

            code, out, err = self._run_main(["script.py", str(wf_dir)])
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            self.assertIn("2 workflows missing fetch-depth optimization", out)
            self.assertIn("a_partial.yml", out)
            self.assertIn("2 checkout(s)", out)
            self.assertIn("submodules:false, lfs:false", out)
            self.assertIn("z_slow.yml", out)
            self.assertIn("fetch-depth, submodules:false, lfs:false", out)
            self.assertNotIn("m_ok.yml", out)
            self.assertNotIn("ignored.yaml", out)
            self.assertIn("Fix template", out)
            self.assertLess(out.index("a_partial.yml"), out.index("z_slow.yml"))

    def test_uses_re_matches_valid_checkout_lines(self):
        self.assertIsNotNone(self.mod.USES_RE.match("  - uses: actions/checkout@v4"))
        self.assertIsNotNone(
            self.mod.USES_RE.match("    uses: actions/checkout@abc123def # v4")
        )
        self.assertIsNone(self.mod.USES_RE.match("  - uses: actions/setup-python@v5"))

    def test_default_argument_uses_dot_github_workflows(self):
        code, out, err = self._run_main(["script.py"])
        # Runs against repo's .github/workflows without crashing
        self.assertIn(code, (0, 1, 2))
        self.assertTrue(bool(out) or bool(err))


if __name__ == "__main__":
    unittest.main()
