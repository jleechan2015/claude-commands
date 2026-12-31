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
            self.assertFalse(self.events("observer_error"))
            self.assertFalse(self.events("incident_blocked"))
            self.assertFalse(incidents.pending(self.base))

    def test_unresolved_incident_blocks_every_promotion_including_landing_corrections(self):
        for slot in (*runtime.STEPS, 1):
            rows=[dict(event="incident_intent",fingerprint="a"*64)]
            self.assertEqual(delivery.integration.decision({"slot":slot},rows,None,["no regression"],{},[]),
                             "pending incident")

    def test_healthy_audit_does_not_dispatch_an_incident(self):
        self.assertEqual(self.audit(test_audit.green()),"clear")
        self.assertFalse(incidents.pending(self.base))

    def test_endpoint_loss_preserves_failure_across_resume_without_send(self):
        repo = self.base.parent.resolve()
        self.config["endpoint"]["repo"] = str(repo)
        with patch.object(incidents, "repo_root", return_value=repo), \
                patch.object(delivery, "endpoint", side_effect=RuntimeError("offline")), \
                patch.object(runtime, "observe", side_effect=ValueError("observer failed")), \
                patch.object(delivery, "cmd") as send:
            with self.assertRaisesRegex(ValueError, "observer failed"):
                runtime.check(self.base, self.config, 0)
            send.assert_not_called()
        self.assertEqual(self.audit(test_audit.green(), slot="resume"), "pending incident")
        self.assertEqual(len(incidents.pending(self.base)), 1)
        self.assertEqual(self.events("incident_delivery")[0]["status"], "failed")

    def test_incident_receipts_and_audit_evidence_share_first_use(self):
        repo = self.base.parent.resolve()
        self.config["endpoint"]["repo"] = str(repo)
        self.assertEqual(self.audit(test_audit.green()), "clear")
        with patch.object(incidents, "repo_root", return_value=repo):
            key = incidents.report(self.base, self.config, "infra", "outage", lambda *_: "sent")
            proof = {field: "incident-"+field for field in incidents.FIELDS}
            for stale in ("new-pass", "new-verification", "baseline-1"):
                with self.subTest(stale=stale), self.assertRaises(ValueError):
                    incidents.close(self.base, self.config, key, dict(proof, green=stale))
            incidents.close(self.base, self.config, key, proof)
        self.assertFalse(incidents.pending(self.base))
        for n, stale in enumerate(("outage", *proof.values())):
            item = dict(test_audit.green(), current_evidence_ref=stale,
                        reproduction=dict(result="not_reproduced", evidence_ref=f"post-{n}"))
            with self.subTest(stale=stale):
                self.assertNotEqual(self.audit(item, slot="resume"), "clear")
        fresh = dict(test_audit.green(), current_evidence_ref="fresh",
                     reproduction=dict(result="not_reproduced", evidence_ref="fresh-replay"))
        self.assertEqual(self.audit(fresh, slot=2), "clear")

    def test_preparation_and_observer_failures_do_not_share_a_repair(self):
        repo = self.base.parent.resolve()
        self.config["endpoint"]["repo"] = str(repo)
        with patch.object(incidents, "repo_root", return_value=repo), patch.object(delivery, "cmd") as send:
            with patch.object(runtime, "endpoint", side_effect=RuntimeError("offline")), \
                    patch.object(delivery, "endpoint", side_effect=RuntimeError("offline")), \
                    self.assertRaisesRegex(RuntimeError, "offline"):
                runtime.check(self.base, self.config, 0)
            send.assert_not_called()
            first, = incidents.pending(self.base)
            self.assertEqual(self.audit(test_audit.green(), slot="resume"), "pending incident")
            with patch.object(runtime, "observe", side_effect=RuntimeError("offline")), \
                    patch.object(delivery, "steer", return_value="sent"), self.assertRaises(RuntimeError):
                runtime.check(self.base, self.config, 1)
            second, = incidents.pending(self.base) - {first}
            incidents.close(self.base, self.config, first, {name: "proof-"+name for name in incidents.FIELDS})
            self.assertEqual(incidents.pending(self.base), {second})

    def test_resource_wait_and_stop_do_not_open_incidents(self):
        with patch.object(runtime, "admission", return_value=False), self.assertRaisesRegex(RuntimeError, "resource"):
            runtime.check(self.base, self.config, 0, admit=True)
        (self.base/"STOP").touch()
        self.assertEqual(runtime.check(self.base, self.config, 0), "expired")
        self.assertFalse(self.events("observer_error"))

    def test_identity_lookup_failure_after_observer_error_is_recovered_on_restart(self):
        repo = self.base.parent.resolve()
        self.config["endpoint"]["repo"] = str(repo)
        # Real recording path, one failed identity lookup after the error row.
        with patch.object(incidents, "repo_root", side_effect=OSError("identity probe failed")) as identity, \
                patch.object(runtime, "observe", side_effect=RuntimeError("original failure")), \
                patch.object(delivery, "cmd") as transport:
            with self.assertRaisesRegex(RuntimeError, "original failure"):
                runtime.check(self.base, self.config, 0)
            transport.assert_not_called()
            identity.assert_called_once()
        self.assertEqual(len(self.events("observer_error")), 1)
        self.assertFalse(self.events("incident_intent"))
        pending_before = incidents.pending(self.base)
        self.assertEqual(len(self.events("incident_recording_failed")), 1)
        # New audit process replays the durable failure, but cannot send to an offline endpoint.
        with patch.object(incidents, "repo_root", return_value=repo), \
                patch.object(delivery, "endpoint", side_effect=RuntimeError("offline")), \
                patch.object(delivery, "cmd") as transport:
            status = self.audit(test_audit.green(), slot="resume")
            self.assertEqual(status, "pending incident")
            self.assertTrue(pending_before)
            transport.assert_not_called()
            key, = incidents.pending(self.base)
            self.assertEqual(len(self.events("incident_intent")), 1)
            self.assertEqual(self.events("incident_delivery")[0]["status"], "failed")
            next_green = dict(test_audit.green(), current_evidence_ref="another-pass",
                              reproduction=dict(result="not_reproduced", evidence_ref="another-check"))
            self.assertEqual(self.audit(next_green, slot=2), "pending incident")
            self.assertEqual(len(self.events("incident_intent")), 1)
            transport.assert_not_called()
            incidents.close(self.base, self.config, key, {name: "proof-"+name for name in incidents.FIELDS})
            verified = dict(test_audit.green(), current_evidence_ref="post-fix-pass",
                            reproduction=dict(result="not_reproduced", evidence_ref="post-fix-check"))
            self.assertEqual(self.audit(verified, slot=3), "clear")

    def test_orphan_observer_error_survives_owner_transfer_without_more_writes(self):
        repo = self.base.parent.resolve()
        self.config["endpoint"]["repo"] = str(repo)
        with patch.object(incidents, "repo_root", side_effect=OSError("identity unavailable")), \
                patch.object(runtime, "observe", side_effect=RuntimeError("original failure")), \
                patch.object(delivery, "cmd") as transport:
            with self.assertRaisesRegex(RuntimeError, "original failure"):
                runtime.check(self.base, self.config, 0)
            transport.assert_not_called()
        before = runtime.history(self.base)
        with runtime.roles.ownership(self.base.parent / "replacement", self.config, claim=True):
            pass
        with patch.object(delivery, "cmd") as transport:
            with self.assertRaisesRegex(RuntimeError, "different run owns workspace"):
                runtime.check(self.base, self.config, 1)
            transport.assert_not_called()
        self.assertEqual(runtime.history(self.base), before)
        self.assertTrue(incidents.pending(self.base))

def resolve_observer_faults(case):
    """Explicit synthetic independent proof for faults exposed by an audit test."""
    assert incidents.pending(case.base), "expected an open observer fault"
    repo = str(case.base.parent.resolve())
    with runtime.roles.ownership(case.base, case.config), \
            patch.object(incidents, "_identity", return_value=repo):
        incidents.replay_pending(case.base, case.config, lambda *_: "unverified")
        for key in sorted(incidents.pending(case.base)):
            proof = {name: f"observer-repair-{key}-{name}" for name in incidents.FIELDS}
            incidents.close(case.base, case.config, key, proof)
    assert not incidents.pending(case.base)
