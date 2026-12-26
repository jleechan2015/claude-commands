"""Evaluate incident eligibility against a durable, per-run audit journal."""
import hashlib
import json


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


def should_dispatch_fix(rows, key):
    log = attempts(rows, key)
    count = sum(r["event"] == "harness_fix_intent" for r in log)
    if not log:
        return True
    return count < 3 and (log[-1].get("status") == "failed"
                          or log[-1].get("outcome") == "not_delivered")


def references(items):
    """Recognize evidence fields independently of the surrounding schema."""
    if isinstance(items, list):
        for item in items:
            yield from references(item)
    elif isinstance(items, dict):
        for key,value in items.items():
            if key in ('current_evidence_ref','evidence_ref') and isinstance(value,str) and value.strip():
                yield value.strip()
            else:
                yield from references(value)


def fresh(reg, rows):
    current = set(references([reg]))
    for row in rows:
        if row.get("event") == "audit":
            if current.intersection(references(row.get("report",{}).get("regressions"))):
                return False
        if row.get("event") == "rejected" and current.intersection(row["references"]):
            return False
    return True


def verified_recovery(reg, rows, key):
    if not (evidence(reg, "not_reproduced") and reg.get("verdict") == "not_confirmed"
            and reg.get("recommendation") is None):
        return False
    log = attempts(rows, key)
    return bool(log and log[-1]["event"] == "repair_reconciled" and fresh(reg, rows))


def handle(reg, rows, emit, send, run=""):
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
        if not verified_recovery(reg, rows, key):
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
