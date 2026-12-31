"""Run-scoped /harness --fix dispatch and evidence-gated incident closure."""
import fcntl
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import journal
import regression

FIELDS = ("red", "cause", "fix", "green", "related", "control", "independent", "protected")

def repo_root(cwd=None):
    result = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                            capture_output=True, text=True, check=True, timeout=10)
    return Path(result.stdout.strip()).resolve()
def unresolved(rows):
    open_keys = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        event, key = row.get("event"), row.get("fingerprint")
        if not isinstance(key, str) or not key:
            continue
        if event == "incident_intent":
            open_keys.add(key)
        elif event == "incident_closed":
            open_keys.discard(key)
    return open_keys | {row['ref'] for row in journal.orphan_observer_errors(rows)}
def _lock(base):
    base = Path(base)
    if base.is_symlink() or not base.is_dir():
        raise ValueError("run directory must be a real directory")
    fd = os.open(base / "incidents.lock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd
def _identity(c):
    configured = Path(c["repo"]).resolve(strict=True)
    actual = repo_root()
    endpoint = c["endpoint"]
    if not configured.is_dir() or actual != configured or Path(endpoint["repo"]).resolve(strict=True) != configured:
        raise ValueError("incident repository identity mismatch")
    return str(configured)
def _active(base, c):
    if (Path(base) / "STOP").exists():
        raise RuntimeError("run stopped")
    if not isinstance(c.get("until"), (int, float)) or time.time() >= c["until"]:
        raise RuntimeError("run expired")

def _source_key(source):
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source key is required")
    return hashlib.sha256(source.strip().encode()).hexdigest()

def _fingerprint(base, repo, endpoint, c, source, ref, generation):
    payload = [str(Path(base).resolve()), repo, endpoint, c.get("uuid"), c.get("started"), source, ref, generation]
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()

def report(base, c, source, ref, send):
    source_key = _source_key(source)
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError("incident evidence reference is required")
    ref=ref.strip()
    fd = _lock(base)
    try:
        _active(base, c)
        repo = _identity(c)
        endpoint = c["endpoint"]
        rows = journal.history(base)
        open_keys = unresolved(rows)
        intents = [r for r in rows if r.get("event") == "incident_intent" and r.get("fingerprint") in open_keys]
        for intent in reversed(intents):
            if intent.get("source_key") == source_key:
                if ref != intent.get("ref") and not any(r.get("event") == "incident_reference" and
                        r.get("fingerprint") == intent["fingerprint"] and r.get("ref") == ref for r in rows):
                    journal.write_event(base, "incident_reference", fingerprint=intent["fingerprint"], ref=ref)
                return intent["fingerprint"]
        generation = sum(r.get("event") == "incident_intent" and r.get("source_key") == source_key for r in rows)
        key = _fingerprint(base, repo, endpoint, c, source_key, ref, generation)
        fields = dict(fingerprint=key, source_key=source_key, ref=ref,
                      repo=repo, endpoint=endpoint, epoch=c.get("started"))
        def attempt():
            _active(base, c)
            if _identity(c) != repo:
                raise ValueError("incident repository changed")
            import delivery
            def before_effect():
                _active(base, c)
                if _identity(c) != repo or delivery.endpoint(c) != endpoint:
                    raise RuntimeError("coordinator changed")
            status = send(base, dict(c, before_effect=before_effect), key)
            _active(base, c)
            if _identity(c) != repo:
                raise ValueError("incident repository changed")
            return status
        journal.dispatch_repair(lambda event, **values: journal.write_event(base,event,**values),
                                attempt, "incident_intent", "incident_delivery", fields,
                                {"fingerprint":key})
        return key
    finally:
        os.close(fd)

def replay_pending(base, c, send):
    # Only observations that never acquired an intent are eligible for recovery.
    for row in journal.orphan_observer_errors(journal.history(base)):
        if row.get("source"):
            try:
                report(base, c, row["source"], row["ref"], send)
            except Exception:
                continue  # The durable orphan stays pending; never treat it as a green audit.

def pending(base):
    return unresolved(journal.history(base))

def close(base, c, key, proof, before_commit=None):
    if not isinstance(key, str) or not key:
        raise ValueError("incident fingerprint is required")
    if not isinstance(proof, dict) or any(not isinstance(proof.get(k), str) or not proof[k].strip() for k in FIELDS):
        raise ValueError("complete incident evidence is required")
    values = [proof[k].strip() for k in FIELDS]
    if len(set(values)) != len(values):
        raise ValueError("incident evidence references must be distinct")
    fd = _lock(base)
    try:
        _active(base, c)
        repo = _identity(c)
        rows = journal.history(base)
        if key not in unresolved(rows):
            raise ValueError("incident is not pending")
        intents = [row for row in rows if row.get("event")=="incident_intent" and row["fingerprint"]==key]
        if not intents: raise ValueError("incident has no recorded intent")
        intent, = intents
        if (intent["repo"], intent["endpoint"], intent["epoch"]) != (repo, c["endpoint"], c.get("started")):
            raise ValueError("incident owner changed")
        inventory = regression.inventory_refs(base)
        prior = regression.owners(rows, inventory)
        if any(value in prior for value in values):
            raise ValueError("incident evidence was already used")
        def validate():
            _active(base, c)
            if _identity(c) != repo: raise ValueError("incident repository changed")
            if before_commit: before_commit()
            if inventory != regression.inventory_refs(base):
                raise ValueError("incident inventory changed")
            _active(base,c)
        journal.write_events(base, [dict(event="incident_closed", fingerprint=key,
                                         proof={k: proof[k].strip() for k in FIELDS})], validate)
        return key
    finally:
        os.close(fd)

def main(argv=None):
    import delivery
    import roles
    import runtime

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument("action", choices=("report", "close"))
    parser.add_argument("values", nargs="+")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,70}", args.run):
        raise ValueError("unsafe run id")
    if len(args.values) != 2:
        raise ValueError("report needs SOURCE REF; close needs KEY PROOF_FILE")
    base = runtime.root / args.run
    if base.is_symlink() or not (base / "run.json").is_file():
        raise ValueError("unknown run")
    c = roles.read(base / "run.json")
    runtime.check_window(c)
    with (base / "audit.lock").open("a") as audit:
        fcntl.flock(audit, fcntl.LOCK_EX)
        if not runtime.active(base, c):
            raise RuntimeError("run stopped or expired")
        with roles.ownership(base, c):
            if args.action == "report":
                key = report(base, c, args.values[0], args.values[1], delivery.send_repair)
                result = {"status": "pending", "fingerprint": key}
            else:
                runtime.check_endpoint(c)
                proof = roles.read(Path(args.values[1]).resolve(strict=True))
                key = close(base, c, args.values[0], proof, lambda: runtime.check_endpoint(c))
                result = {"status": "closed", "fingerprint": key}
    print(json.dumps(result, sort_keys=True))
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        raise SystemExit(2)
