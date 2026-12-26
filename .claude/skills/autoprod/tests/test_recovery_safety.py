"""Recovery boundaries for uncertain hook delivery and reused work receipts."""
import json
import unittest
from unittest.mock import patch

import test_audit as fixture
import delivery
import runtime
from test_regression import report


class RecoverySafety(unittest.TestCase):
    setUp = fixture.Audit.setUp
    events = fixture.Audit.events
    audit = fixture.Audit.audit
    reconcile = fixture.Audit.reconcile

    def test_receipt_single_use_across_batch_and_restart(self):
        for outcome in ("completed","not_delivered"):
            for together in (True,False):
                for reverse in (False,True):
                    with self.subTest(outcome=outcome,together=together,reverse=reverse):
                        self.setUp()
                        runtime.save(self.base/"journeys.json",{"journey-a":"baseline-1","other":"baseline-2"})
                        with patch.object(delivery,"steer",return_value="unverified"):
                            self.audit(report(),report(journey_id="other",baseline_evidence_ref="baseline-2",
                                current_evidence_ref="other-red",reproduction=dict(result="reproduced",evidence_ref="other-proof")))
                        keys=[r["fingerprint"] for r in self.events("harness_fix_intent")]
                        self.assertEqual(len(keys),2)
                        for key in reversed(keys) if reverse else keys:
                            runtime.save(self.base/"reconciled"/(key+".json"),dict(fingerprint=key,attempt=1,
                                outcome=outcome,evidence="one-receipt"))
                            if not together:delivery.reconcile(self.base)
                        delivery.reconcile(self.base)
                        delivery.reconcile(self.base)
                        records=self.events("repair_reconciled")
                        self.assertEqual(len(records),1)
                        key=next(k for k in keys if k!=records[0]["fingerprint"])
                        runtime.save(self.base/"reconciled"/(key+".json"),dict(fingerprint=key,attempt=1,
                            outcome=outcome,evidence="other-receipt"))
                        delivery.reconcile(self.base)
                        self.assertEqual(len(self.events("repair_reconciled")),2)

    def test_definitive_failure_cannot_be_reconciled_as_completed(self):
        with patch.object(delivery,"steer",return_value="identity changed"):
            self.audit(report())
        self.reconcile()
        self.assertNotEqual(self.audit(fixture.green()),"clear")
        self.assertFalse(self.events("repair_reconciled"))
        self.assertFalse(self.events("regression_recovery_verified"))

    def test_hook_acceptance_survives_interrupted_delivery(self):
        for state in ("queued","delivered","read"):
            with self.subTest(state=state):
                self.setUp()
                self._interrupt(state)

    def _interrupt(self, state):
        endpoint=self.config["endpoint"]
        def transport(*args):
            body=args[-1]
            return json.dumps(dict(recipient_surface_id="s",recipient_workspace_id="w",
                recipient_has_agent=True,state=state,id="accepted-1",body=body))
        original=delivery.write_event
        def crash_after_receipt(base,event,**fields):
            original(base,event,**fields)
            if event=="hook_receipt":raise KeyboardInterrupt()
        with patch.object(delivery,"endpoint",return_value=endpoint), \
             patch.object(delivery,"cmd",side_effect=transport) as send, \
             patch.object(delivery,"write_event",side_effect=crash_after_receipt):
            with self.assertRaises(KeyboardInterrupt):self.audit(report())
        self.assertEqual(len(self.events("hook_receipt")),1)
        self.assertFalse(self.events("harness_fix_delivery"))
        intent=self.events("harness_fix_intent")[-1]
        runtime_receipt=dict(fingerprint=intent["fingerprint"],attempt=intent["attempt"],
            outcome="not_delivered",evidence="independent-operator-check")
        runtime.save(self.base/"reconciled"/(intent["fingerprint"]+".json"),runtime_receipt)
        delivery.reconcile(self.base)
        self.assertFalse(self.events("repair_reconciled"))
        with patch.object(delivery,"endpoint",return_value=endpoint),patch.object(delivery,"cmd",side_effect=transport) as retry:
            self.audit(report(current_evidence_ref="different-red",reproduction=dict(result="reproduced",evidence_ref="fresh-red")),slot=2)
            retry.assert_not_called()
        self.assertEqual(send.call_count,1)
        self.assertEqual(len(self.events("hook_receipt")),1)

    def test_reconciled_receipt_references_cannot_clear_recovery(self):
        with patch.object(delivery,"steer",return_value="sent"):
            self.audit(report())
        self.reconcile()
        delivery.reconcile(self.base)
        work=self.events("repair_reconciled")[-1]["evidence"]
        for field in ("current", "independent"):
            with self.subTest(field=field):
                candidate=fixture.green() | dict(current_evidence_ref=work if field=="current" else "separate",
                    reproduction=dict(result="not_reproduced",evidence_ref=work if field=="independent" else "replay"))
                self.assertNotEqual(self.audit(candidate,slot=2),"clear")
                self.assertFalse(self.events("regression_recovery_verified"))
        self.assertEqual(self.audit(fixture.green(),slot=3),"clear")
        self.assertEqual(len(self.events("regression_recovery_verified")),1)
