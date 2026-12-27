"""Offline unit tests for hermes/skills/gh-actions-slow-runs/scripts/find-workflows-missing-fetch-depth.py."""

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
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestFindWorkflowsMissingFetchDepth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module()

    def test_scan_file_no_checkout_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf = Path(tmp) / "lint.yml"
            wf.write_text("name: Lint\njobs:\n  run:\n    steps:\n      - run: echo ok\n")
            self.assertIsNone(self.mod.scan_file(wf))

    def test_scan_file_fully_optimized_returns_no_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf = Path(tmp) / "ci.yml"
            wf.write_text(
                "steps:\n"
                "  - uses: actions/checkout@v4\n"
                "    with:\n"
                "      fetch-depth: 1\n"
                "      submodules: false\n"
                "      lfs: false\n"
            )
            self.assertEqual(self.mod.scan_file(wf), (1, []))

    def test_scan_file_missing_all_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf = Path(tmp) / "bare.yml"
            wf.write_text("steps:\n  - uses: actions/checkout@v4\n")
            self.assertEqual(
                self.mod.scan_file(wf),
                (1, ["fetch-depth", "submodules:false", "lfs:false"]),
            )

    def test_scan_file_partial_missing_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf = Path(tmp) / "partial.yml"
            wf.write_text(
                "steps:\n"
                "  - uses: actions/checkout@v4\n"
                "    with:\n"
                "      fetch-depth: 0\n"
            )
            self.assertEqual(
                self.mod.scan_file(wf),
                (1, ["submodules:false", "lfs:false"]),
            )

    def test_scan_file_counts_multiple_checkouts(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf = Path(tmp) / "multi.yml"
            wf.write_text(
                "jobs:\n"
                "  a:\n"
                "    steps:\n"
                "      - uses: actions/checkout@v4\n"
                "  b:\n"
                "    steps:\n"
                "      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683\n"
                "        with:\n"
                "          fetch-depth: 1\n"
            )
            self.assertEqual(
                self.mod.scan_file(wf),
                (2, ["submodules:false", "lfs:false"]),
            )

    def test_main_missing_directory_returns_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_dir = Path(tmp) / "does-not-exist"
            stderr = io.StringIO()
            with (
                mock.patch.object(sys, "argv", [str(SCRIPT_PATH), str(missing_dir)]),
                contextlib.redirect_stderr(stderr),
            ):
                rc = self.mod.main()
            self.assertEqual(rc, 2)
            self.assertIn("ERROR:", stderr.getvalue())
            self.assertIn(str(missing_dir), stderr.getvalue())

    def test_main_all_optimized_returns_0_and_ignores_non_yml(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf_dir = Path(tmp)
            (wf_dir / "ok.yml").write_text(
                "steps:\n"
                "  - uses: actions/checkout@v4\n"
                "    with:\n"
                "      fetch-depth: 1\n"
                "      submodules: false\n"
                "      lfs: false\n"
            )
            (wf_dir / "no_checkout.yml").write_text("steps:\n  - run: true\n")
            (wf_dir / "ignored.yaml").write_text("steps:\n  - uses: actions/checkout@v4\n")
            stdout = io.StringIO()
            with (
                mock.patch.object(sys, "argv", [str(SCRIPT_PATH), str(wf_dir)]),
                contextlib.redirect_stdout(stdout),
            ):
                rc = self.mod.main()
            self.assertEqual(rc, 0)
            self.assertIn("OK: all 2 workflows have fetch-depth optimization", stdout.getvalue())

    def test_main_reports_missing_and_returns_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf_dir = Path(tmp)
            (wf_dir / "a_bare.yml").write_text("steps:\n  - uses: actions/checkout@v4\n")
            (wf_dir / "b_partial.yml").write_text(
                "steps:\n"
                "  - uses: actions/checkout@v4\n"
                "    with:\n"
                "      fetch-depth: 1\n"
                "      lfs: false\n"
            )
            (wf_dir / "c_ok.yml").write_text(
                "steps:\n"
                "  - uses: actions/checkout@v4\n"
                "    with:\n"
                "      fetch-depth: 1\n"
                "      submodules: false\n"
                "      lfs: false\n"
            )
            stdout = io.StringIO()
            with (
                mock.patch.object(sys, "argv", [str(SCRIPT_PATH), str(wf_dir)]),
                contextlib.redirect_stdout(stdout),
            ):
                rc = self.mod.main()
            out = stdout.getvalue()
            self.assertEqual(rc, 1)
            self.assertIn("2 workflows missing fetch-depth optimization", out)
            self.assertIn("a_bare.yml", out)
            self.assertIn("fetch-depth, submodules:false, lfs:false", out)
            self.assertIn("b_partial.yml", out)
            self.assertIn("submodules:false", out)
            self.assertNotIn("c_ok.yml", out)
            self.assertIn("Fix template", out)

    def test_main_defaults_to_github_workflows_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = os.getcwd()
            try:
                os.chdir(tmp)
                wf_dir = Path(tmp) / ".github" / "workflows"
                wf_dir.mkdir(parents=True)
                (wf_dir / "default.yml").write_text(
                    "steps:\n"
                    "  - uses: actions/checkout@v4\n"
                    "    with:\n"
                    "      fetch-depth: 1\n"
                    "      submodules: false\n"
                    "      lfs: false\n"
                )
                stdout = io.StringIO()
                with (
                    mock.patch.object(sys, "argv", [str(SCRIPT_PATH)]),
                    contextlib.redirect_stdout(stdout),
                ):
                    rc = self.mod.main()
                self.assertEqual(rc, 0)
                self.assertIn("OK: all 1 workflows", stdout.getvalue())
            finally:
                os.chdir(prev_cwd)

    def test_cli_subprocess_exit_code_1_on_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf_dir = Path(tmp)
            (wf_dir / "bad.yml").write_text("steps:\n  - uses: actions/checkout@v4\n")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), str(wf_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("bad.yml", proc.stdout)


if __name__ == "__main__":
    unittest.main()
