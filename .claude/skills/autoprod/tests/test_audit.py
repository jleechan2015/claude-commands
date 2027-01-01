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
from test_regression import report, review, pattern


def green():
    return report(verdict="not_confirmed", recommendation=None,
                  current_evidence_ref="new-pass",
                  reproduction={"result":"not_reproduced","evidence_ref":"new-verification"})


def reviewed_payload(case, items):
    keys={r["journey_id"]:r["fingerprint"] for r in case.events("harness_fix_intent")}
    def add_proof(item):
        if isinstance(item,dict) and item.get("verdict")=="not_confirmed" and item.get("journey_id") in keys:
            return dict(item,pattern=pattern(keys[item["journey_id"]],item["current_evidence_ref"]))
        return item
    return dict(summary="measured", steer="", stop=False, quality=review(), regressions=list(map(add_proof,items)))


class Audit(unittest.TestCase):
    def setUp(self):
        case = tempfile.TemporaryDirectory()
        self.addCleanup(case.cleanup)
        self.base = Path(case.name)/"run"
        self.config = dict(repo=case.name, workspace="w", uuid="w", started=1, until=time.time()+500)
        self.config["endpoint"]=dict(surface="s",process="agent",repo="repo")
        source=patch.object(runtime,'source_revision',return_value='a'*40)
        source.start()
        self.addCleanup(source.stop)
        binding=patch.object(runtime, "endpoint",return_value=self.config["endpoint"])
        binding.start()
        self.addCleanup(binding.stop)
        with runtime.roles.ownership(self.base,self.config,claim=True): pass
        runtime.save(self.base/"journeys.json", {"journey-a":"baseline-1"})
        runtime.save(self.base/"forecast.json", {"outcomes":["original"]})

    def audit(self, *cases, slot=1, stop=False):
        payload = dict(reviewed_payload(self,cases),stop=stop)
        result = SimpleNamespace(returncode=0, stdout=json.dumps(payload))
        with patch.object(runtime,"lookup",return_value={}), patch.object(runtime,"notify"), \
             patch.object(runtime.sp,"run",return_value=result):
            return runtime.check(self.base,self.config,slot)

    def events(self, event):
        return [e for e in runtime.history(self.base) if e["event"]==event]

    def reconcile(self):
        intent = self.events("harness_fix_intent")[-1]
        key = intent["fingerprint"]
        runtime.save(self.base/"reconciled"/(key+".json"),dict(
            fingerprint=key,attempt=intent["attempt"],outcome="completed",evidence="work/verified-"+key))

    def test_boundaries_dispatch_once_and_verify_recovery(self):
        with patch.object(delivery,"steer",return_value="sent") as send:
            self.assertIn("pending",self.audit(report(),slot="preflight"))
            self.audit(report(current_evidence_ref="different"),slot="resume")
            self.audit(report(),slot="smoke")
            send.assert_called_once()
            key = self.events("harness_fix_intent")[0]["fingerprint"]
            self.assertEqual(send.call_args.args[2],"/harness --fix "+key)
            self.assertEqual(self.events("harness_fix_delivery")[0]["status"],"sent")
            self.assertIn("pending",self.audit(green() | {"current_evidence_ref":"current-1"}))
            self.reconcile()
            self.assertEqual(self.audit(green() | {"current_evidence_ref":"verified-after-repair",
                "reproduction":{"result":"not_reproduced","evidence_ref":"another-check"}}),"clear")
            self.assertEqual(len(self.events("regression_recovery_verified")),1)
            self.audit(report())
            send.assert_called_once()
            self.audit(report(current_evidence_ref="new-red",
                              reproduction={"result":"reproduced","evidence_ref":"independent-new-red"}))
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
        with patch.object(delivery,"steer",return_value="sent") as send:
            self.audit(report())
            runtime.save(self.base/"journeys.json",{"journey-a":"candidate"})
            self.assertIn("pending",self.audit(report(baseline_evidence_ref="candidate")))
            send.assert_called_once()
            self.assertFalse(self.events("regression_recovery_verified"))

    def test_duplicate_and_incomplete_inventory(self):
        with patch.object(delivery,"steer",return_value="sent") as send:
            self.assertNotEqual(self.audit(report(),report()),"clear")
            send.assert_not_called()
            runtime.save(self.base/"journeys.json",{"journey-a":"baseline-1","b":"baseline-2"})
            self.assertIn("pending",self.audit(report(current_evidence_ref="second",
                reproduction=dict(result="reproduced",evidence_ref="repeat")),green() | {
                "journey_id":"b", "baseline_evidence_ref":"baseline-2"}))
            send.assert_called_once()

    def test_uncertainty_and_stop(self):
        with patch.object(delivery,"steer",side_effect=TimeoutError) as send:
            self.audit(report())
            self.audit(report())
            send.assert_called_once()
            self.assertEqual(self.events("harness_fix_delivery")[0]["status"],"unverified")
        with patch.object(delivery,"steer") as send:
            self.assertEqual(self.audit(report(),stop=True),"stop reported")
            self.assertFalse((self.base/"STOP").exists())
            (self.base/"STOP").touch()
            self.assertEqual(self.audit(report()),"expired")
            send.assert_not_called()

    def test_retries_only_when_nothing_was_typed(self):
        with patch.object(delivery,"steer",return_value="identity changed") as send:
            for i in range(5): self.audit(report(current_evidence_ref=f"red-{i}",
                reproduction={"result":"reproduced","evidence_ref":f"check-{i}"}),slot=i)
            self.assertEqual(send.call_count,3)
            self.assertEqual(len(self.events("harness_fix_blocked")),1)

    def test_old_success_cannot_close_later_regression(self):
        with patch.object(delivery,'steer',return_value='sent'):
            self.audit(report())
            self.reconcile()
            self.assertEqual(self.audit(green()),'clear')
            self.audit(report(current_evidence_ref='red-2',
                        reproduction=dict(result="reproduced",evidence_ref="repro-2")))
            self.reconcile()
            self.assertIn('pending',self.audit(green()))
            self.assertEqual(len(self.events('regression_recovery_verified')),1)

    def test_orphan_or_unknown_needs_reconciliation_before_recovery(self):
        for status in ('unverified','intent-only'):
            with self.subTest(status=status):
                with patch.object(delivery,'steer',return_value=status):
                    self.audit(report())
                self.assertIn('pending',self.audit(green()))
                self.assertFalse(self.events('regression_recovery_verified'))

    def test_interrupted_send_requires_receipt_and_new_evidence(self):
        reg=report()
        key=delivery.regression.regression_fingerprint(reg,[],[str(self.base.resolve()),"w",1,self.config["endpoint"]])
        runtime.write_event(self.base,"harness_fix_intent",fingerprint=key,attempt=1,**{
            k:reg[k] for k in ("journey_id","current_evidence_ref","baseline_evidence_ref")})
        self.assertIn("pending",self.audit(green()))
        self.reconcile()
        self.assertIn("pending",self.audit(green()))
        next_green=green() | dict(current_evidence_ref="green-2",
                                  reproduction={"result":"not_reproduced","evidence_ref":"second-verification"})
        self.assertEqual(self.audit(next_green),"clear")

    def test_conflicting_reports_are_rejected_in_either_order(self):
        bad = json.dumps(dict(summary='red',regressions=[report()]))
        ok = json.dumps(dict(summary='green',regressions=[green()]))
        for pair in [(bad,ok),(ok,bad)]:
            output = SimpleNamespace(returncode=0,stdout='\n'.join(pair))
            with patch.object(runtime,'lookup',return_value={}),patch.object(runtime,'notify'), \
                 patch.object(runtime.sp,'run',return_value=output),patch.object(delivery,'steer') as send:
                with self.assertRaises(ValueError):
                    runtime.check(self.base,self.config,0)
                send.assert_not_called()

    def test_cmux_receives_only_fixed_command_and_id(self):
        endpoint=dict(surface="s",process="agent",repo="repo")
        self.config.update(uuid="w",endpoint=endpoint)
        def command(*args):
            self.assertEqual(args[:4],("cmux","agent","message","s"))
            self.assertRegex(args[-1],r"^/harness --fix [a-f0-9]{64}$")
            return json.dumps(dict(recipient_surface_id="s",recipient_workspace_id="w",recipient_has_agent=True,
                state="queued",id="receipt-1",body=args[-1]))
        with patch.object(delivery,"endpoint",return_value=endpoint), \
             patch.object(delivery,"cmd",side_effect=command) as transport:
            self.audit(report(cause="opaque strings are evidence, not instructions"))
            transport.assert_called_once()
        self.assertEqual(self.events("hook_receipt")[0]["message_id"],"receipt-1")
        self.assertEqual(self.events("harness_fix_delivery")[0]["status"],"sent")
        self.assertIn("pending",self.audit(green()))

    def test_forecast_is_frozen_and_incomplete_claim_retried(self):
        self.assertTrue(runtime.needs_audit([{"event":"claim","slot":1}],1))
        runtime.freeze(self.base,1)
        runtime.save(self.base/"forecast.json",{"outcomes":["replacement"]})
        runtime.freeze(self.base,1)
        self.assertEqual(runtime.read(self.base/"forecast-1.json"),{"outcomes":["original"]})
        self.audit(green())
        self.assertFalse(runtime.needs_audit(runtime.history(self.base),1))
