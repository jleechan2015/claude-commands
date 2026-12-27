#!/usr/bin/env python3
"""Role discovery and optional creation for the autoprod cmux workspace adapter."""
import argparse
import json
from contextlib import ExitStack, contextmanager
import fcntl
import tempfile, os
from pathlib import Path
import subprocess
import sys

def assert_roles(pair):
    if not pair['coordinator']['id'] or not pair['designer']['id'] or pair['coordinator']['id']==pair['designer']['id']:
        raise ValueError('distinct verified roles required')

def unique_values(pairs):
    if len(dict(pairs))!=len(pairs):raise ValueError("duplicate JSON keys")
    return dict(pairs)

def read(path):
    return json.loads(path.read_text(),object_pairs_hook=unique_values)

@contextmanager
def ownership(base,config,claim=False):
    """Transfer and dispatch exclude one another. Never lock across model inference."""
    owner=base.parent/(config["uuid"]+".active.json")
    identity={"run":base.name,"started":config["started"]}
    with owner.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX if claim else fcntl.LOCK_SH)
        if claim:
            save(owner,dict(identity,epoch=os.urandom(16).hex()))
        state=read(owner)
        if {k:state.get(k) for k in identity}!=identity or not state.get('epoch'):
            raise RuntimeError("different run owns workspace")
        yield state['epoch']

def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile('w',dir=path.parent,delete=False) as f:
        json.dump(value,f,sort_keys=True,indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name,path)


def tree():
    p = subprocess.run(["cmux", "tree", "--all", "--json", "--id-format", "both"], capture_output=True, text=True, timeout=10)
    if p.returncode:
        raise RuntimeError(p.stderr.strip() or "cmux tree failed")
    return json.loads(p.stdout)

def workspace_for(data, ref):
    found = [w for win in data.get("windows", []) for w in win.get("workspaces", []) if w.get("ref") == ref]
    if len(found) != 1:
        raise ValueError("workspace ref is missing or ambiguous")
    return found[0]

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("inspect", nargs="?", default="inspect", choices=("inspect",))
    ap.add_argument("--workspace", required=True, help="explicit cmux workspace ref")
    ap.add_argument("--caller", help="verified invoking surface ref; caller may fill designer role")
    ap.add_argument("--ensure", action="store_true", help="create each missing role using the corresponding trusted command")
    ap.add_argument("--coordinator-title", default="autoprod coord")
    ap.add_argument("--designer-title", default="autoprod designer")
    ap.add_argument("--coordinator-command", help="trusted initial command for a newly created coordinator terminal")
    ap.add_argument("--designer-command", help="trusted initial command for a newly created designer terminal")
    args = ap.parse_args()
    with ExitStack() as stack:
        return inspect_roles(args,stack)

def inspect_roles(args,stack):
    state_path = Path.home() / ".local/state/autoprod/roles.json"
    if args.ensure:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        lock = stack.enter_context(state_path.with_suffix(".lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX)
    data = tree()
    w = workspace_for(data, args.workspace)
    surfaces = [s for pane in w.get("panes", []) for s in pane.get("surfaces", []) if s.get("type") == "terminal"]
    state = read(state_path) if state_path.exists() else {"workspaces": {}}
    saved = state.setdefault("workspaces", {}).setdefault(w["id"], {})
    def match(role, title):
        remembered = saved.get(role)
        if remembered and remembered.get("title")==title:
            exact = [s for s in surfaces if s.get("id") == remembered.get("id")]
            if len(exact) == 1:
                return exact
        return [s for s in surfaces if s.get("title") == title]
    coord = match("coordinator", args.coordinator_title)
    designer = match("designer", args.designer_title)
    if args.caller:
        caller = [s for s in surfaces if s.get("ref") == args.caller]
        if len(caller) != 1:
            raise ValueError("caller surface missing or ambiguous")
        if not designer and caller[0].get("ref") not in [x.get("ref") for x in coord]:
            designer = caller
    titles = {"coordinator": args.coordinator_title, "designer": args.designer_title}
    roles = {"coordinator": coord, "designer": designer}
    commands = {"coordinator": args.coordinator_command, "designer": args.designer_command}
    result = {"workspace": {"ref": w["ref"], "id": w["id"], "title": w["title"]}, "roles": {}, "ensure_requested": args.ensure, "created": []}
    for role, matches in roles.items():
        result["roles"][role] = {"status": "bound" if len(matches) == 1 else "missing" if not matches else "ambiguous", "surfaces": [s["ref"] for s in matches]}
    if args.ensure:
        if any(v["status"] == "ambiguous" for v in result["roles"].values()):
            raise ValueError("role match is ambiguous; refusing to create")
        if len(coord) == 1 and len(designer) == 1 and coord[0].get("ref") == designer[0].get("ref"):
            raise ValueError("coordinator and designer resolve to the same surface")
        for role, matches in roles.items():
            if len(matches) == 1:
                saved[role] = {"ref": matches[0]["ref"], "id": matches[0]["id"], "title":titles[role]}
                continue
            if not commands[role]:
                raise ValueError("--" + role + "-command is required to create missing " + role)
            current = workspace_for(tree(), args.workspace)
            if current.get("id") != w.get("id"):
                raise ValueError("workspace identity changed")
            p = subprocess.run(["cmux", "new-surface", "--id-format", "uuids", "--type", "terminal", "--workspace", args.workspace, "--working-directory", str(Path.cwd()), "--command", commands[role], "--focus", "false"], capture_output=True, text=True, timeout=15)
            if p.returncode:
                raise RuntimeError(p.stderr.strip() or "cmux new-surface failed")
            after = workspace_for(tree(), args.workspace)
            if after.get("id") != w["id"]:
                raise ValueError("workspace identity changed during creation")
            after_surfaces = [s for pane in after.get("panes", []) for s in pane.get("surfaces", []) if s.get("type") == "terminal"]
            before_ids = {s.get("id") for pane in current["panes"] for s in pane.get("surfaces",[])}
            fresh = [s for s in after_surfaces if s.get("id") not in before_ids and s.get("id") and s.get("ref")]
            if len(fresh) != 1 or fresh[0]["id"] not in p.stdout.split():
                raise RuntimeError("created surface cannot be uniquely rebound by new ref and UUID")
            saved[role] = {"ref": fresh[0]["ref"], "id": fresh[0]["id"], "title":titles[role]}
            save(state_path, state)
            result["roles"][role] = {"status": "bound", "surfaces": [fresh[0]["ref"]]}
            result["created"].append({"role": role, "ref": fresh[0]["ref"], "id": fresh[0]["id"], "focus": False})
            surfaces = after_surfaces
        save(state_path, state)
        result["status"] = "created" if result["created"] else "bound"
    print(json.dumps(result, sort_keys=True))
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        raise SystemExit(2)
