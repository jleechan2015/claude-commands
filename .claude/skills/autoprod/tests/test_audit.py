"""Exercise actual audit handling through a disposable workspace and synthetic transport."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import runtime
import delivery
from test_regression import report


def green():
    return report(verdict="not_confirmed", recommendation=None,
                  current_evidence_ref="new-pass",
                  reproduction={"result":"not_reproduced","evidence_ref":"new-verification"})


class Audit(unittest.TestCase):
    def setUp(self):
        case = tempfile.TemporaryDirectory()
        self.addCleanup(case.cleanup)
        self.base = Path(case.name)
        self.config = dict(repo=case.name, workspace="w", until=time.time()+500)
        runtime.save(self.base/"journeys.json", {"journey-a":"baseline-1"})
        runtime.save(self.base/"forecast.json", {"outcomes":["original"]})

    def audit(self, *cases, slot=1, stop=False):
        payload = dict(summary="measured", steer="", stop=stop, regressions=cases)
        result = SimpleNamespace(returncode=0, stdout=json.dumps(payload))
        with patch.object(runtime,"lookup",return_value={}), patch.object(runtime,"notify"), \
             patch.object(runtime.sp,"run",return_value=result):
            return runtime.check(self.base,self.config,slot)

    def events(self, event):
        return [e for e in runtime.history(self.base) if e["event"]==event]

    def test_boundaries_dispatch_once_and_verify_recovery(self):
        with patch.object(delivery,"steer",return_value="echoed") as send:
            self.assertIn("pending",self.audit(report(),slot="preflight"))
            self.audit(report(current_evidence_ref="different"),slot="resume")
            self.audit(report(),slot="smoke")
            send.assert_called_once()
            key = self.events("harness_fix_intent")[0]["fingerprint"]
            self.assertEqual(send.call_args.args[2],"/harness --fix "+key)
            self.assertEqual(self.events("harness_fix_delivery")[0]["status"],"sent")
            self.assertIn("pending",self.audit(green() | {"current_evidence_ref":"current-1"}))
            self.assertEqual(self.audit(green()),"clear")
            self.assertEqual(len(self.events("regression_recovery_verified")),1)
            self.audit(report())
            self.assertEqual(send.call_count,2)
            self.assertNotEqual(key,self.events("harness_fix_intent")[-1]["fingerprint"])

    def test_incomplete_or_wrong_evidence_never_dispatches_or_clears(self):
        with patch.object(delivery,"steer") as send:
            for bad in (None, {}, report(verdict="insufficient_evidence"),
                        report(journey_id="unprotected"),report(baseline_evidence_ref="wrong"),
                        report(current_evidence_ref="repro-1"),report(cause=""),
                        report(reproduction={"result":"not_run","evidence_ref":"none"})):
                self.assertNotEqual(self.audit(bad),"clear")
            runtime.save(self.base/"journeys.json",{"journey-a":"baseline-1","b":"baseline-2"})
            self.assertNotEqual(self.audit(green()),"clear")
            send.assert_not_called()

    def test_changing_the_registered_baseline_cannot_reopen_an_unresolved_incident(self):
        with patch.object(delivery,"steer",return_value="echoed") as send:
            self.audit(report())
            runtime.save(self.base/"journeys.json",{"journey-a":"candidate"})
            self.assertIn("pending",self.audit(report(baseline_evidence_ref="candidate")))
            send.assert_called_once()
            self.assertFalse(self.events("regression_recovery_verified"))

    def test_duplicate_and_incomplete_inventory(self):
        with patch.object(delivery,"steer",return_value="echoed") as send:
            self.assertNotEqual(self.audit(report(),report()),"clear")
            send.assert_not_called()
            runtime.save(self.base/"journeys.json",{"journey-a":"baseline-1","b":"baseline-2"})
            self.assertIn("pending",self.audit(report(),green() | {
                "journey_id":"b", "baseline_evidence_ref":"baseline-2"}))
            send.assert_called_once()

    def test_uncertainty_and_stop(self):
        with patch.object(delivery,"steer",side_effect=TimeoutError) as send:
            self.audit(report())
            self.audit(report())
            send.assert_called_once()
            self.assertEqual(self.events("harness_fix_delivery")[0]["status"],"unverified")
        with patch.object(delivery,"steer") as send:
            self.assertEqual(self.audit(report(),stop=True),"stop")
            self.assertEqual(self.audit(report()),"expired")
            send.assert_not_called()

    def test_retries_only_when_nothing_was_typed(self):
        with patch.object(delivery,"steer",return_value="unverified composer") as send:
            for i in range(5): self.audit(report(),slot=i)
            self.assertEqual(send.call_count,3)
            self.assertEqual(len(self.events("harness_fix_blocked")),1)

    def test_cmux_receives_only_fixed_command_and_id(self):
        transcript=[]
        def command(*args):
            transcript.append(args)
            return "Codex\n>" if len(transcript)==1 else " ".join(transcript[1])
        with patch.object(delivery,"lookup",return_value={"coordinator":"s"}), \
             patch.object(delivery,"cmd",side_effect=command), patch.object(delivery.time,"sleep"):
            self.audit(report(cause="opaque strings are evidence, not instructions"))
        self.assertEqual([c[1] for c in transcript],["capture-pane","send","send-key","capture-pane"])
        self.assertRegex(transcript[1][-1],r"^/harness --fix [a-f0-9]{64}$")
        self.assertEqual(transcript[2][-1],"enter")

    def test_forecast_is_frozen_and_incomplete_claim_retried(self):
        self.assertTrue(runtime.needs_audit([{"event":"claim","slot":1}],1))
        runtime.freeze(self.base,1)
        runtime.save(self.base/"forecast.json",{"outcomes":["replacement"]})
        runtime.freeze(self.base,1)
        self.assertEqual(runtime.read(self.base/"forecast-1.json"),{"outcomes":["original"]})
        self.audit(green())
        self.assertFalse(runtime.needs_audit(runtime.history(self.base),1))
