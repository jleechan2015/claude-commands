"""Review the planned scope, exact integration authority and landed result."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_audit as fixture
import runtime
from test_regression import review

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
        payload.update(changes)
        response = SimpleNamespace(returncode=0, stdout=json.dumps(payload))
        with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
             patch.object(runtime.sp, "run", return_value=response):
            return runtime.check(self.base, self.config, slot)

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
