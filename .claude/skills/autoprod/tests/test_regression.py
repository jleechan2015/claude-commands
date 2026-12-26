import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import regression as r


def report(**overrides):
    value = {
        "verdict": "confirmed",
        "journey_id": "journey-a",
        "baseline_evidence_ref": "baseline-1",
        "current_evidence_ref": "current-1",
        "reproduction": {"result": "reproduced", "evidence_ref": "repro-1"},
        "cause": "Journey fails after the current change",
        "recommendation": "invoke_harness_fix",
    }
    value.update(overrides)
    return value


class Regression(unittest.TestCase):
    def test_confirmed_regression_requires_comparison_and_independent_reproduction(self):
        self.assertTrue(r.confirmed_regression(report()))
        self.assertFalse(r.confirmed_regression(report(current_evidence_ref=None)))
        self.assertFalse(r.confirmed_regression(report(
            reproduction={"result": "not_run", "evidence_ref": None}
        )))
        self.assertFalse(r.confirmed_regression(report(recommendation=None)))

    def test_fix_intent_deduplicates_ambiguous_delivery_and_caps_explicit_retries(self):
        key = r.regression_fingerprint(report(), [])
        rows = [{"event": "harness_fix_intent", "fingerprint": key}]
        self.assertFalse(r.should_dispatch_fix(rows, key))

        rows.append({"event": "harness_fix_delivery", "fingerprint": key, "status": "failed"})
        self.assertTrue(r.should_dispatch_fix(rows, key))
        rows.extend([
            {"event": "harness_fix_intent", "fingerprint": key},
            {"event": "harness_fix_delivery", "fingerprint": key, "status": "failed"},
            {"event": "harness_fix_intent", "fingerprint": key},
            {"event": "harness_fix_delivery", "fingerprint": key, "status": "failed"},
        ])
        self.assertFalse(r.should_dispatch_fix(rows, key))

    def test_only_later_comparable_reproduction_can_record_recovery(self):
        initial = report()
        key = r.regression_fingerprint(initial, [])
        rows = [{"event": "harness_fix_intent", "fingerprint":key},
                {"event": "harness_fix_delivery", "fingerprint":key, "status":"sent"},
                {"event": "repair_reconciled", "fingerprint":key, "outcome":"completed"}]
        recovered = report(
            verdict="not_confirmed",
            current_evidence_ref="current-green",
            reproduction={"result": "not_reproduced", "evidence_ref": "repro-green"},
            recommendation=None,
        )
        self.assertTrue(r.verified_recovery(recovered, rows, key))
        self.assertFalse(r.verified_recovery(report(verdict="insufficient_evidence"), rows, key))
        self.assertFalse(r.verified_recovery(report(
            verdict="not_confirmed",
            reproduction={"result": "not_reproduced", "evidence_ref": None},
            recommendation=None,
        ), rows, key))


if __name__ == "__main__":
    unittest.main()
