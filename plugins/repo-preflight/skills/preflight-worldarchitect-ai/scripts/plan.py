"""Advisory WorldAI PR checks. Reads local Git state, never executes a gate."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess


def git(*args):
    return subprocess.check_output(["git", "--no-optional-locks", *args])


def paths(*args):
    return {os.fsdecode(p) for p in git(*args).split(b"\0") if p}


def gates(path):
    yield "scope", "Writer: compare planned and actual scope, confirm ownership, risk and spec"
    yield "review", "Independent reviewers: assess full diff and original SHA-bound evidence"
    yield "ci", "One watcher: verify required checks and conflicts at final head"
    if path.startswith(("docs/", "mvp_site/tests/", "tests/")):
        yield "coverage", "Review changed claims and assertions against behavior"
    elif path.startswith(("mvp_site/", "testing_mcp/schema/")):
        yield "contract", "python3 scripts/validate_prompt_tool_contracts.py"
        if path == "mvp_site/narrative_response_schema.py":
            yield "hash", "Refresh stale hashes with scripts/validate_prompt_tool_contracts.py --update and inspect the diff"
        yield "tests", "Run affected tests and record command, SHA and results"
        if path.startswith(("mvp_site/prompts/", "mvp_site/schemas/")):
            yield "audit", "Run prompt-conflict-audit and publish exact-head receipt before CI"
        if path.startswith("mvp_site/prompts/"):
            yield "twins", "Check prompt twins and run scripts/check_prompt_twin_pairing.py"
        if path.endswith((".py", ".json", ".md")):
            yield "registration", (
                "python3 -m pytest mvp_site/tests/test_gemini_served_schema_acceptance.py "
                "mvp_site/tests/test_gemini_schema_acceptance_manifest.py"
            )
            yield "schema_version", (
                "python3 -m pytest mvp_site/tests/test_level_up_causal_evidence.py "
                "-k test_schema_version_is_pinned_to_the_schema_set"
            )
            yield "model", ("Decide if served schema changes. Register dynamic enums/bounds and "
                            "prepare testing_mcp/schema/gemini_response_schema_acceptance.py --changed-only --run-dir <new-dir> before authorized calls")
            yield "proof", ("Predeclare boundary input/output and persistence readback. "
                            "Capture first real exchange privately, sanitize and checksum")
        if path.startswith(("mvp_site/static/", "mvp_site/templates/", "mvp_site/frontend_v1/")):
            yield "visual", "Plan user story and matched visual evidence"
    else:
        yield "manual", "Unknown scope: resolve applicable repository checks before readiness"


def plan(base, intended, prior):
    base = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").decode().strip()
    head = git("rev-parse", "HEAD").decode().strip()
    ancestor = git("merge-base", base, head).decode().strip()
    diff = ("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z")
    actual = (paths(*diff, ancestor, head, "--") | paths(*diff, "--cached", head, "--")
              | paths(*diff, "--") | paths("ls-files", "--others", "--exclude-standard", "-z"))
    chosen = set(actual)
    for name in intended:
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError("intended paths must be repository-relative")
        chosen.add(str(path))
    checks = {}
    for name in sorted(chosen or {"<unknown>"}):
        for key, instruction in gates(name):
            checks.setdefault(key, {"action": instruction, "paths": []})["paths"].append(name)
    # Dirty plans always need review. Use Git object IDs for committed files.
    dirty = bool(git("status", "--porcelain=v1", "-z", "--untracked-files=all"))
    for key, check in checks.items():
        versions = git("--literal-pathspecs", "ls-tree", "-z", head, "--", *check["paths"])
        check["fingerprint"] = hashlib.sha256(base.encode() + versions + json.dumps(check).encode()).hexdigest()
    changed = [
        key for key, check in checks.items()
        if dirty or prior.get("dirty", True)
        or prior.get("checks", {}).get(key) != check
        or (key in {"review", "ci"} and prior.get("head") != head)
    ]
    return {"base": base, "head": head, "dirty": dirty, "actual": sorted(actual),
            "checks": checks, "new_or_invalidated": changed,
            "removed_reassess": sorted(set(prior.get("checks", {})) - checks.keys()),
            "advisory_only": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--intend", action="append", default=[])
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    previous = json.loads(args.previous.read_text()) if args.previous else {}
    os.chdir(os.fsdecode(git("rev-parse", "--show-toplevel").rstrip(b"\n")))
    print(json.dumps(plan(args.base, args.intend, previous), indent=2))
