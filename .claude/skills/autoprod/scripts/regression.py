"""Convert a comparable, independently reproduced failure into one durable repair."""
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


def regression_fingerprint(reg, rows):
    # New measurements must not create new incidents until verified recovery.
    identity = (reg["journey_id"], reg["baseline_evidence_ref"])
    generation = sum(r.get("event") == "regression_recovery_verified"
                     and (r.get("journey_id"), r.get("baseline_evidence_ref")) == identity
                     for r in rows)
    return hashlib.sha256(json.dumps([*identity, generation]).encode()).hexdigest()


def attempts(rows, key):
    return [r for r in rows if r.get("fingerprint") == key
            and r.get("event") in ("harness_fix_delivery", "harness_fix_intent")]


def should_dispatch_fix(rows, key):
    log = attempts(rows, key)
    # An orphan intent may already have reached the coordinator.
    return (len(log) < 6 and len(log) % 2 == 0 and
            all(row["event"] == "harness_fix_intent" if i % 2 == 0 else
                row["event"] == "harness_fix_delivery" and row.get("status") == "failed"
                for i, row in enumerate(log)))


def verified_recovery(reg, rows, key):
    if not (evidence(reg, "not_reproduced") and reg.get("verdict") == "not_confirmed"
            and reg.get("recommendation") is None and key == regression_fingerprint(reg, rows)):
        return False
    log = attempts(rows, key)
    reconciled = any(r.get("event") == "repair_reconciled" and r.get("fingerprint") == key
                     for r in rows)
    if not reconciled:
        return False
    used = {ref for row in rows for ref in
            (row.get("current_evidence_ref"), row.get("reproduction_ref"))}
    # Current report was appended last among audits. Evidence cannot be recycled across incidents.
    audits = [x for x in rows if x.get("event") == "audit"]
    for audit in audits[:-1]:
        data = audit["report"]
        for prior in data.get("regressions", [data.get("regression")]) or []:
            if isinstance(prior, dict) and prior.get("journey_id") == reg["journey_id"]:
                for ref in [prior.get("current_evidence_ref"), (prior.get("reproduction") or {}).get("evidence_ref")
                            if isinstance(prior.get("reproduction"),dict) else None]:
                    if isinstance(ref, str): used.add(ref)
    return bool(log and reg["current_evidence_ref"] not in used
                and reg["reproduction"]["evidence_ref"] not in used)


def handle(reg, rows, emit, send):
    if not (confirmed_regression(reg) or evidence(reg, "not_reproduced")):
        return "insufficient evidence"
    key = regression_fingerprint(reg, rows)
    fields = dict(fingerprint=key, journey_id=reg["journey_id"],
                  baseline_evidence_ref=reg["baseline_evidence_ref"],
                  current_evidence_ref=reg["current_evidence_ref"],
                  reproduction_ref=reg["reproduction"]["evidence_ref"])
    if verified_recovery(reg, rows, key):
        emit("regression_recovery_verified", **fields)
        return "recovery verified"
    if not confirmed_regression(reg):
        if attempts(rows, key) or reg.get("verdict") != "not_confirmed" or reg.get("recommendation"):
            return "insufficient evidence"
        return "no regression"
    if any(r.get('event')=='repair_reconciled' and r.get('fingerprint')==key for r in rows):
        return 'awaiting fresh verification'
    if not should_dispatch_fix(rows, key):
        return "existing incident"
    emit("harness_fix_intent", **fields)
    try:
        status = send(key)
    except Exception:
        # A transport exception does not prove non-delivery.
        status = "unverified"
    if status not in ("sent", "unverified", "failed"):
        status = "unverified"
    emit("harness_fix_delivery", status=status, **fields)
    if status == "failed" and len(attempts(rows, key)) >= 4:
        emit("harness_fix_blocked", **fields)
    return status
