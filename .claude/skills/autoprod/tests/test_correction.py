"""A failed landing must allow only a verified, separately authorized correction."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_audit as fixture
import test_integration as steps
import delivery
import runtime
from test_regression import report, review


class Correction(unittest.TestCase):
    setUp = fixture.Audit.setUp
    events = fixture.Audit.events
    reconcile = fixture.Audit.reconcile
    check = steps.Integration.check

    def test_corrective_revision_keeps_failure_open_through_preflight(self):
        for initial, accepted in ((steps.DIRECT,steps.FAST),(steps.PR,steps.READY)):
            with self.subTest(route=initial["route"]):
                self.setUp()
                self.assertEqual(self.check("plan",initial),"clear")
                self.assertEqual(self.check("preflight",accepted),"clear")
                with patch.object(delivery,"steer",return_value="sent") as sent:
                    actual = dict(accepted,landed=steps.HEAD)
                    self.assertIn("pending",self.check("landed",actual,regressions=[report()]))
                    sent.assert_called_once()
                failed=self.events("audit")[-1]
                self.assertEqual(failed["slot"],"landed")
                correction=dict(initial,base=steps.HEAD,corrects=failed["batch"],scope_ref="repair-scope")
                self.assertNotEqual(self.check("plan",dict(correction,corrects="unrelated")),"clear")
                self.assertNotEqual(self.check("plan",dict(correction,base=steps.OTHER)),"clear")
                if initial["requires_human"]:
                    self.assertNotEqual(self.check("plan",dict(correction,requires_human=False)),"clear")
                self.assertEqual(self.check("plan",correction),"repair plan verified")
                candidate=dict(correction,candidate=steps.OTHER,authority=dict(accepted["authority"],
                    revision=steps.OTHER,ref="B-grant"))
                if initial["route"]=="pr":
                    candidate.update(readiness=dict(steps.STAMP,revision=steps.OTHER,ref="B-stamp"))
                q=dict(review(steps.OTHER),final_cs="B-review",final_ponytail="B-reuse")
                self.assertNotEqual(self.check("preflight",candidate,quality=q),"repair preflight verified")
                self.reconcile()
                self.assertNotEqual(self.check("preflight",dict(candidate,authority=None),quality=q),"repair preflight verified")
                self.assertEqual(self.check("preflight",candidate,quality=q),"repair preflight verified")
                self.assertNotEqual(self.check("resume",candidate,quality=q),"clear")
                self.assertFalse(self.events("regression_recovery_verified"))
                landed=dict(candidate,landed=steps.OTHER)
                self.assertEqual(self.check("landed",landed,quality=q),"clear")
                self.assertEqual(len(self.events("regression_recovery_verified")),1)
                self.assertIn(failed,self.events("audit"))
                self.assertEqual(self.check("smoke",landed,quality=q),"clear")

    def test_unexpected_landing_without_preflight_requires_explicit_correction(self):
        self.assertNotEqual(self.check("landed",dict(steps.FAST,landed=steps.OTHER)),"clear")
        failed=self.events("rejected")[-1]
        self.assertNotEqual(self.check("plan",steps.DIRECT),"clear")
        plan=dict(steps.DIRECT,corrects=failed["batch"],base=steps.OTHER,scope_ref="resolve-discrepancy")
        self.assertEqual(self.check("plan",plan),"repair plan verified")
        candidate=dict(plan,candidate="d"*40,authority=dict(steps.GRANT,revision="d"*40,ref="repair-approval"))
        q=dict(review("d"*40),final_cs="repair-review",final_ponytail="repair-reuse")
        self.assertEqual(self.check("preflight",candidate,quality=q),"repair preflight verified")
        self.assertEqual(self.check("landed",dict(candidate,landed="d"*40),quality=q),"clear")

    def test_malformed_or_interrupted_review_cannot_be_relabeled(self):
        for suffix in ('\n{"event":','\n{"summary":"second"}','\nnot-json'):
            with self.subTest(suffix=suffix):
                self.setUp()
                self.assertEqual(self.check("plan",steps.PR),"clear")
                runtime.save(self.base/"target.json",steps.READY)
                output=json.dumps(fixture.reviewed_payload(self,[fixture.green()]))+suffix
                with patch.object(runtime,"lookup",return_value={}),patch.object(runtime.sp,"run",
                    return_value=SimpleNamespace(returncode=0,stdout=output)), self.assertRaises(ValueError):
                    runtime.check(self.base,self.config,"preflight")
                target=dict(steps.READY,candidate=steps.OTHER,
                    authority=dict(steps.GRANT,revision=steps.OTHER,ref="B-grant"),
                    readiness=dict(steps.STAMP,revision=steps.OTHER,ref="B-ready"))
                valid=dict(review(steps.OTHER),final_cs="B-cs",final_ponytail="B-pt")
                for field in ("final_cs","final_ponytail"):
                    self.assertNotEqual(self.check("preflight",target,quality=valid|{field:review()[field]}),"clear")
                self.assertEqual(self.check("preflight",target,quality=valid),"clear")
