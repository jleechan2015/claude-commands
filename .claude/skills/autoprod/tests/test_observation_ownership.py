"""Regression tests for evidence consumption and workspace ownership."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_audit as fixture
import delivery
import runtime
from test_regression import report


class ObservationOwnership(unittest.TestCase):
    setUp = fixture.Audit.setUp
    audit = fixture.Audit.audit
    reconcile = fixture.Audit.reconcile
    events = fixture.Audit.events

    def _late_receipt_case(self, later):
        with patch.object(delivery, "steer", side_effect=["identity changed", later]):
            self.audit(report())
            first = self.events("harness_fix_intent")[0]
            key = first["fingerprint"]
            self.audit(report(current_evidence_ref="red-2",
                reproduction={"result": "reproduced", "evidence_ref": "check-2"}), slot=2)
            runtime.save(self.base / "reconciled" / (key + ".json"), dict(
                fingerprint=key, attempt=1, outcome="not_delivered", evidence="receipt/attempt-1"))
            delivery.reconcile(self.base)
            self.assertFalse(self.events("repair_reconciled"))
            self.assertEqual(len(self.events("harness_fix_intent")), 2)
            runtime.save(self.base / "reconciled" / (key + ".json"), dict(
                fingerprint=key, attempt=2, outcome="completed", evidence="receipt/attempt-2"))
            delivery.reconcile(self.base)
            self.assertEqual(self.events("repair_reconciled")[-1]["attempt"], 2)

    def test_late_receipt_cannot_supersede_queued_second_delivery(self):
        self._late_receipt_case("sent")

    def test_late_receipt_cannot_supersede_uncertain_second_delivery(self):
        self._late_receipt_case("unverified")

    def test_rejected_inventory_consumes_evidence_and_fresh_recovery_works(self):
        with patch.object(delivery, "steer", return_value="sent"):
            self.audit(report())
            incomplete = report(verdict="not_confirmed", recommendation=None, cause=None,
                current_evidence_ref="early-green", reproduction={"result":"not_reproduced","evidence_ref":"early-check"})
            runtime.save(self.base / "journeys.json", {"journey-a":"baseline-1", "journey-b":"baseline-2"})
            self.assertNotEqual(self.audit(incomplete, slot=2), "clear")
            self.reconcile()
            complete = incomplete
            second = complete | {"journey_id":"journey-b", "baseline_evidence_ref":"baseline-2",
                "current_evidence_ref":"green-b", "reproduction":{"result":"not_reproduced","evidence_ref":"check-b"}}
            self.assertNotEqual(self.audit(complete, second, slot=3), "clear")
            fresh = complete | {"current_evidence_ref":"fresh-green", "reproduction":{"result":"not_reproduced","evidence_ref":"fresh-check"}}
            fresh_b = second | {"current_evidence_ref":"fresh-green-b", "reproduction":{"result":"not_reproduced","evidence_ref":"fresh-check-b"}}
            self.assertEqual(self.audit(fresh, fresh_b, slot=4), "clear")

    def test_cross_journey_evidence_cannot_be_reused_or_swapped(self):
        runtime.save(self.base / "journeys.json", {"journey-a":"baseline-1", "journey-b":"baseline-2"})
        shared = report()
        other = report(journey_id="journey-b", baseline_evidence_ref="baseline-2")
        with patch.object(delivery, "steer") as send:
            self.assertNotEqual(self.audit(shared, other), "clear")
            self.audit(report(current_evidence_ref="red-a", reproduction={"result":"reproduced","evidence_ref":"check-a"}),
                report(journey_id="journey-b", baseline_evidence_ref="baseline-2", current_evidence_ref="red-b",
                       reproduction={"result":"reproduced","evidence_ref":"check-b"}), slot=2)
            swapped_a = shared | {"current_evidence_ref":"red-b", "reproduction":{"result":"reproduced","evidence_ref":"check-b"}}
            swapped_b = other | {"current_evidence_ref":"red-a", "reproduction":{"result":"reproduced","evidence_ref":"check-a"}}
            self.assertNotEqual(self.audit(swapped_a, swapped_b, slot=3), "clear")
            self.assertEqual(send.call_count, 2)

    def test_ownership_transfer_during_observation_blocks_dispatch_and_recovery(self):
        with patch.object(delivery, "steer", return_value="sent") as send:
            def transfer_red(*args, **kwargs):
                with runtime.roles.ownership(self.base.parent / "other", self.config, claim=True):
                    pass
                return SimpleNamespace(returncode=0, stdout=json.dumps({"summary":"red","stop":False,"regressions":[report()]}))
            with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
                 patch.object(runtime.sp, "run", side_effect=transfer_red), patch.object(runtime,"admission",return_value=True):
                with self.assertRaisesRegex(RuntimeError, "different run owns workspace"):
                    runtime.boundary(self.base, self.config, "preflight")
            send.assert_not_called()

        with runtime.roles.ownership(self.base, self.config, claim=True): pass
        with patch.object(delivery, "steer", return_value="sent"):
            self.audit(report(current_evidence_ref="new-red", reproduction={"result":"reproduced","evidence_ref":"new-repro"}))
            self.reconcile()
            def transfer_green(*args, **kwargs):
                with runtime.roles.ownership(self.base.parent / "other", self.config, claim=True):
                    pass
                green = fixture.green() | {"current_evidence_ref":"fresh-pass","reproduction":{"result":"not_reproduced","evidence_ref":"fresh-proof"}}
                return SimpleNamespace(returncode=0, stdout=json.dumps({"summary":"green","stop":False,"regressions":[green]}))
            with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
                 patch.object(runtime.sp, "run", side_effect=transfer_green):
                with self.assertRaisesRegex(RuntimeError, "different run owns workspace"):
                    runtime.check(self.base, self.config, 2)
            self.assertFalse(self.events("regression_recovery_verified"))

    def test_definitive_receipts_exhaust_the_attempt_budget(self):
        with patch.object(delivery, "steer", return_value="unverified") as send:
            for attempt in range(1, 5):
                self.audit(report(current_evidence_ref=f"red-{attempt}",
                    reproduction={"result":"reproduced","evidence_ref":f"check-{attempt}"}))
                key=self.events("harness_fix_intent")[-1]["fingerprint"]
                runtime.save(self.base / "reconciled" / (key + ".json"), dict(
                    fingerprint=key, attempt=attempt, outcome="not_delivered", evidence=f"receipt/{attempt}"))
            self.assertEqual(send.call_count,3)
            self.assertEqual(len(self.events("harness_fix_blocked")),1)

    def test_duplicate_journey_keys_fail_closed(self):
        (self.base / "journeys.json").write_text('{"journey-a":"baseline-1","journey-a":"baseline-2"}')
        with self.assertRaisesRegex(ValueError, "duplicate JSON keys"):
            delivery.registry(self.base)
