"""Exercise receipt provenance through changes of target and incomplete observations."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_audit as fixture
import test_integration as steps
import delivery
import runtime
from test_regression import review, report


class Provenance(unittest.TestCase):
    setUp = fixture.Audit.setUp
    check = steps.Integration.check
    events = fixture.Audit.events
    audit = fixture.Audit.audit

    def test_rejected_first_observation_does_not_poison_registered_baseline(self):
        with patch.object(delivery,"steer",return_value="sent") as send:
            self.assertNotEqual(self.audit(report(current_evidence_ref="baseline-1")),"clear")
            self.audit(report())
            send.assert_not_called()
            self.audit(report(current_evidence_ref="new",reproduction=dict(result="reproduced",evidence_ref="new-repro")))
            send.assert_called_once()

    def test_unfinished_json_consumes_complete_evidence_strings(self):
        for suffix in ('"current_evidence_ref":"current-1","other":',
                       '"reproduction":{"evidence_ref":"repro-1"', '"current_evidence_ref":"curr\\u0065nt-1"'):
            with self.subTest(suffix=suffix):
                self.setUp()
                error=runtime.sp.TimeoutExpired("observer",1,output=('{"regressions":[{'+suffix).encode())
                with patch.object(runtime,"lookup",return_value={}),patch.object(runtime.sp,"run",side_effect=error):
                    with self.assertRaises(runtime.sp.TimeoutExpired):
                        runtime.check(self.base,self.config,1)
                with patch.object(delivery,"steer") as send:
                    self.audit(report())
                    send.assert_not_called()

    def test_conflicting_review_blocks_all_audit_slots_and_replay(self):
        for slot in ("plan","preflight","landed","smoke","resume",1):
            with self.subTest(slot=slot),patch.object(delivery,"steer",return_value="sent") as send:
                self.setUp()
                self.check(slot,steps.FAST,quality=review(steps.OTHER),regressions=[report()])
                send.assert_not_called()
                self.assertFalse(self.events("harness_fix_intent"))
                batch=self.events("batch")[-1]
                delivery.write_event(self.base,"batch",**{k:v for k,v in batch.items()
                    if k not in ("utc","event","batch")},batch="interrupted")
                delivery.replay_pending(self.base,dict(self.config,proof_target=batch["target"]))
                send.assert_not_called()

    def test_validation_under_commit_lock_does_not_reacquire_the_journal(self):
        import journal
        original=journal._lock
        handles=[]
        def exclusive(base):
            self.assertTrue(all(h.closed for h in handles),"recursive journal lock")
            handles.append(original(base))
            return handles[-1]
        with patch.object(journal,"_lock",side_effect=exclusive):
            with patch.object(delivery,"steer",return_value="sent"):
                self.audit(report())
            fixture.Audit.reconcile(self)
            self.assertEqual(self.audit(fixture.green()),"clear")

    def test_failure_before_batch_write_consumes_acquired_proof(self):
        write=delivery.write_event
        def once(base,event,**fields):
            if event=="batch":raise OSError("write failed")
            return write(base,event,**fields)
        with patch.object(delivery,"write_event",side_effect=once),self.assertRaises(OSError):
            self.audit(report())
        with patch.object(delivery,"steer") as send:
            self.audit(report())
            send.assert_not_called()

    def test_corrected_receipt_cannot_resend_or_close_uncertain_delivery(self):
        for first,second in (("not_delivered","completed"),("completed","not_delivered")):
            with self.subTest(first=first),patch.object(delivery,"steer",return_value="unverified") as send:
                self.setUp()
                self.audit(report())
                key=self.events("harness_fix_intent")[-1]["fingerprint"]
                f=self.base/"reconciled"/(key+".json")
                receipt=dict(fingerprint=key,attempt=1,outcome=first,evidence="receipt-A")
                runtime.save(f,receipt)
                delivery.reconcile(self.base)
                def correct(*args,**kwargs):
                    runtime.save(f,dict(receipt,outcome=second,evidence="receipt-B"))
                    item=fixture.green() if first=="completed" else report(current_evidence_ref="later",
                        reproduction=dict(result="reproduced",evidence_ref="later-check"))
                    return SimpleNamespace(returncode=0,stdout=json.dumps(fixture.reviewed_payload(self,[item])))
                with patch.object(runtime,"lookup",return_value={}),patch.object(runtime,"notify"), \
                     patch.object(runtime.sp,"run",side_effect=correct):
                    with self.assertRaises(RuntimeError):
                        runtime.check(self.base,self.config,"resume")
                with self.assertRaises(RuntimeError):
                    self.audit(fixture.green())
                self.assertEqual(send.call_count,1)
                self.assertFalse(self.events("regression_recovery_verified"))

    def test_exact_head_receipts_cannot_be_relabeled(self):
        for mode in ("passed","rejected","incomplete"):
            with self.subTest(mode=mode):
                self.setUp()
                self.assertEqual(self.check("plan",steps.PR),"clear")
                if mode=="passed":
                    self.assertEqual(self.check("preflight",steps.READY),"clear")
                    self.assertEqual(self.check("preflight",steps.READY),"clear")
                elif mode=="rejected":
                    self.assertNotEqual(self.check("preflight",steps.READY,integration=dict(verdict="fail",ref="dissent")),"clear")
                else:
                    self.assertNotEqual(self.check("preflight",steps.READY,regressions=[]),"clear")
                self._check_changed_revision()

    def _check_changed_revision(self):
        target=dict(steps.READY,candidate=steps.OTHER,
            authority=dict(steps.GRANT,revision=steps.OTHER,ref="grant-B"),
            readiness=dict(steps.STAMP,revision=steps.OTHER,ref="stamp-B"))
        new=dict(review(steps.OTHER), final_cs="cs-B", final_ponytail="reuse-B")
        for name in ("authority","readiness","final_cs","final_ponytail"):
            with self.subTest(name=name):
                t,q=dict(target),dict(new)
                if name in t:t[name]=dict(t[name],ref=steps.READY[name]["ref"])
                else:q[name]=review()[name]
                self.assertNotEqual(self.check("preflight",t,quality=q),"clear")
        self.assertEqual(self.check("preflight",target,quality=new),"clear")
