"""First use of an evidence reference survives invalid batches and a restart."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_audit as fixture
import runtime
import delivery
from test_regression import report


class Ownership(unittest.TestCase):
    setUp = fixture.Audit.setUp
    events = fixture.Audit.events
    audit = fixture.Audit.audit
    reconcile = fixture.Audit.reconcile

    def test_repeat_swaps_do_not_reassign_verified_baselines(self):
        def check(a,b,n):
            runtime.save(self.base/"journeys.json",{"journey-a":a,"other":b})
            def item(key,ref):
                return dict(fixture.green(),journey_id=key,baseline_evidence_ref=ref,
                    current_evidence_ref=f"{key}-{n}",reproduction=dict(result="not_reproduced", evidence_ref=f"{key}-check-{n}"))
            return self.audit(item("journey-a",a),item("other",b))
        self.assertEqual(check("baseA","baseB",1),"clear")
        for n in (2,3):
            self.assertNotEqual(check("baseB","baseA",n),"clear")
        self.assertEqual(check("baseA","baseB",4),"clear")

    def test_repeated_registration_cannot_convert_observation_or_repair_evidence(self):
        with patch.object(delivery,"steer",return_value="sent"):
            self.audit(report())
        self.reconcile()
        self.assertEqual(self.audit(fixture.green()),"clear")
        work=self.events("repair_reconciled")[-1]["evidence"]
        for alias in ("current-1","new-pass",work):
            runtime.save(self.base/"journeys.json",{"other":alias})
            for n in (1,2):
                tag=alias+str(n)
                item=dict(fixture.green(),journey_id="other",baseline_evidence_ref=alias,
                    current_evidence_ref="now"+tag,reproduction=dict(result="not_reproduced",evidence_ref="check"+tag))
                self.assertNotEqual(self.audit(item),"clear")

    def test_inventory_corruption_cannot_recycle_red_or_green(self):
        for broken in ('{','{"x":1,"x":2}',None):
            for recovering in (False,True):
                with self.subTest(broken=broken,recovering=recovering):
                    self.setUp()
                    path=self.base/"journeys.json"
                    if recovering:
                        with patch.object(delivery,"steer",return_value="sent"):
                            self.audit(report())
                    item=fixture.green() if recovering else report()
                    def corrupt(*args,**kwargs):
                        if broken is None:path.rename(self.base/"prior.json")
                        else:path.write_text(broken)
                        return SimpleNamespace(returncode=0,stdout=json.dumps(fixture.reviewed_payload(self,[item])))
                    with patch.object(runtime,"lookup",return_value={}),patch.object(runtime,"notify"), \
                         patch.object(runtime.sp,"run",side_effect=corrupt),self.assertRaises((RuntimeError,ValueError)):
                        runtime.check(self.base,self.config,1)
                    runtime.save(path,{"journey-a":"baseline-1"})
                    if recovering:self.reconcile()
                    with patch.object(delivery,"steer") as send:
                        self.assertNotEqual(self.audit(item),"clear")
                        send.assert_not_called()
                    self.assertFalse(self.events("regression_recovery_verified"))
