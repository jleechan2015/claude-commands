"""Multiple journeys and reports crossing the recovery boundary."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import delivery
import runtime
import test_audit as fixture
from test_regression import report


class Lifecycle(fixture.unittest.TestCase):
    setUp = fixture.Audit.setUp
    audit = fixture.Audit.audit
    reconcile = fixture.Audit.reconcile
    events = fixture.Audit.events

    def test_red_and_green_cannot_be_replayed_after_recovery(self):
        with patch.object(delivery,'steer',return_value="sent") as send:
            self.audit(report())
            self.reconcile()
            self.assertEqual(self.audit(fixture.green()),'clear')
            self.assertNotEqual(self.audit(fixture.green()),'clear')
            self.assertNotEqual(self.audit(report()),'clear')
            send.assert_called_once()
            self.audit(report(current_evidence_ref="red-b",
                              reproduction={"result":"reproduced","evidence_ref":"repro-b"}))
            self.assertEqual(send.call_count,2)

    def test_uncertain_output_cannot_consume_approved_input(self):
        good = json.dumps(dict(summary="measured",stop=False,regressions=[fixture.green()]))
        for invalid in ('  '+good, '{"regressions":[]}', '{"summary":"ok","summary":"no"}'):
            for both in [(invalid,good),(good,invalid)]:
                with patch.object(runtime,"lookup",return_value={}),patch.object(runtime,"notify"), \
                     patch.object(runtime.sp,"run",return_value=SimpleNamespace(returncode=0,stdout="\n".join(both))):
                    with self.assertRaises(ValueError):
                        runtime.check(self.base,self.config,1)
        with patch.object(delivery,'steer') as send:
            self.audit(report(),report(journey_id="extra"))
            self.audit(report(journey_id="extra"),report())
            send.assert_not_called()

    def test_arrival_during_observation_is_too_late(self):
        with patch.object(delivery,"steer",return_value="sent"):
            self.audit(report())
        def complete_while_reading(*args,**kwargs):
            self.reconcile()
            return SimpleNamespace(returncode=0,stdout=json.dumps(
                dict(summary="pass",stop=False,regressions=[fixture.green()])))
        with patch.object(runtime,"lookup",return_value={}),patch.object(runtime,"notify"), \
             patch.object(runtime.sp,"run",side_effect=complete_while_reading):
            self.assertIn("pending",runtime.check(self.base,self.config,2))
        self.assertFalse(self.events("regression_recovery_verified"))

    def test_interrupt_mid_batch_replays_only_missing_dispatch(self):
        runtime.save(self.base/"journeys.json",{"journey-a":"baseline-1","b":"b1"})
        second=report(journey_id="b",baseline_evidence_ref="b1",current_evidence_ref="red-b",
                      reproduction=dict(result="reproduced",evidence_ref="check-b"))
        send_results=[]
        def crash(*args,**kwargs):
            send_results.append(args[2])
            raise KeyboardInterrupt()
        with patch.object(delivery,"steer",side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                self.audit(report(),second)
        with patch.object(delivery,"steer",return_value="sent") as retry:
            self.audit(fixture.green(),fixture.green()|dict(journey_id="b",baseline_evidence_ref="b1"))
            retry.assert_called_once()
            self.assertNotEqual(retry.call_args.args[2],send_results[0])
        self.assertEqual(len(self.events("harness_fix_intent")),2)
        self.assertFalse(self.events("regression_recovery_verified"))

    def test_two_runs_have_different_command_keys(self):
        with patch.object(delivery,"steer",return_value="sent") as send:
            self.audit(report())
            self.base=self.base.parent/"new-run"
            with runtime.roles.ownership(self.base,self.config,claim=True):pass
            runtime.save(self.base/"journeys.json",{"journey-a":"baseline-1"})
            self.audit(report())
            self.assertNotEqual(send.call_args_list[0].args[2],send.call_args_list[1].args[2])
