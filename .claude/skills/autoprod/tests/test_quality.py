"""Require design and recovery evidence at the matched source revision."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_audit as fixture
import test_integration as integration
import delivery
import runtime
from test_regression import report, review as quality, pattern


REVISION = "a" * 40


class Quality(unittest.TestCase):
    setUp = fixture.Audit.setUp
    check = integration.Integration.check
    reconcile = fixture.Audit.reconcile
    events = fixture.Audit.events

    def _check(self, *items, quality_report=None, slot='preflight'):
        payload=dict(summary="measured", stop=False, steer="", regressions=list(items))
        if quality_report is not None:
            payload["quality"] = quality_report
        output=SimpleNamespace(returncode=0, stdout=json.dumps(payload))
        with patch.object(runtime,"source_revision",return_value=REVISION), \
             patch.object(runtime,"lookup",return_value={}), patch.object(runtime,"notify"), \
             patch.object(runtime.sp,"run",return_value=output):
            return runtime.check(self.base,self.config,slot)

    def test_green_preflight_requires_passing_proposal_and_final_reviews(self):
        self.assertEqual(self.check("plan", integration.DIRECT), "clear")
        for q in (None, quality(verdict="fail"), quality(revision="b"*40),
                  quality() | {"proposal_cs":""},
                  quality() | {"final_ponytail":"proposal-pt"},
                  quality() | {"prod_added":True}, quality() | {"prod_deleted":-1}):
            with self.subTest(quality=q):
                self.assertNotEqual(self.check("preflight", integration.FAST, quality=q),"clear")
                self.assertNotEqual(self.events("delivery")[-1]["status"],"clear")
        self.assertEqual(self.check("preflight", integration.FAST),"clear")

    def test_review_must_match_deployment_target_when_checkout_differs(self):
        other = integration.OTHER
        target = dict(integration.FAST, candidate=other,
                      authority=dict(integration.GRANT,revision=other))
        self.assertEqual(self.check("plan", integration.DIRECT), "clear")
        self.assertNotEqual(self.check("preflight", target),"clear")
        reviewed=dict(quality(other),final_cs="other-cs",final_ponytail="other-reuse")
        self.assertEqual(self.check("preflight", target, quality=reviewed),"clear")
        target["landed"] = other
        self.assertEqual(self.check("landed", target, quality=reviewed),"clear")
        self.assertNotEqual(self.check("smoke", target),"clear")
        self.assertEqual(self.check("smoke", target, quality=reviewed),"clear")

    def test_failing_journey_still_dispatches_once_without_green_review(self):
        with patch.object(delivery,"steer",return_value="sent") as send:
            self.assertIn("pending",self._check(report(),quality_report=None))
            self._check(report(current_evidence_ref="second",reproduction=dict(result="reproduced",evidence_ref="second-check")))
            self.assertEqual(send.call_count,1)
            self.assertFalse(self.events("regression_recovery_verified"))

    def test_not_delivered_reconciliation_does_not_release_pending_journey(self):
        with patch.object(delivery,"steer",return_value="identity changed") as send:
            self.assertIn("pending",self._check(report()))
            key=self.events("harness_fix_intent")[0]["fingerprint"]
            runtime.save(self.base/"reconciled"/(key+".json"),dict(
                fingerprint=key,attempt=1,outcome="not_delivered",evidence="receipt/no-delivery"))
            delivery.reconcile(self.base)
            green=dict(fixture.green(),pattern=pattern(key, "sibling"))
            self.assertIn("pending",self._check(green,quality_report=quality(),slot=2))
            self.assertFalse(self.events("regression_recovery_verified"))
            self.assertEqual(send.call_count,1)

    def test_recovery_requires_fresh_same_revision_pattern_proof(self):
        with patch.object(delivery,"steer",return_value="sent") as send:
            self.assertIn("pending",self._check(report()))
            key=self.events("harness_fix_intent")[0]["fingerprint"]
            self.reconcile()
            bad=fixture.green() | {"pattern":dict(fingerprint="f"*64,verdict="pass",
                related_red_ref="baseline-1",related_green_ref="current-1",
                control_ref="check-1",protected_ref="work/verified-"+key)}
            self.assertNotEqual(self._check(bad,quality_report=quality()),"clear")
            self.assertFalse(self.events("regression_recovery_verified"))
            good=fixture.green() | {"current_evidence_ref":"green-current",
                "reproduction":{"result":"not_reproduced","evidence_ref":"green-check"},
                "pattern":dict(fingerprint=key,verdict="pass",related_red_ref="related-red",
                    related_green_ref="related-green",control_ref="sham-control",
                    protected_ref="protected-journey")}
            self.assertEqual(self._check(good,quality_report=quality(),slot=3),"clear")
            self.assertEqual(len(self.events("regression_recovery_verified")),1)
            self.assertEqual(send.call_count,1)

    def test_reused_pattern_evidence_cannot_support_a_later_recovery(self):
        with patch.object(delivery,"steer",return_value="sent"):
            self.assertIn("pending",self._check(report()))
            key=self.events("harness_fix_intent")[0]["fingerprint"]
            self.reconcile()
            def green(suffix):
                value=fixture.green() | {"current_evidence_ref":"green-"+suffix,
                    "reproduction":{"result":"not_reproduced","evidence_ref":"check-"+suffix}}
                value["pattern"]=dict(fingerprint=key,verdict="pass",related_red_ref="related-red",
                    related_green_ref="related-green",control_ref="sham-"+suffix,
                    protected_ref="protected-"+suffix)
                return value
            self.assertNotEqual(self._check(green("first"),quality_report=None,slot=2),"clear")
            second=green("second")
            second["pattern"]["related_red_ref"]="new-sibling-red"
            self.assertNotEqual(self._check(second,quality_report=quality(),slot=3),"clear")
            self.assertFalse(self.events("regression_recovery_verified"))


if __name__ == "__main__":
    unittest.main()
