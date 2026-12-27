"""Review the planned scope, exact integration authority and landed result."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_audit as fixture
import runtime
import delivery
from test_regression import review, report

HEAD = "a" * 40
OTHER = "c" * 40
DIRECT = dict(base="b"*40, route="direct", requires_human=False, policy_ref="rules", scope_ref="scope")
PR = dict(DIRECT, route="pr", requires_human=True)
GRANT = dict(kind="human", revision=HEAD, ref="grant")
STAMP = dict(stage="FINAL_READY", revision=HEAD, ref="stamp")
READY = dict(PR, candidate=HEAD, authority=GRANT, readiness=STAMP)
FAST = dict(DIRECT, candidate=HEAD, authority=dict(GRANT, kind="standing"))


class Integration(unittest.TestCase):
    setUp = fixture.Audit.setUp
    events = fixture.Audit.events

    def check(self, slot, target, **changes):
        tag = str(len(runtime.history(self.base)))
        runtime.save(self.base/"target.json", target)
        item = fixture.green() | dict(current_evidence_ref="green-"+tag,
                    reproduction=dict(result="not_reproduced", evidence_ref="check-"+tag))
        payload = fixture.reviewed_payload(self, [item])
        proof = {k:v for k,v in target.items() if k not in ("authority","readiness")}
        payload.update(quality=review() | dict(prod_added=54, prod_deleted=56),
                       integration=dict(proof, verdict="pass", ref="observation-"+tag))
        if slot=="plan":payload.pop("quality")
        payload.update(changes)
        response = SimpleNamespace(returncode=0, stdout=json.dumps(payload))
        with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
             patch.object(runtime.sp, "run", return_value=response):
            return runtime.check(self.base, self.config, slot)

    def test_reject_disagreement_before_repair_in_all_slots(self):
        for slot in ("plan","preflight","landed","smoke","resume",1):
            for failure in (dict(candidate=OTHER),dict(verdict="fail")):
                with self.subTest(slot=slot,failure=failure):
                    self.setUp()
                    proof=dict(DIRECT,candidate=HEAD,verdict="pass",ref="obs") | failure
                    with patch.object(delivery, "steer", return_value="sent") as send:
                        self.assertNotEqual(self.check(slot,FAST,integration=proof,regressions=[report()]),"clear")
                        send.assert_not_called()
                        self.assertFalse(self.events("harness_fix_intent"))
                        red=report(current_evidence_ref="second",reproduction=dict(result="reproduced",evidence_ref="second-run"))
                        self.check(slot,FAST,quality=None,regressions=[red],
                                   integration=dict(DIRECT,candidate=HEAD,verdict="pass",ref="valid"))
                        self.assertEqual(send.call_count,1)

    def test_scheduled_audit_cannot_erase_failed_landing(self):
        for slot in ("resume",2):
            with self.subTest(slot=slot):
                self.setUp()
                self.assertEqual(self.check("plan",DIRECT),"clear")
                self.assertEqual(self.check("preflight",FAST),"clear")
                with patch.object(delivery,"steer",return_value="sent"):
                    fixture.Audit.audit(self,report())
                fixture.Audit.reconcile(self)
                wrong=dict(FAST,landed=OTHER)
                self.assertNotEqual(self.check("landed",wrong),"clear")
                self.assertNotEqual(self.check(slot,wrong),"clear")
                for step, target in (("plan",DIRECT),("preflight",FAST),("smoke",FAST),(slot,FAST)):
                    with self.subTest(step=step):
                        self.assertNotEqual(self.check(step,target),"clear")
                        self.assertFalse(self.events("regression_recovery_verified"))
                runtime.save(self.base/"target.json",{})
                self.assertNotEqual(fixture.Audit.audit(self,fixture.green() | dict(current_evidence_ref="removed",
                    reproduction=dict(result="not_reproduced",evidence_ref="removed-check")),slot=slot),"clear")
                (self.base/"target.json").rename(self.base/"prior.json")
                self.assertNotEqual(fixture.Audit.audit(self,fixture.green(),slot=slot),"clear")
                self.assertFalse(self.events("regression_recovery_verified"))
                self.assertEqual(self.check("landed",dict(FAST,landed=HEAD)),"unverified landing")
                self.assertFalse(self.events("regression_recovery_verified"))
                failure=self.events("rejected")[-1]["batch"]
                plan=dict(DIRECT,base=HEAD,corrects=failure,scope_ref="corrective-scope")
                self.assertEqual(self.check("plan",plan),"repair plan verified")
                target=dict(plan,candidate=OTHER,authority=dict(GRANT,revision=OTHER,ref="new-grant"))
                q=dict(review(OTHER),final_cs="new-cs",final_ponytail="new-pt")
                self.assertEqual(self.check("preflight",target,quality=q),"repair preflight verified")
                self.assertEqual(self.check("landed",dict(target,landed=OTHER),quality=q),"clear")
                self.assertEqual(len(self.events("regression_recovery_verified")),1)

    def test_authority_readiness_and_review_cannot_substitute_for_observation_or_work(self):
        self.assertEqual(self.check("plan",PR),"clear")
        for field in ("authority","readiness"):
            tag=str(len(runtime.history(self.base)))
            self.assertNotEqual(self.check("preflight",READY | {field:dict(READY[field],ref="check-"+tag)}),"clear")
        runtime.save(self.base/"target.json",READY)
        with patch.object(delivery,"steer",return_value="sent"):
            fixture.Audit.audit(self,report())
        fixture.Audit.reconcile(self)
        work="work/verified-"+self.events("harness_fix_intent")[0]["fingerprint"]
        self.assertNotEqual(self.check("preflight",READY,quality=review() | {"final_cs":work}),"clear")
        self.assertFalse(self.events("regression_recovery_verified"))
        self.assertEqual(self.check("preflight",READY),"clear")

    def test_interrupted_boundary_invalidates_old_decision(self):
        self.assertEqual(self.check("plan", DIRECT), "clear")
        landed = dict(FAST, landed=HEAD)
        for stage, target, after in (("plan", DIRECT, "preflight"), ("preflight", FAST, "landed"), ("landed", landed, "smoke")):
            for failure in ("admission", "endpoint", "observer"):
                with self.subTest(stage=stage, failure=failure):
                    self.setUp()
                    self.assertEqual(self.check("plan", DIRECT), "clear")
                    if stage != "plan":
                        self.assertEqual(self.check("preflight", FAST), "clear")
                    if stage == "landed":
                        self.assertEqual(self.check(stage, target), "clear")
                    with patch.object(runtime, "admission", return_value=failure!="admission"), \
                         patch.object(runtime, "endpoint", return_value={} if failure=="endpoint" else self.config["endpoint"]), \
                         patch.object(runtime, "lookup", return_value={}), \
                         patch.object(runtime.sp, "run", side_effect=TimeoutError), \
                         self.assertRaises((RuntimeError, TimeoutError)):
                        runtime.boundary(self.base, self.config, stage)
                    self.assertNotEqual(self.check(after, FAST if stage=="plan" else landed), "clear")

    def test_failed_landing_and_smoke_cannot_commit_recovery(self):
        for step in ("landed", "smoke"):
            with self.subTest(step=step):
                self.setUp()
                landed = dict(FAST, landed=HEAD)
                self.assertEqual(self.check("plan", DIRECT), "clear")
                self.assertEqual(self.check("preflight", FAST), "clear")
                if step=="smoke":
                    self.assertEqual(self.check("landed", landed), "clear")
                with patch.object(delivery, "steer", return_value="sent"):
                    fixture.Audit.audit(self, report())
                fixture.Audit.reconcile(self)
                self.assertNotEqual(self.check(step, dict(landed,landed=OTHER)), "clear")
                self.assertFalse(self.events("regression_recovery_verified"))
                self.assertEqual(self.check(step, landed), "clear")

    def test_rejected_observation_cannot_be_reused(self):
        self.assertEqual(self.check("plan", DIRECT), "clear")
        proof = dict(DIRECT, candidate=HEAD, verdict="pass", ref="same-audit")
        self.assertNotEqual(self.check("preflight", FAST, integration=proof, stop=True), "clear")
        self.assertNotEqual(self.check("preflight", FAST, integration=proof), "clear")
        self.assertEqual(self.check("preflight", FAST), "clear")

    def test_conflicting_target_keeps_repair_pending(self):
        self.assertEqual(self.check("plan", DIRECT), "clear")
        with patch.object(delivery, "steer", return_value="sent") as send:
            fixture.Audit.audit(self, report())
            fixture.Audit.reconcile(self)
            conflict = dict(DIRECT, candidate=OTHER, verdict="pass", ref="wrong-candidate")
            self.assertNotEqual(self.check("preflight", FAST, integration=conflict), "clear")
            self.assertFalse(self.events("regression_recovery_verified"))
            fixture.Audit.audit(self,report(current_evidence_ref="still-broken",
                reproduction=dict(result="reproduced",evidence_ref="still-broken-replay")))
            self.assertEqual(send.call_count, 1)
            self.assertEqual(self.check("preflight", FAST), "clear")
            self.assertEqual(len(self.events("regression_recovery_verified")), 1)

    def test_unplanned_changes_and_silent_auditor_do_not_clear(self):
        self.assertNotEqual(self.check("preflight", READY), "clear")
        self.assertNotEqual(self.check("plan", PR, integration=None), "clear")
        self.assertNotEqual(self.check("preflight", READY), "clear")
        self.assertNotEqual(self.check("landed", dict(READY, landed=OTHER)), "clear")

    def test_small_pr_needs_both_final_readiness_and_human_authority(self):
        self.assertEqual(self.check("plan", PR), "clear")
        for changed in (dict(readiness=dict(STAMP, stage="READY_FOR_REVIEW")),
                        dict(readiness=None), dict(readiness=dict(STAMP, revision=OTHER)),
                        dict(authority=None), dict(authority=dict(GRANT, kind="standing")),
                        dict(authority=dict(GRANT, ref="final-cs")),
                        dict(authority=dict(GRANT, revision=OTHER)), dict(authority=dict(GRANT,ref="stamp"))):
            with self.subTest(changed=changed):
                self.assertNotEqual(self.check("preflight", READY | changed), "clear")
        self.assertEqual(self.check("preflight", READY), "clear")
        self.assertEqual(self.check("landed", dict(READY, landed=OTHER)), "clear")

    def test_direct_delivery_needs_no_pr_and_must_land_exact_head(self):
        self.assertEqual(self.check("plan", DIRECT), "clear")
        self.assertEqual(self.check("preflight", FAST), "clear")
        self.assertNotEqual(self.check("landed", dict(FAST, landed=OTHER)), "clear")
        self.assertNotEqual(self.check("smoke", dict(FAST, landed=OTHER)), "clear")
        self.assertEqual(self.check("landed", dict(FAST, landed=HEAD)), "clear")
        self.assertEqual(self.check("smoke", dict(FAST, landed=HEAD)), "clear")

    def test_scope_change_or_route_downgrade_requires_a_new_plan(self):
        self.assertEqual(self.check("plan", PR), "clear")
        for change in (dict(base=OTHER), dict(scope_ref="wider"), dict(policy_ref="new"),
                       dict(requires_human=False), dict(requires_human=1), FAST):
            with self.subTest(change=change):
                self.assertNotEqual(self.check("preflight", READY | change), "clear")

    def test_missing_post_review_and_rewritten_grant_block_smoke(self):
        self.assertEqual(self.check("plan", PR), "clear")
        self.assertEqual(self.check("preflight", READY), "clear")
        landed = dict(READY, landed=OTHER)
        self.assertNotEqual(self.check("landed", landed, integration=None), "clear")
        self.assertNotEqual(self.check("landed", dict(landed,authority=dict(GRANT,ref="new"))), "clear")
        self.assertNotEqual(self.check("smoke", landed), "clear")

    def test_independent_policy_disagreement_and_reused_proof_are_blocking(self):
        self.assertEqual(self.check("plan", PR), "clear")
        proof = dict(PR, candidate=HEAD, verdict="pass", ref="independent")
        for change in (dict(verdict="unknown"), dict(requires_human=False), dict(candidate=OTHER)):
            self.assertNotEqual(self.check("preflight", READY, integration=proof | change), "clear")
        self.assertNotEqual(self.check("preflight", READY, integration=proof), "clear")
        self.assertEqual(self.check("preflight", READY), "clear")

    def test_failed_new_preflight_invalidates_earlier_clearance(self):
        self.assertEqual(self.check("plan", PR), "clear")
        self.assertEqual(self.check("preflight", READY), "clear")
        self.assertNotEqual(self.check("preflight", READY, quality=None), "clear")
        self.assertNotEqual(self.check("landed", dict(READY,landed=OTHER)), "clear")
