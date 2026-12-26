"""Catch reconciled receipt edits during the last pre-effect runtime probe."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_audit as fixture
import delivery
import runtime
from test_regression import report


class LateReceipts(unittest.TestCase):
    setUp = fixture.Audit.setUp
    events = fixture.Audit.events
    reconcile = fixture.Audit.reconcile

    def _check(self, payload, *, endpoint=None, source_revision=None, transport=None):
        if transport is None:
            def transport(*args):
                raise TimeoutError("hook reply unknown")
        with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
             patch.object(runtime.sp, "run", return_value=SimpleNamespace(returncode=0, stdout=payload)), \
             patch.object(delivery, "endpoint", return_value=self.config["endpoint"]), \
             patch.object(delivery, "cmd", side_effect=transport), \
             patch.object(runtime, "endpoint", side_effect=endpoint or (lambda c: self.config["endpoint"])), \
             patch.object(runtime, "source_revision", side_effect=source_revision or (lambda c: "a" * 40)):
            return runtime.check(self.base, self.config, 2)

    def _receipt(self, outcome):
        intent = self.events("harness_fix_intent")[-1]
        path = self.base / "reconciled" / (intent["fingerprint"] + ".json")
        receipt = dict(fingerprint=intent["fingerprint"], attempt=intent["attempt"],
                       outcome=outcome, evidence="operator-proof-" + outcome)
        runtime.save(path, receipt)
        delivery.reconcile(self.base)
        return path, receipt

    def test_file_change_in_last_revision_probe_stops_each_effect(self):
        for file in ("journeys.json","target.json"):
            for recovering in (False,True):
                with self.subTest(file=file,recovering=recovering):
                    self.setUp()
                    if recovering:
                        self._check(json.dumps(fixture.reviewed_payload(self,[report()])))
                        self._receipt("completed")
                    item=fixture.green() if recovering else report()
                    payload=json.dumps(fixture.reviewed_payload(self,[item]))
                    calls=0
                    def race(c):
                        nonlocal calls
                        calls+=1
                        if calls==4:  # final transport validation or final journal commit
                            runtime.save(self.base/file,{"journey-a":"replacement"})
                        return "a"*40
                    transport=Mock()
                    with self.assertRaises(RuntimeError):
                        self._check(payload,source_revision=race,transport=transport)
                    transport.assert_not_called()
                    self.assertFalse(self.events("regression_recovery_verified"))
                    self.assertGreaterEqual(calls,4)

    def test_completed_edit_during_last_endpoint_probe_blocks_retry(self):
        red = json.dumps(fixture.reviewed_payload(self, [report()]))
        # First hook attempt is uncertain; the operator then confirms it was not delivered.
        with patch.object(runtime, "lookup", return_value={}), patch.object(runtime, "notify"), \
             patch.object(runtime.sp, "run", return_value=SimpleNamespace(returncode=0, stdout=red)), \
             patch.object(delivery, "endpoint", return_value=self.config["endpoint"]), \
             patch.object(delivery, "cmd", side_effect=TimeoutError("hook reply unknown")):
            runtime.check(self.base, self.config, 1)
        path, receipt = self._receipt("not_delivered")
        endpoint_calls = 0

        def edit_during_probe(config):
            nonlocal endpoint_calls
            endpoint_calls += 1
            if endpoint_calls == 4:  # the last validation in steer before transport
                runtime.save(path, receipt | {"outcome": "completed"})
            return self.config["endpoint"]

        fresh=json.dumps(fixture.reviewed_payload(self, [report(current_evidence_ref="new-red",
            reproduction=dict(result="reproduced",evidence_ref="new-check"))]))
        transport=Mock()
        with self.assertRaisesRegex(RuntimeError, "reconciled receipt changed"):
            self._check(fresh, endpoint=edit_during_probe, transport=transport)
        transport.assert_not_called()
        self.assertGreaterEqual(endpoint_calls,4)
        self.assertFalse(self.events("hook_receipt"))

    def test_not_delivered_edit_during_last_source_probe_blocks_recovery(self):
        red = json.dumps(fixture.reviewed_payload(self, [report()]))
        def queued(*args):
            return json.dumps(dict(recipient_surface_id="s", recipient_workspace_id="w",
                recipient_has_agent=True, state="queued", id="accepted-1", body=args[-1]))
        self._check(red, transport=queued)
        path, receipt = self._receipt("completed")
        green = json.dumps(fixture.reviewed_payload(self, [fixture.green() | {
            "current_evidence_ref": "fresh-pass",
            "reproduction": {"result": "not_reproduced", "evidence_ref": "fresh-proof"},
        }]))
        source_calls = 0

        def edit_during_probe(config):
            nonlocal source_calls
            source_calls += 1
            if source_calls == 4:  # validation just before the atomic journal replacement
                runtime.save(path, receipt | {"outcome": "not_delivered"})
            return "a" * 40

        with patch.object(delivery, "steer") as transport:
            with self.assertRaisesRegex(RuntimeError, "reconciled receipt changed"):
                self._check(green, source_revision=edit_during_probe)
            transport.assert_not_called()
        self.assertEqual(source_calls, 4)
        self.assertFalse(self.events("regression_recovery_verified"))
        self.assertFalse(any(event.get("status") == "clear" for event in self.events("audit")))
