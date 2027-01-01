"""Evaluate incident eligibility against a durable, per-run audit journal."""
import hashlib
import json
import re

def evidence(reg, result):
    if not isinstance(reg, dict):
        return False
    check = reg.get("reproduction")
    if not isinstance(check, dict) or check.get("result") != result:
        return False
    values = [reg.get("journey_id"), reg.get("baseline_evidence_ref"),
              reg.get("current_evidence_ref"), check.get("evidence_ref")]
    return (all(isinstance(x, str) and x.strip() == x and x for x in values)
            and len(set(values[1:])) == 3)

def confirmed_regression(reg):
    return (evidence(reg, "reproduced") and reg.get("verdict") == "confirmed"
            and isinstance(reg.get("cause"), str) and bool(reg["cause"].strip())
            and reg.get("recommendation") == "invoke_harness_fix")

def regression_fingerprint(reg, rows, run=""):
    identity = (reg["journey_id"], reg["baseline_evidence_ref"])
    generation = sum(r.get("event") == "regression_recovery_verified"
                     and (r.get("journey_id"), r.get("baseline_evidence_ref")) == identity
                     for r in rows)
    raw = json.dumps([run, *identity, generation], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()

def attempts(rows, key):
    return [r for r in rows if r.get("fingerprint") == key
            and r.get("event") in ("harness_fix_delivery", "harness_fix_intent", "repair_reconciled")]

def accepted(rows, key):
    """A durable inbox acknowledgement survives interruption before delivery logging."""
    return any((r.get("event") == "hook_receipt" and r.get("intent") == "/harness --fix " + key
                and r.get("state") in ("queued", "delivered", "read"))
               or (r.get("event") == "harness_fix_delivery" and r.get("fingerprint") == key
                   and r.get("status") == "sent") for r in rows)

def should_dispatch_fix(rows, key):
    log = attempts(rows, key)
    count = sum(r["event"] == "harness_fix_intent" for r in log)
    if not log:
        return True
    return not accepted(rows, key) and count < 3 and (log[-1].get("status") == "failed"
                          or log[-1].get("outcome") == "not_delivered")

# Operator contract: require both design reviews and proof of the whole failure pattern.
REVIEWS = ("proposal_ponytail", "proposal_cs", "final_ponytail", "final_cs")
PATTERN = ("related_red_ref", "related_green_ref", "control_ref", "protected_ref")
OBSERVATIONS = ("current_evidence_ref", "evidence_ref", "ref", *PATTERN)

def distinct(values):
    return all(isinstance(v, str) and v and v == v.strip() for v in values) and len(set(values)) == len(values)

def git_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", value)

def reviewed(result, target):
    q = result.get("quality")
    if not isinstance(q, dict) or q.get("verdict") != "pass" or not isinstance(target, dict):
        return False
    deployment = target.get("deployment")
    revision = target.get("source") if deployment is None else (
        deployment.get("candidate") if isinstance(deployment, dict) else None)
    return (git_id(revision) and q.get("revision") == revision
            and distinct([q.get(k) for k in REVIEWS])
            and all(type(q.get(k)) is int and q[k] >= 0 for k in ("prod_added", "prod_deleted")))

def references(items):
    """Recognize evidence fields independently of the surrounding schema."""
    if isinstance(items, list):
        for item in items:
            yield from references(item)
    elif isinstance(items, dict):
        for key,value in items.items():
            if key in OBSERVATIONS and isinstance(value,str) and value.strip():
                yield value.strip()
            else:
                yield from references(value)

def fixed_refs(batch):
    """These receipts may persist, but never substitute for another evidence role."""
    target = (batch.get("target") or {}).get("deployment")
    quality = batch.get("report", {}).get("quality")
    fields = {"baseline:" + k: v for k,v in batch.get("protected", {}).items()}
    if isinstance(quality, dict):
        for k in REVIEWS:
            fields[json.dumps([k, quality.get("revision") if k.startswith("final_") else None])] = quality.get(k)
    if isinstance(target, dict):
        fields.update((k, target.get(k)) for k in ("scope_ref", "policy_ref"))
        for k in ("authority", "readiness"):
            if isinstance(target.get(k), dict):
                receipt = target[k]
                fields[json.dumps([k, receipt.get("kind"), receipt.get("revision")])] = receipt.get("ref")
    return {k:v.strip() for k,v in fields.items() if isinstance(v,str) and v.strip()}

def inventory_refs(base):
    import roles
    target = base / "target.json"
    journeys = base / "journeys.json"
    return fixed_refs({"protected": roles.read(journeys) if journeys.is_file() else {},
                       "target": {"deployment": roles.read(target) if target.is_file() else None}})


def owners(rows, inventory=None):
    """First use wins. A later rejection can neither erase nor reassign a receipt."""
    used = {ref:role for role,ref in (inventory or {}).items()}
    for row in rows:
        event = row.get("event")
        if event in ("incident_intent", "incident_reference", "observer_error", "repair_reconciled"):
            used.setdefault(row["evidence" if event == "repair_reconciled" else "ref"], "repair")
        elif event in ("repair_receipt_conflict","repair_conflict_resolved"):
            if isinstance(row.get("evidence"),str):
                used.setdefault(row["evidence"].strip(), "repair")
        elif event == "incident_closed":
            for ref in row["proof"].values():
                used.setdefault(ref, "repair")
        if event not in ("batch", "audit", "rejected"):
            continue
        # The inventory predates its own observation, even on the first rejected audit.
        for role, ref in fixed_refs(row).items():
            used.setdefault(ref, role)
        for ref in (*row.get("references", []), *references(row.get("report", {}))):
            used.setdefault(ref, "observation")
    return used

def independent(batch, rows):
    fields = fixed_refs(batch)
    current = set(fields.values())
    used = owners(rows)
    return (len(current) == len(fields) and not current.intersection(references(batch["report"]))
            and all(used.get(ref, role) == role for role,ref in fields.items()))

def fresh(reg, rows):
    return set(references(reg)).isdisjoint(owners(rows))

def verified_recovery(reg, rows, key):
    if not (evidence(reg, "not_reproduced") and reg.get("verdict") == "not_confirmed"
            and reg.get("recommendation") is None):
        return False
    log = attempts(rows, key)
    proof = reg.get("pattern")
    if not (log and log[-1]["event"] == "repair_reconciled" and log[-1].get("outcome") == "completed"
            and isinstance(proof, dict) and proof.get("fingerprint") == key and proof.get("verdict") == "pass"):
        return False
    refs = [proof.get(k) for k in PATTERN]
    return (distinct(refs + [reg["baseline_evidence_ref"],reg["current_evidence_ref"],
                             reg["reproduction"]["evidence_ref"]])
            and fresh(reg, rows))

def handle(reg, rows, emit, send, run="", *, review_ok=False):
    red = confirmed_regression(reg)
    green = (evidence(reg, "not_reproduced") and reg.get("verdict") == "not_confirmed"
             and reg.get("recommendation") is None)
    if not (red or green) or not fresh(reg, rows):
        return "insufficient evidence"
    key = regression_fingerprint(reg, rows, run)
    log = attempts(rows, key)
    fields = dict(fingerprint=key, journey_id=reg["journey_id"],
                  baseline_evidence_ref=reg["baseline_evidence_ref"],
                  current_evidence_ref=reg["current_evidence_ref"],
                  reproduction_ref=reg["reproduction"]["evidence_ref"])
    if green:
        if not log:
            return "no regression"
        if not review_ok or not verified_recovery(reg, rows, key):
            return "unresolved incident"
        emit("regression_recovery_verified", **fields)
        return "recovery verified"
    if not should_dispatch_fix(rows, key):
        return "existing incident"
    fields["attempt"] = 1 + sum(r["event"]=="harness_fix_intent" for r in log)
    emit("harness_fix_intent", **fields)
    try:
        status = send(key)
    except Exception:
        status = "unverified"
    if status not in ("sent", "unverified", "failed"):
        status = "unverified"
    emit("harness_fix_delivery", status=status, **fields)
    if status == "failed" and sum(r["event"]=="harness_fix_intent" for r in log) >= 2:
        emit("harness_fix_blocked", **fields)
    return status
