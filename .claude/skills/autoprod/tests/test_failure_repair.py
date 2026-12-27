"""A new failure outside the known journey inventory still requires evidence of repair."""
from unittest.mock import patch
import unittest
import test_audit
import runtime
import delivery
import incidents


class FailureRepair(unittest.TestCase):
    setUp = test_audit.Audit.setUp
    events = test_audit.Audit.events
    audit = test_audit.Audit.audit

    def test_observer_error_stays_pending_during_subsequent_green_audit(self):
        repo = self.base.parent.resolve()
        self.config["endpoint"]["repo"] = str(repo)
        with patch.object(incidents, "repo_root", return_value=repo), \
                patch("observations.endpoint", return_value=self.config["endpoint"]), \
                patch.object(delivery, "steer", return_value="unverified") as send:
            for _ in range(2):
                with patch.object(runtime, "observe", side_effect=RuntimeError("observer failed")), \
                        self.assertRaisesRegex(RuntimeError, "observer failed"):
                    runtime.check(self.base, self.config, 0)
            key, = incidents.pending(self.base)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[-1], "/harness --fix " + key)
            self.assertEqual(self.events("incident_delivery")[0]["status"], "unverified")
            self.assertEqual(self.audit(test_audit.green()), "pending incident")
            self.assertEqual(incidents.pending(self.base), {key})
            incidents.close(self.base, self.config, key, {name: "proof-" + name for name in incidents.FIELDS})
            self.assertFalse(incidents.pending(self.base))

    def test_ownership_loss_stops_the_repair_dispatch(self):
        def transfer(*args):
            with runtime.roles.ownership(self.base.parent / "replacement", self.config, claim=True):
                pass
            raise RuntimeError("original failure")
        with patch.object(runtime,"observe",side_effect=transfer), patch.object(delivery,"steer") as send:
            with self.assertRaisesRegex(RuntimeError,"original failure"):
                runtime.check(self.base,self.config,0)
            send.assert_not_called()
            self.assertTrue(self.events("incident_blocked"))

    def test_unresolved_incident_blocks_every_promotion_including_landing_corrections(self):
        for slot in (*runtime.STEPS, 1):
            rows=[dict(event="incident_intent",fingerprint="a"*64)]
            self.assertEqual(delivery.integration.decision({"slot":slot},rows,None,["no regression"],{},[]),
                             "pending incident")

    def test_healthy_audit_does_not_dispatch_an_incident(self):
        self.assertEqual(self.audit(test_audit.green()),"clear")
        self.assertFalse(incidents.pending(self.base))
