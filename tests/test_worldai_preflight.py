import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = (Path(__file__).resolve().parents[1]
          / "plugins/repo-preflight/skills/preflight-worldarchitect-ai/scripts/plan.py")


class PlanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.getenv("OUTPUT_ROOT"))
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        self.put("mvp_site/prompts/old.md")
        self.put("docs/file.md")
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True,
        )

    def put(self, name, value="fixture"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def plan(self, *args):
        return json.loads(subprocess.check_output(
            [sys.executable, SCRIPT, "--base", self.base, *args], cwd=self.root
        ))

    def test_full_diff_and_uncommitted_scope(self):
        self.git("mv", "mvp_site/prompts/old.md", "docs/new.md")
        self.git("commit", "-qm", "rename")
        self.put("mvp_site/schemas/new.json")
        self.git("add", "mvp_site/schemas/new.json")
        self.put("docs/file.md", "edited")
        self.put("unclassified file")
        before = self.git("status", "--porcelain")
        plan = self.plan()
        self.assertEqual(before, self.git("status", "--porcelain"))
        self.assertCountEqual(plan["actual"], ["mvp_site/prompts/old.md", "docs/new.md",
                              "mvp_site/schemas/new.json", "docs/file.md", "unclassified file"])
        self.assertTrue({"manual", "audit", "model", "proof", "twins"} <= plan["checks"].keys())

    def test_intent_and_refresh(self):
        args = ["--intend", "mvp_site/narrative_response_schema.py"]
        plan = self.plan(*args)
        self.assertTrue({"contract", "hash", "registration", "schema_version", "proof"}
                        <= set(plan["new_or_invalidated"]))
        with tempfile.TemporaryDirectory(dir=os.getenv("OUTPUT_ROOT")) as folder:
            prev = Path(folder) / "prior.json"
            prev.write_text(json.dumps(plan))
            self.assertFalse(self.plan(*args, "--previous", prev)["new_or_invalidated"])
            self.assertIn("model", self.plan("--previous", prev)["removed_reassess"])
            self.put("mvp_site/narrative_response_schema.py")
            self.assertIn("contract", self.plan("--previous", prev)["new_or_invalidated"])
