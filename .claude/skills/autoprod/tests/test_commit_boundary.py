"""Regression tests for observer acceptance and the final recovery commit."""
import json
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import test_audit as fixture
from test_failure_repair import resolve_observer_faults
import delivery
import runtime
from test_regression import report


class CommitBoundary(unittest.TestCase):
    setUp = fixture.Audit.setUp
    audit = fixture.Audit.audit
    reconcile = fixture.Audit.reconcile
    events = fixture.Audit.events

    def _green(self, current="green-current", proof="green-proof"):
        return fixture.green() | {"current_evidence_ref":current,
            "reproduction":{"result":"not_reproduced","evidence_ref":proof}}

    def _response(self, *reports, wrappers=True):
        payload=json.dumps(fixture.reviewed_payload(self,reports),indent=2)
        if wrappers:
            payload='{"event":"admitted"}\n'+payload+'\n{"event":"finished"}'
        return SimpleNamespace(returncode=0,stdout=payload)

    def _run_response(self,response,slot=2):
        with patch.object(runtime,"lookup",return_value={}),patch.object(runtime,"notify"), \
             patch.object(runtime.sp,"run",return_value=response):
            return runtime.check(self.base,self.config,slot)

    def _open_incident(self):
        with patch.object(delivery,"steer",return_value="sent"):
            self.audit(report())

    def test_rejected_wrapped_pretty_json_consumes_refs_before_reconciliation(self):
        self._open_incident()
        stale=self._green("before-reconcile-current","before-reconcile-proof")
        original=self.config["endpoint"]
        changed=original|{"surface":"replacement"}
        with patch.object(runtime,"endpoint",side_effect=[original,changed]):
            with self.assertRaises(RuntimeError):
                self._run_response(self._response(stale),2)
        self.reconcile()
        self.assertNotEqual(self._run_response(self._response(stale),3),"clear")
        resolve_observer_faults(self)
        fresh=self._green("after-reconcile-current","after-reconcile-proof")
        self.assertEqual(self._run_response(self._response(fresh),4),"clear")

    def test_replacing_open_journey_blocks_fresh_dispatch_for_same_or_new_baseline(self):
        for baseline in ("baseline-1","baseline-new"):
            with self.subTest(baseline=baseline):
                self.setUp()
                with patch.object(delivery,"steer",return_value="sent") as send:
                    self.audit(report())
                    runtime.save(self.base/"journeys.json",{"journey-b":baseline})
                    replacement=report(journey_id="journey-b",baseline_evidence_ref=baseline,
                        current_evidence_ref="replacement-current-"+baseline,
                        reproduction={"result":"reproduced","evidence_ref":"replacement-proof-"+baseline})
                    self.assertNotEqual(self.audit(replacement,slot=2),"clear")
                    self.assertEqual(len(self.events("harness_fix_intent")),1)
                    self.assertEqual(send.call_count,1)
                    self.assertFalse(self.events("regression_recovery_verified"))

    def test_endpoint_or_inventory_change_during_notify_blocks_recovery_commit(self):
        for change in ("endpoint","inventory"):
            with self.subTest(change=change):
                self.setUp()
                self._open_incident()
                self.reconcile()
                green=self._green("current-"+change,"proof-"+change)
                original=self.config["endpoint"]
                notices=[]
                def notify(*args,**kwargs):
                    notices.append((args,kwargs))
                    if change=="inventory":
                        runtime.save(self.base/"journeys.json",{"journey-a":"replacement-baseline"})
                patches=[patch.object(runtime,"notify",side_effect=notify),
                         patch.object(runtime.sp,"run",return_value=self._response(green))]
                if change=="endpoint":
                    patches.append(patch.object(runtime,"endpoint",side_effect=lambda _: original|{"surface":"changed"} if notices else original))
                with ExitStack() as stack:
                    for item in patches: stack.enter_context(item)
                    with self.assertRaises(RuntimeError):
                        with patch.object(runtime,"lookup",return_value={}):
                            runtime.check(self.base,self.config,5)
                self.assertFalse(self.events("regression_recovery_verified"))
                self.assertFalse(any(e.get("status")=="clear" for e in self.events("delivery")))
                self.assertEqual(len(notices),1)

    def test_stop_during_notify_returns_expired_without_closing_recovery(self):
        self._open_incident()
        self.reconcile()
        green=self._green("stop-current","stop-proof")
        notices=[]
        def notify(*args,**kwargs):
            notices.append(args[2] if len(args)>2 else kwargs.get("body",""))
            (self.base/"STOP").touch()
        with patch.object(runtime,"notify",side_effect=notify), \
             patch.object(runtime,"lookup",return_value={}), \
             patch.object(runtime.sp,"run",return_value=self._response(green)):
            self.assertEqual(runtime.check(self.base,self.config,6),"expired")
        self.assertFalse(self.events("regression_recovery_verified"))
        self.assertFalse(any(e.get("status")=="clear" for e in self.events("delivery")))
        self.assertFalse(any("clear" in str(notice) for notice in notices))
