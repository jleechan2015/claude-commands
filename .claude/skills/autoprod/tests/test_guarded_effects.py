"""Guard source, journey, transport and journal effects at commit boundaries."""
import json
import unittest
from unittest.mock import patch

import test_audit as fixture
from test_failure_repair import resolve_observer_faults
import delivery
import journal
import runtime
from test_regression import report


class GuardedEffects(unittest.TestCase):
    setUp = fixture.Audit.setUp
    audit = fixture.Audit.audit
    reconcile = fixture.Audit.reconcile
    events = fixture.Audit.events

    def _response(self,*items):
        return json.dumps(fixture.reviewed_payload(self, items))

    def _check(self,payload,slot=2):
        from types import SimpleNamespace
        with patch.object(runtime,"lookup",return_value={}),patch.object(runtime,"notify"), \
             patch.object(runtime.sp,"run",return_value=SimpleNamespace(returncode=0,stdout=payload)):
            return runtime.check(self.base,self.config,slot)

    def test_timeout_consumes_even_partial_bytes_with_a_complete_report(self):
        payload=self._response(report())
        timeout=runtime.sp.TimeoutExpired("observer",1,output=payload.encode()+b'{"event":')
        with patch.object(runtime,"lookup",return_value={}), patch.object(runtime.sp,"run",side_effect=timeout):
            with self.assertRaises(runtime.sp.TimeoutExpired):
                runtime.check(self.base,self.config,"resume")
        with patch.object(delivery,"steer") as send:
            self.assertNotEqual(self._check(payload),"clear")
            send.assert_not_called()

    def test_target_swap_and_restore_during_observation_invalidates_result(self):
        from types import SimpleNamespace
        path=self.base/"target.json"
        runtime.save(path,dict(candidate="a"*40))
        def replace(*args,**kwargs):
            runtime.save(path,dict(candidate="b"*40))
            runtime.save(path,dict(candidate="a"*40))
            return SimpleNamespace(returncode=0,stdout=self._response(report()))
        with patch.object(runtime,"lookup",return_value={}),patch.object(runtime.sp,"run",side_effect=replace), \
             patch.object(delivery,"steer") as send:
            with self.assertRaisesRegex(RuntimeError,"inputs changed"):
                runtime.check(self.base,self.config,"resume")
            send.assert_not_called()

    def test_source_change_rejects_red_and_recovery_but_unchanged_source_recovers(self):
        with patch.object(runtime,"source_revision",side_effect=["a"*40,"b"*40]), \
             patch.object(delivery,"steer") as send:
            with self.assertRaises(RuntimeError): self.audit(report())
            send.assert_not_called()
            self.assertFalse(self.events("harness_fix_intent"))
        with patch.object(delivery,"steer",return_value="sent"):
            self.audit(report(current_evidence_ref="new-red",reproduction={"result":"reproduced","evidence_ref":"check-red"}))
        self.reconcile()
        green=fixture.reviewed_payload(self,[fixture.green()|{"current_evidence_ref":"fresh-pass","reproduction":{"result":"not_reproduced","evidence_ref":"fresh-proof"}}])
        with patch.object(runtime,"source_revision",side_effect=["a"*40,"b"*40]):
            with self.assertRaises(RuntimeError): self._check(json.dumps(green),2)
        self.assertFalse(self.events("regression_recovery_verified"))
        with patch.object(runtime,"source_revision",return_value="a"*40):
            self.assertNotEqual(self._check(json.dumps(green),3),"clear")
            resolve_observer_faults(self)
            self.assertEqual(self.audit(fixture.green()|{"current_evidence_ref":"new-current","reproduction":{"result":"not_reproduced","evidence_ref":"new-proof"}},slot=4),"clear")

    def test_replacing_second_journey_during_first_transport_blocks_and_stale_replay(self):
        runtime.save(self.base/"journeys.json",{"journey-a":"baseline-1","journey-b":"baseline-2"})
        a=report()
        b=report(journey_id="journey-b",baseline_evidence_ref="baseline-2",current_evidence_ref="red-b",
            reproduction={"result":"reproduced","evidence_ref":"proof-b"})
        sent=[]
        def replace_after_first(base,config,key,**kwargs):
            sent.append(key)
            if len(sent)==1:
                runtime.save(self.base/"journeys.json",{"journey-a":"baseline-1","journey-b":"new-baseline"})
                runtime.save(self.base/"journeys.json",{"journey-a":"baseline-1","journey-b":"baseline-2"})
            return "sent"
        with patch.object(delivery,"steer",side_effect=replace_after_first):
            with self.assertRaises(RuntimeError): self._check(self._response(a,b),2)
            self.assertNotEqual(self._check(self._response(a,b),3),"clear")
            self.assertTrue(self.events("rejected"))
        self.assertEqual(len(sent),1)
        self.assertEqual([x["journey_id"] for x in self.events("harness_fix_intent")],["journey-a"])

    def test_stop_after_sending_event_prevents_transport(self):
        original=delivery.write_event
        def stop_after_sending(base,event,**fields):
            original(base,event,**fields)
            if event=="sending": (self.base/"STOP").touch()
        with patch.object(delivery,"endpoint",return_value=self.config["endpoint"]), \
             patch.object(delivery,"write_event",side_effect=stop_after_sending),patch.object(delivery,"cmd") as command:
            status=delivery.steer(self.base,self.config,"Review the committed audit")
        self.assertEqual(status,"no send")
        command.assert_not_called()

    def test_stop_during_final_journal_fsync_cannot_commit_recovery(self):
        with patch.object(delivery,"steer",return_value="sent"):
            self.audit(report())
        self.reconcile()
        green=fixture.green()|{"current_evidence_ref":"fsync-pass","reproduction":{"result":"not_reproduced","evidence_ref":"fsync-proof"}}
        original=journal.os.fsync
        armed=False
        def notify(*args,**kwargs):
            nonlocal armed
            armed=True
        def fsync(fd):
            if armed: (self.base/"STOP").touch()
            return original(fd)
        with patch.object(runtime,"lookup",return_value={}),patch.object(runtime,"notify",side_effect=notify), \
             patch.object(runtime.sp,"run",return_value=type("Response",(),{"returncode":0,"stdout":self._response(green)})()), \
             patch.object(journal.os,"fsync",side_effect=fsync):
            try: result=runtime.check(self.base,self.config,4)
            except RuntimeError: result="blocked"
        self.assertIn(result,("expired","blocked"))
        self.assertFalse(self.events("regression_recovery_verified"))
        self.assertFalse(any(x.get("status")=="clear" for x in self.events("delivery")))
