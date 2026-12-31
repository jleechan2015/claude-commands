"""A failed landing must allow only a verified, separately authorized correction."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_audit as fixture
from test_failure_repair import resolve_observer_faults
import test_integration as steps
import delivery
import runtime
from test_regression import report, review


class Correction(unittest.TestCase):
    setUp = fixture.Audit.setUp
    events = fixture.Audit.events
    reconcile = fixture.Audit.reconcile
    check = steps.Integration.check

    def failure(self):
        self.assertEqual(self.check("plan",steps.PR),"clear")
        self.assertEqual(self.check("preflight",steps.READY),"clear")
        self.assertNotEqual(self.check("landed",dict(steps.READY,landed=steps.HEAD),quality=None),"clear")
        failed=self.events("audit")[-1]
        plan=dict(steps.PR,corrects=failed["batch"],base=steps.HEAD,scope_ref="fix")
        candidate=dict(plan,candidate=steps.OTHER,
            authority=dict(steps.GRANT,revision=steps.OTHER,ref="new-grant"),
            readiness=dict(steps.STAMP,revision=steps.OTHER,ref="new-stamp"))
        quality=dict(review(steps.OTHER),final_cs="new-review",final_ponytail="new-reuse")
        return plan,candidate,quality

    def test_rejected_targets_never_choose_repair_authority(self):
        for change in (dict(route="direct"),dict(requires_human=False),steps.DIRECT):
            with self.subTest(change=change):
                self.setUp()
                plan,candidate,q=self.failure()
                for _ in range(2):
                    self.assertNotEqual(self.check("landed",steps.READY|change|dict(landed=steps.HEAD)),"clear")
                    rejected=self.events("rejected")[-1]["batch"]
                    weakened=plan|change|dict(base=steps.HEAD,corrects=rejected)
                    self.assertEqual(self.check("plan",weakened),"unresolved landing")
                runtime.write_event(self.base,"boundary_started",slot="landed")
                self.assertEqual(self.check("plan",plan),"repair plan verified")
                self.assertEqual(self.check("preflight",candidate,quality=q),"repair preflight verified")
                self.assertEqual(self.check("landed",dict(candidate,landed=steps.OTHER),quality=q),"clear")

    def test_invalid_correction_supersedes_previous_preflight(self):
        for step in ("plan","preflight"):
            for bad in ("mismatch","missing","malformed"):
                with self.subTest(step=step,bad=bad):
                    self.setUp()
                    plan,candidate,q=self.failure()
                    self.assertEqual(self.check("plan",plan),"repair plan verified")
                    self.assertEqual(self.check("preflight",candidate,quality=q),"repair preflight verified")
                    path=self.base/"target.json"
                    if bad=="missing":
                        path.rename(self.base/"previous.json")
                    elif bad=="malformed":
                        path.write_text("{")
                    else:
                        runtime.save(path,dict(candidate,corrects="wrong"))
                    try:
                        self.assertEqual(runtime.check(self.base,self.config,step),"unresolved landing")
                    except ValueError:
                        self.assertEqual(bad,"malformed")
                    actual=dict(candidate,landed=steps.OTHER)
                    self.assertNotEqual(self.check("landed",actual,quality=q),"clear")
                    if bad=="malformed":
                        resolve_observer_faults(self)
                    if step=="plan":
                        self.assertNotEqual(self.check("preflight",candidate,quality=q),"repair preflight verified")
                        self.assertEqual(self.check("plan",plan),"repair plan verified")
                    self.assertEqual(self.check("preflight",candidate,quality=q),"repair preflight verified")
                    self.assertEqual(self.check("landed",actual,quality=q),"clear")

    def test_failed_multi_journey_landing_never_commits_partial_recovery(self):
        for reverse in (False,True):
            for other in ("unknown","unreconciled","red"):
                with self.subTest(reverse=reverse,other=other):
                    self.setUp()
                    actual=dict(steps.FAST,landed=steps.HEAD)
                    self.assertEqual(self.check("plan",steps.DIRECT),"clear")
                    self.assertEqual(self.check("preflight",steps.FAST),"clear")
                    runtime.save(self.base/"journeys.json",{"journey-a":"baseline-1","journey-b":"baseline-2"})
                    def pair(stage):
                        items=[]
                        for i,name in enumerate(("journey-a","journey-b"),1):
                            red=stage=="before" or (stage=="failed" and i==2 and other=="red")
                            invalid=stage=="failed" and i==2 and other=="unknown"
                            tag=stage+name
                            item=report() if red else fixture.green()
                            item.update(journey_id=name,baseline_evidence_ref=f"baseline-{i}",current_evidence_ref=tag)
                            item["reproduction"]["evidence_ref"]="replay-"+tag
                            if invalid:item["verdict"]="unknown"
                            items.append(item)
                        return fixture.reviewed_payload(self,items[::-1] if reverse else items)["regressions"]
                    with patch.object(delivery,"steer",return_value="sent") as send:
                        self.assertIn("pending",self.check("landed",actual,regressions=pair("before")))
                        for intent in self.events("harness_fix_intent"):
                            if other=="unreconciled" and intent["journey_id"]=="journey-b":continue
                            key=intent["fingerprint"]
                            runtime.save(self.base/"reconciled"/(key+".json"),dict(fingerprint=key,
                                attempt=1,outcome="completed",evidence="work-"+key))
                        self.assertIn("pending",self.check("landed",actual,regressions=pair("failed")))
                        self.assertFalse(self.events("regression_recovery_verified"))
                        self.assertNotEqual(self.check("resume",actual,regressions=pair("resume")),"clear")
                        self.assertEqual(send.call_count,2)
                        self.assertFalse(self.events("regression_recovery_verified"))
                        if other!="unreconciled":
                            self.assertEqual(self.check("landed",actual,regressions=pair("verified")),"clear")
                            self.assertEqual(len(self.events("regression_recovery_verified")),2)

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
                self.assertEqual(self.check("plan",dict(correction,corrects="unrelated")),"unresolved landing")
                self.assertEqual(self.check("plan",dict(correction,base=steps.OTHER)),"unresolved landing")
                if initial["requires_human"]:
                    self.assertEqual(self.check("plan",dict(correction,requires_human=False)),"unresolved landing")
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
        self.assertEqual(self.check("plan",steps.DIRECT),"unresolved landing")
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
                resolve_observer_faults(self)
                self.assertEqual(self.check("preflight",target,quality=valid),"clear")
