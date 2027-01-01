"""Exercise interrupted batches and ownership changes during observation."""
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_audit as fixture
import delivery
import runtime
from test_regression import report


class ObserverBoundaries(unittest.TestCase):
    setUp = fixture.Audit.setUp
    audit = fixture.Audit.audit
    reconcile = fixture.Audit.reconcile
    events = fixture.Audit.events

    def _result(self, *reports):
        return SimpleNamespace(returncode=0, stdout=json.dumps(
            {"summary":"measured", "stop":False, "regressions":reports}))

    def _check_with_result(self, result, slot=1):
        with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
             patch.object(runtime.sp, "run", return_value=result):
            return runtime.check(self.base, self.config, slot)

    def test_second_intent_survives_write_failure_and_replay(self):
        runtime.save(self.base / "journeys.json", {"journey-a":"baseline-1", "journey-b":"baseline-2"})
        first = report()
        second = report(journey_id="journey-b", baseline_evidence_ref="baseline-2",
            current_evidence_ref="red-b", reproduction={"result":"reproduced","evidence_ref":"check-b"})
        original = delivery.write_event
        failed = False
        def interrupt(base, event, **fields):
            nonlocal failed
            if event == "harness_fix_intent" and fields.get("journey_id") == "journey-b" and not failed:
                failed = True
                raise OSError("simulated journal interruption")
            return original(base, event, **fields)
        with patch.object(delivery, "steer", return_value="sent") as send, \
             patch.object(delivery, "write_event", side_effect=interrupt):
            with self.assertRaises(OSError):
                self._check_with_result(self._result(first, second))
            self.assertEqual(len(self.events("harness_fix_intent")), 1)
            with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
                 patch.object(runtime.sp, "run", return_value=self._result(first, second)):
                self.assertIn("pending", runtime.check(self.base, self.config, 2))
            intents = self.events("harness_fix_intent")
            self.assertEqual([r["journey_id"] for r in intents], ["journey-a", "journey-b"])
            self.assertEqual(send.call_count, 2)

    def test_malformed_object_and_nested_inventory_references_are_consumed(self):
        with patch.object(delivery, "steer", return_value="sent"):
            self.audit(report())
            stale = fixture.green()
            for shape in (stale, {"nested":[stale]}):
                result=SimpleNamespace(returncode=0,stdout=json.dumps({"summary":"green","regressions":shape}))
                self.assertEqual(self._check_with_result(result), "missing regression audit")
                self.assertIn(stale["current_evidence_ref"], self.events("rejected")[-1]["references"])
            self.reconcile()
            self.assertIn("pending",self.audit(stale))
            fresh = stale | {"current_evidence_ref":"new-current", "reproduction":{"result":"not_reproduced","evidence_ref":"new-check"}}
            self.assertEqual(self.audit(fresh, slot=5), "clear")

    def test_owner_a_to_b_to_a_and_registry_a_to_b_to_a_block_red_and_green(self):
        def transfer_owner(*args, **kwargs):
            with runtime.roles.ownership(self.base.parent / "other", self.config, claim=True): pass
            with runtime.roles.ownership(self.base, self.config, claim=True): pass
            return self._result(report())
        with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
             patch.object(runtime.sp, "run", side_effect=transfer_owner), patch.object(delivery, "steer") as send:
            with self.assertRaises(RuntimeError):
                runtime.check(self.base, self.config, 1)
            send.assert_not_called()

        with patch.object(delivery, "steer", return_value="sent"):
            self.audit(report(current_evidence_ref="new-red", reproduction={"result":"reproduced","evidence_ref":"new-independent"}))
            self.reconcile()
        def transfer_registry(*args, **kwargs):
            runtime.save(self.base / "journeys.json", {"journey-a":"baseline-b"})
            runtime.save(self.base / "journeys.json", {"journey-a":"baseline-1"})
            green = fixture.green() | {"current_evidence_ref":"fresh-current", "reproduction":{"result":"not_reproduced","evidence_ref":"fresh-check"}}
            return self._result(green)
        with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
             patch.object(runtime.sp, "run", side_effect=transfer_registry):
            with self.assertRaises(RuntimeError):
                runtime.check(self.base, self.config, 2)
        self.assertFalse(self.events("regression_recovery_verified"))

    def test_endpoint_replacement_during_green_observation_blocks_recovery(self):
        with patch.object(delivery, "steer", return_value="sent"):
            self.audit(report())
            self.reconcile()
        initial = self.config["endpoint"]
        changed = initial | {"process":"replacement", "repo":"other"}
        green = fixture.green() | {"current_evidence_ref":"fresh-pass", "reproduction":{"result":"not_reproduced","evidence_ref":"fresh-proof"}}
        with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
             patch.object(runtime, "endpoint", side_effect=[initial, changed]), \
             patch.object(runtime.sp, "run", return_value=self._result(green)):
            with self.assertRaises(RuntimeError):
                runtime.check(self.base, self.config, "preflight")
        self.assertFalse(self.events("regression_recovery_verified"))

    def test_stop_or_expiry_during_repair_or_notification_prevents_clear(self):
        def stop(*args,**kwargs):
            (self.base / "STOP").touch()
            return "no send"
        with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify", side_effect=stop), \
             patch.object(runtime.sp, "run", return_value=self._result(fixture.green())):
            self.assertEqual(runtime.check(self.base, self.config, "preflight"), "expired")

    def test_expiry_during_steering_prevents_clear(self):
        def expire(base,config,*args,**kwargs):
            config["until"]=time.time()-1
            return "no send"
        result=self._result(fixture.green())
        result.stdout=json.dumps(dict(json.loads(result.stdout),steer="review"))
        with patch.object(delivery,"steer",side_effect=expire):
            self.assertEqual(self._check_with_result(result),"expired")
