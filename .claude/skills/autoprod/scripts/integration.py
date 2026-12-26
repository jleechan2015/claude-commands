"""Check separate policy, readiness and authority receipts at each delivery step."""
import re

from regression import REVIEWS, distinct

STEPS = ("plan", "preflight", "landed", "smoke")
SCOPE = ("base", "route", "requires_human", "policy_ref", "scope_ref")


def revision(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", value)


def previous(rows, step):
    """A newer failed or interrupted check supersedes the previous decision."""
    for row in reversed(rows):
        if row.get("slot") not in STEPS[:STEPS.index(step)+1] or row["event"] not in ("audit","batch","rejected"):
            continue
        if row["slot"] == step and row.get("status") == "clear":
            return row["target"]["deployment"]
        break
    return None


# User requirement: catch errors upstream and verify both sides of integration.
def problem(batch, rows, reviewed):
    step = batch["slot"]
    if step not in STEPS:
        return None
    target = (batch.get("target") or {}).get("deployment")
    proof = batch["report"].get("integration")
    if not isinstance(target, dict) or not isinstance(proof, dict) or proof.get("verdict") != "pass":
        return "missing or failed integration audit"
    if (target.get("route") not in ("direct", "pr") or not revision(target.get("base"))
            or type(target.get("requires_human")) is not bool
            or proof.get("requires_human") is not target["requires_human"]
            or any(proof.get(k) != target.get(k) for k in (*SCOPE, "candidate", "landed"))):
        return "policy, scope or revision mismatch"
    refs = [target.get("policy_ref"), target.get("scope_ref"), proof.get("ref")]
    if not distinct(refs) or any(r["event"] == "audit" and isinstance(p := r.get("report", {}).get("integration"), dict)
                                and p.get("ref") == proof["ref"] for r in rows):
        return "missing or reused integration evidence"
    if step == "plan":
        return None
    if not reviewed:
        return "missing or failed code review"
    candidate = target.get("candidate")
    if not revision(candidate) or candidate == target["base"]:
        return "missing or unchanged candidate"
    if step == "preflight":
        plan = previous(rows, "plan")
        if not plan or any(plan.get(k) != target[k] for k in SCOPE) or "landed" in target:
            return "missing or changed plan"
        refs.extend(batch["report"]["quality"][k] for k in REVIEWS)
        grant = target.get("authority")
        allowed = ("human",) if target["requires_human"] else ("human", "standing")
        if (not isinstance(grant, dict) or grant.get("kind") not in allowed
                or grant.get("revision") != candidate or not distinct(refs + [grant.get("ref")])):
            return "missing or mismatched integration authority"
        if target["route"] == "pr":
            stamp = target.get("readiness")
            if (not isinstance(stamp, dict) or stamp.get("stage") != "FINAL_READY"
                    or stamp.get("revision") != candidate or not distinct(refs + [grant["ref"], stamp.get("ref")])):
                return "missing or mismatched final PR readiness"
        return None
    landed = target.get("landed")
    if not revision(landed) or landed == target["base"] or (target["route"] == "direct" and landed != candidate):
        return "unexpected landed revision"
    if step == "landed":
        if previous(rows, "preflight") != {k:v for k,v in target.items() if k != "landed"}:
            return "missing or changed preflight"
    elif previous(rows, "landed") != target:
        return "missing or changed landing audit"
    return None
