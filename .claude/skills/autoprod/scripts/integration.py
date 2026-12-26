"""Check separate policy, readiness and authority receipts at each delivery step."""
from regression import distinct, fresh, independent, git_id as revision

STEPS = ("plan", "preflight", "landed", "smoke")
SCOPE = ("base", "route", "requires_human", "policy_ref", "scope_ref", "corrects")
SUCCESS = ("clear", "repair plan verified", "repair preflight verified")


def previous(rows, step):
    """A newer failed or interrupted check supersedes the previous decision."""
    for row in reversed(rows):
        if row.get("slot") not in STEPS[:STEPS.index(step)+1] or row["event"] not in ("boundary_started","audit","batch","rejected"):
            continue
        if row["slot"] == step and row.get("status") in SUCCESS:
            return row["target"]["deployment"]
        break
    return None


# User requirement: catch errors upstream and verify both sides of integration.
def conflict(batch, rows):
    """No repair or clearance can rely on contradictory target or evidence identities."""
    target = (batch.get("target") or {}).get("deployment")
    report = batch["report"]
    quality = report.get("quality")
    subject = target.get("candidate") if isinstance(target,dict) else None
    if subject is None:
        subject = (batch.get("target") or {}).get("source")
    if isinstance(quality,dict) and "revision" in quality and (
            not revision(subject) or quality["revision"] != subject):
        return "contradictory review revision"
    if not independent(batch, rows):
        return "conflicting evidence roles"
    if "integration" in report:
        proof = report["integration"]
        if not isinstance(target, dict) or not isinstance(proof, dict) or proof.get("verdict") != "pass":
            return "unverified integration"
        if (target.get("route") not in ("direct","pr") or not revision(target.get("base"))
                or type(target.get("requires_human")) is not bool
                or proof.get("requires_human") is not target["requires_human"]
                or any(proof.get(k) != target.get(k) for k in (*SCOPE, "candidate", "landed"))
                or not distinct([target.get("policy_ref"), target.get("scope_ref"), proof.get("ref")])
                or not fresh(proof, rows)):
            return "policy, scope, revision or audit reference mismatch"
    if isinstance(target, dict) and "landed" in target:
        landed = target["landed"]
        if (not revision(landed) or landed == target.get("base")
                or (target.get("route") == "direct" and landed != target.get("candidate"))
                or previous(rows,"preflight") != {k:v for k,v in target.items() if k != "landed"}):
            return "unverified landing"
        if batch["slot"] != "landed" and previous(rows,"landed") != target:
            return "missing or changed landing audit"
    return None


def failed_landing(rows):
    """Return the latest unresolved attempt, including interrupted and rejected landings."""
    for row in reversed(rows):
        if row.get("slot") != "landed" or row["event"] not in ("boundary_started","batch","audit","rejected"):
            continue
        if row.get("status") == "clear":
            return None
        if row.get("batch") and not row.get("target"):
            return next((b for b in reversed(rows) if b.get("event") == "batch"
                         and b["batch"] == row["batch"]), row)
        return row
    return None


def correction(target, failed):
    """The writer and independent auditor must identify the same recorded failed delivery."""
    if not failed or not isinstance(target,dict) or not failed.get("batch"):
        return False
    old = (failed.get("target") or {}).get("deployment")
    return (isinstance(old,dict) and target.get("corrects") == failed["batch"]
            and revision(old.get("landed")) and target.get("base") == old["landed"]
            and target.get("route") == old.get("route")
            and (not old.get("requires_human") or target.get("requires_human") is True))


def problem(batch, rows, reviewed):
    step = batch["slot"]
    failed = failed_landing(rows)
    if step != "landed" and failed:
        if step not in ("plan","preflight") or not correction((batch.get("target") or {}).get("deployment"),failed):
            return "unresolved landing"
    if step not in STEPS:
        return None
    if "integration" not in batch["report"]:
        return "missing integration audit"
    target = batch["target"]["deployment"]
    if step in ("plan","preflight") and "corrects" in target and not failed:
        return "no matching failed landing"
    if step == "plan":
        return None
    if not reviewed:
        return "missing or failed code review"
    candidate = target.get("candidate")
    if not revision(candidate) or candidate == target["base"]:
        return "missing or unchanged candidate"
    if step == "preflight":
        plan = previous(rows, "plan")
        if not plan or any(plan.get(k) != target.get(k) for k in SCOPE) or "landed" in target:
            return "missing or changed plan"
        grant = target.get("authority")
        allowed = ("human",) if target["requires_human"] else ("human", "standing")
        if (not isinstance(grant, dict) or grant.get("kind") not in allowed
                or grant.get("revision") != candidate or not distinct([grant.get("ref")])):
            return "missing or mismatched integration authority"
        if target["route"] == "pr":
            stamp = target.get("readiness")
            if (not isinstance(stamp, dict) or stamp.get("stage") != "FINAL_READY"
                    or stamp.get("revision") != candidate or not distinct([stamp.get("ref")])):
                return "missing or mismatched final PR readiness"
        return None
    return None if "landed" in target else "missing landed revision"


def decision(batch, rows, problem, statuses, pending, recoveries):
    """Allow narrowly scoped repair work while retaining incidents until a fresh landing."""
    step = batch["slot"]
    valid = all(s in ("no regression","recovery verified") for s in statuses)
    if step in ("plan","preflight") and failed_landing(rows):
        recoveries.clear()
        if not problem and step == "plan" and "insufficient evidence" not in statuses:
            return "repair plan verified"
        if not problem and step == "preflight" and valid and not pending:
            return "repair preflight verified"
    if pending:
        return "pending repair: " + ", ".join(statuses)
    if not valid:
        return "insufficient evidence"
    return problem or "clear"
