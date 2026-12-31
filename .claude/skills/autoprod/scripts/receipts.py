"""Reconcile repair attempts and retain contradictions across file replacements."""
import hashlib
import json

import regression
import roles
from journal import history, write_event


class Conflict(RuntimeError):
    def __init__(self, receipt):
        super().__init__("repair completion conflicts with failed delivery")
        self.receipt = receipt

    def record(self, base):
        r = self.receipt
        digest = hashlib.sha256(json.dumps(r, sort_keys=True).encode()).hexdigest()
        write_event(base, "repair_receipt_conflict", fingerprint=r["fingerprint"],
                    attempt=r["attempt"], evidence=r.get("evidence"), digest=digest)


def consumed(base):
    """A retry replaces the current receipt but never erases a failed attempt."""
    pending = {}
    for row in history(base):
        key, event = row.get("fingerprint"), row["event"]
        if event == "regression_recovery_verified":
            pending.pop(key, None)
        elif event == "harness_fix_intent":
            pending.setdefault(key, {"failed":set()}).pop("current", None)
        elif key in pending:
            if event == "repair_reconciled":
                pending[key]["current"] = row
            if event == "harness_fix_delivery" and row["status"] == "failed":
                pending[key]["failed"].add(row["attempt"])
    return pending


def read_receipt(base, key, state):
    path = base/"reconciled"/(key+".json")
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return None
    receipt = roles.read(path)
    if (not isinstance(receipt,dict) or receipt.get("fingerprint") != key
            or type(receipt.get("attempt")) is not int):
        return None
    if receipt["attempt"] in state["failed"] and receipt.get("outcome") == "completed":
        raise Conflict(receipt)
    return receipt


def check_receipts(base, pending):
    """Final probe under journal lock. The caller records conflicts after unlocking."""
    for key,state in pending.items():
        receipt = read_receipt(base,key,state)
        row = state.get("current")
        if row and (not receipt or any(receipt.get(k)!=row[k] for k in ("attempt","outcome","evidence"))):
            raise RuntimeError("reconciled receipt changed")


def resolve(base, key, rows):
    pending = None
    for row in rows:
        if row.get("fingerprint") != key:
            continue
        if row["event"] == "repair_receipt_conflict":
            pending = row
        elif row["event"] == "repair_conflict_resolved" and pending and row["digest"] == pending["digest"]:
            pending = None
    if not pending:
        return
    path = base/"reconciled"/(key+".resolution.json")
    record = roles.read(path) if path.is_file() and not path.is_symlink() and not path.parent.is_symlink() else {}
    ref = record.get("evidence") if isinstance(record,dict) else None
    if (not regression.distinct([ref]) or record.get("digest") != pending["digest"]
            or record.get("outcome") != "not_delivered"
            or ref in regression.owners(rows,regression.inventory_refs(base))):
        raise RuntimeError("receipt conflicts require independent resolution")
    write_event(base,"repair_conflict_resolved",fingerprint=key,digest=pending["digest"],
                attempt=pending["attempt"],evidence=ref)


def reconcile(base):
    for key,state in consumed(base).items():
        rows = history(base)
        resolve(base,key,rows)
        log = regression.attempts(rows,key)
        try:
            receipt = read_receipt(base,key,state)
        except Conflict as exc:
            exc.record(base)
            raise RuntimeError(str(exc)) from exc
        except (ValueError,OSError):
            continue
        if not receipt or "current" in state:
            continue
        attempt = log[-1]["attempt"]
        if receipt["attempt"] != attempt:
            continue
        if receipt.get("outcome") == "not_delivered" and regression.accepted(rows,key):
            continue
        proof = receipt.get("evidence")
        if (receipt.get("outcome") in ("completed","not_delivered") and regression.distinct([proof])
                and proof not in regression.owners(history(base),regression.inventory_refs(base))):
            write_event(base,"repair_reconciled",fingerprint=key,attempt=attempt,
                        outcome=receipt["outcome"],evidence=proof)
            if (attempt==3 and receipt["outcome"]=="not_delivered"
                    and not any(r.get("event")=="harness_fix_blocked" and r.get("fingerprint")==key for r in rows)):
                write_event(base,"harness_fix_blocked",fingerprint=key,attempt=attempt)
