"""Include the portable package's isolated behavioral tests in repository CI."""
from pathlib import Path
import subprocess
import sys
import unittest


class AutoprodPackage(unittest.TestCase):
    def test_packaged_workflow(self):
        tests = Path(__file__).resolve().parents[1] / ".claude/skills/autoprod/tests"
        subprocess.run([sys.executable, "-B", "-c", """
import os, sys, tempfile, unittest
tempfile.tempdir = os.environ.get("OUTPUT_ROOT") or None
suite = unittest.defaultTestLoader.discover(sys.argv[1])
if not suite.countTestCases():
    raise RuntimeError("no package tests discovered")
sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())
""", str(tests)], check=True)
