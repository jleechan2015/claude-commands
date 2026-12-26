import sys
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "scripts/roles.py"
sys.path.insert(0,str(SCRIPT.parent))
spec = importlib.util.spec_from_file_location("autoprod_roles", SCRIPT)
roles = importlib.util.module_from_spec(spec)
spec.loader.exec_module(roles)

def tree(surfaces):
    return {"windows": [{"workspaces": [{"ref": "workspace:x", "id": "uuid-w", "title": "test", "panes": [{"surfaces": surfaces}]}]}]}

def surface(ref, title): return {"ref": ref, "id": "uuid-" + ref, "title": title, "type": "terminal"}

class RolesTest(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        home=patch.object(roles.Path,"home",return_value=Path(td.name))
        home.start()
        self.addCleanup(home.stop)

    def test_existing_designer_survives_other_caller(self):
        t=tree([surface("c","autoprod coord"),surface("d","autoprod designer"),surface("x","visitor")])
        with patch.object(roles,"tree",return_value=t):
            _,out,_=self.run_main(["--workspace","workspace:x","--caller","x"])
        self.assertEqual(json.loads(out)["roles"]["designer"]["surfaces"],["d"])

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), patch("sys.argv", [str(SCRIPT)] + argv):
            try: code = roles.main()
            except Exception: raise
        return code, out.getvalue(), err.getvalue()

    def test_existing_roles_and_custom_coordinator(self):
        t = tree([surface("surface:c", "custom boss"), surface("surface:d", "designer")])
        with patch.object(roles, "tree", return_value=t):
            code, out, _ = self.run_main(["--workspace", "workspace:x", "--caller", "surface:d", "--coordinator-title", "custom boss", "--designer-title", "designer"])
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertEqual(json.loads(out)["roles"]["coordinator"]["surfaces"], ["surface:c"])

    def test_ambiguous_is_refused(self):
        t = tree([surface("surface:1", "autoprod coord"), surface("surface:2", "autoprod coord")])
        with patch.object(roles, "tree", return_value=t):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                self.run_main(["--workspace", "workspace:x", "--ensure", "--coordinator-command", "trusted"])

    def test_missing_creation_is_nonfocused_and_idempotently_bound(self):
        current = tree([surface("surface:d", "designer")])
        after = tree([surface("surface:d", "designer"), surface("surface:new", "autoprod coord")])
        calls=[]
        def run(args, **kwargs):
            calls.append(args)
            return type("P", (), {"returncode":0,"stdout":"OK uuid-surface:new","stderr":""})()
        with tempfile.TemporaryDirectory() as td, patch.object(roles.Path, "home", return_value=Path(td)), patch.object(roles, "tree", side_effect=[current, current, after, after]), patch.object(roles.subprocess, "run", side_effect=run):
            code, out, _ = self.run_main(["--workspace", "workspace:x", "--caller", "surface:d", "--ensure", "--coordinator-title", "any new title", "--coordinator-command", "trusted"])
            self.assertEqual(code, 0)
            payload=json.loads(out)
            self.assertEqual(payload["created"][0]["ref"], "surface:new")
            self.assertIn("--focus", calls[0]); self.assertEqual(calls[0][calls[0].index("--focus")+1], "false")
            saved=json.loads((Path(td)/".local/state/autoprod/roles.json").read_text())
            self.assertEqual(saved["workspaces"]["uuid-w"]["coordinator"]["id"], "uuid-surface:new")
            code, out, _ = self.run_main(["--workspace", "workspace:x", "--caller", "surface:d", "--ensure", "--coordinator-title", "any new title", "--coordinator-command", "trusted"])
            self.assertEqual(json.loads(out)["status"], "bound")
            self.assertEqual(len(calls), 1)

    def test_unrelated_new_terminal_cannot_replace_creation_receipt(self):
        current=tree([surface("surface:c","custom coord")])
        after=tree([surface("surface:c","custom coord"),surface("surface:other","random")])
        with patch.object(roles,"tree",side_effect=[current,current,after]), \
             patch.object(roles.subprocess,"run",return_value=type("P",(),{"returncode":0,"stdout":"OK uuid-surface:new"})):
            with self.assertRaises(RuntimeError):
                self.run_main(["--workspace","workspace:x","--ensure","--coordinator-title","custom coord","--designer-command","trusted"])

    def test_missing_designer_does_not_hide_coordinator_during_resume(self):
        import delivery
        state=tree([surface("coord","project coord")])
        c=dict(workspace="workspace:x",uuid="uuid-w",
               roles=dict(coordinator=dict(id="uuid-coord"),designer=dict(id="missing")))
        with patch.object(delivery.roles,"tree",return_value=state):
            self.assertEqual(delivery.lookup(c),{"coordinator":"coord"})

    def test_new_explicit_title_takes_priority_over_existing_assignment(self):
        state=tree([surface("surface:first","old coord"), surface("surface:second","new coord"),
                    surface("surface:d","autoprod designer")])
        with patch.object(roles,"tree",return_value=state):
            args=["--workspace","workspace:x","--ensure","--coordinator-title"]
            self.run_main(args+["old coord"])
            _,out,_=self.run_main(args+["new coord"])
            self.assertEqual(json.loads(out)["roles"]["coordinator"]["surfaces"],["surface:second"])

    def test_missing_designer_creation(self):
        current=tree([surface("surface:c", "custom coord")])
        after=tree([surface("surface:c", "custom coord"), surface("surface:new", "untitled")])
        calls=[]
        def run(args, **kwargs):
            calls.append(args)
            return type("P", (), {"returncode":0,"stdout":"OK uuid-surface:new","stderr":""})()
        with tempfile.TemporaryDirectory() as td, patch.object(roles.Path, "home", return_value=Path(td)), patch.object(roles, "tree", side_effect=[current,current,after]), patch.object(roles.subprocess,"run",side_effect=run):
            code,out,_=self.run_main(["--workspace","workspace:x","--ensure","--coordinator-title","custom coord","--designer-command","trusted"])
        self.assertEqual(code,0); payload=json.loads(out)
        self.assertEqual(payload["created"][0]["role"],"designer")
        self.assertIn("--focus",calls[0]); self.assertEqual(calls[0][calls[0].index("--focus")+1],"false")

    def test_existing_named_ensure_does_not_create(self):
        t=tree([surface("surface:c","project coord"),surface("surface:d","design studio")])
        with patch.object(roles,"tree",return_value=t):
            code,out,_=self.run_main(["--workspace","workspace:x","--caller","surface:d","--ensure","--coordinator-title","project coord"])
        self.assertEqual(code,0); self.assertEqual(json.loads(out)["status"],"bound")

    def test_custom_pair_from_third_surface_reuses_both(self):
        t=tree([surface("c","project coord"),surface("d","project design + autoprod"),surface("x","visitor")])
        with tempfile.TemporaryDirectory() as tmp, patch.object(roles.Path,"home",return_value=Path(tmp)), patch.object(roles,"tree",return_value=t), patch.object(roles.subprocess,"run") as create:
            _,out,_=self.run_main(["--workspace","workspace:x","--caller","x","--coordinator-title","project coord","--designer-title","project design + autoprod","--ensure"])
            create.assert_not_called()
            self.assertEqual(json.loads(out)["created"],[])
            self.assertEqual(json.loads(out)["roles"]["designer"]["surfaces"],["d"])

if __name__ == "__main__": unittest.main()
