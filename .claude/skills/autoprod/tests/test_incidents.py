"""Run-scoped incident dispatch and evidence-gated closure."""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import incidents
import journal


class Incidents(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / "repo"
        root.mkdir()
        self.base = Path(temp.name) / "run"
        self.base.mkdir()
        self.config = dict(repo=str(root), started=1, until=time.time() + 60,
                           uuid="run-1", endpoint={"repo": str(root)})
        self.cwd = patch.object(incidents, "repo_root", return_value=root.resolve())
        self.cwd.start()
        self.addCleanup(self.cwd.stop)
        import delivery
        self.endpoint = patch.object(delivery, "endpoint", return_value=self.config["endpoint"])
        self.endpoint.start()
        self.addCleanup(self.endpoint.stop)

    def test_report_records_dispatch_and_duplicate_is_one_send(self):
        sent = []
        send = lambda base, config, key: sent.append(key) or "sent"
        first = incidents.report(self.base, self.config, "failure-a", "red-1", send)
        again = incidents.report(self.base, self.config, "failure-a", "red-1", send)
        self.assertEqual(first, again)
        self.assertEqual(sent, [first])
        self.assertEqual(incidents.pending(self.base), {first})
        rows = journal.history(self.base)
        self.assertTrue(any(r.get("fingerprint") == first and r.get("event") == "incident_intent" for r in rows))
        self.assertTrue(any(r.get("fingerprint") == first and r.get("event") == "incident_delivery" and r.get("status") == "sent" for r in rows))

    def test_later_recurrence_gets_a_new_fingerprint(self):
        send = lambda *args: "sent"
        first = incidents.report(self.base, self.config, "failure-a", "red-1", send)
        proof = dict(red="red-2", cause="cause-2", fix="fix-2", green="green-2",
                     related="related-2", control="control-2", independent="independent-2",
                     protected="protected-2")
        incidents.close(self.base, self.config, first, proof)
        second = incidents.report(self.base, self.config, "failure-a", "red-3", send)
        self.assertNotEqual(first, second)
        self.assertEqual(incidents.pending(self.base), {second})

    def test_wrong_and_nested_repository_are_rejected_before_dispatch(self):
        calls = []
        send = lambda *args: calls.append(args) or "sent"
        other = Path(self.config["repo"]).parent / "other"
        other.mkdir()
        with patch.object(incidents, "repo_root", return_value=other.resolve()):
            with self.assertRaises((ValueError, RuntimeError)):
                incidents.report(self.base, self.config, "failure-a", "red", send)
        nested = Path(self.config["repo"]) / "nested"
        nested.mkdir()
        with patch.object(incidents, "repo_root", return_value=nested.resolve()):
            with self.assertRaises((ValueError, RuntimeError)):
                incidents.report(self.base, self.config, "failure-a", "red", send)
        mismatch = dict(self.config, endpoint={"repo": str(other)})
        with patch.object(incidents, "repo_root", return_value=Path(self.config["repo"]).resolve()):
            with self.assertRaises((ValueError, RuntimeError)):
                incidents.report(self.base, mismatch, "failure-a", "red", send)
        self.assertEqual(calls, [])

    def test_stop_and_expiry_block_dispatch(self):
        calls = []
        send = lambda *args: calls.append(args) or "sent"
        (self.base / "STOP").touch()
        with self.assertRaises((ValueError, RuntimeError)):
            incidents.report(self.base, self.config, "failure-a", "red", send)
        (self.base / "STOP").unlink()
        expired = dict(self.config, until=time.time() - 1)
        with self.assertRaises((ValueError, RuntimeError)):
            incidents.report(self.base, expired, "failure-a", "red", send)
        self.assertEqual(calls, [])

    def test_uncertain_transport_remains_pending_and_deduped(self):
        for status in ("failed", "unverified"):
            with self.subTest(status=status):
                calls = []
                send = lambda *args: calls.append(args) or status
                key = incidents.report(self.base, self.config, status, "red-"+status, send)
                self.assertEqual(incidents.report(self.base, self.config, status, "red-"+status, send), key)
                self.assertEqual(len(calls), 1)
                self.assertEqual(journal.history(self.base)[-1]["status"], status)
                self.assertIn(key, incidents.pending(self.base))

    def test_close_requires_distinct_fresh_evidence_for_every_field(self):
        key = incidents.report(self.base, self.config, "failure-a", "red-1", lambda *args: "sent")
        proof = dict(red="red-2", cause="cause-2", fix="fix-2", green="green-2",
                     related="related-2", control="control-2", independent="independent-2",
                     protected="protected-2")
        for field in proof:
            bad = dict(proof, **{field: ""})
            with self.subTest(field=field), self.assertRaises((ValueError, RuntimeError)):
                incidents.close(self.base, self.config, key, bad)
        reused = dict(proof, control="red-1")
        with self.assertRaises((ValueError, RuntimeError)):
            incidents.close(self.base, self.config, key, reused)
        duplicate = dict(proof, related="red-2")
        with self.assertRaises((ValueError, RuntimeError)):
            incidents.close(self.base, self.config, key, duplicate)
        with self.assertRaises((ValueError, RuntimeError)):
            incidents.close(self.base, self.config, "unknown", proof)
        self.assertEqual(incidents.pending(self.base), {key})
        incidents.close(self.base, self.config, key, proof)
        self.assertEqual(incidents.pending(self.base), set())

    def test_pre_audit_inventory_cannot_be_reused_to_close_incident(self):
        (self.base / "journeys.json").write_text('{"journey":"known-baseline"}')
        key = incidents.report(self.base, self.config, "failure-a", "red-1", lambda *args: "sent")
        proof = dict(red="red-2", cause="cause-2", fix="fix-2", green="green-2",
                     related="related-2", control="known-baseline", independent="independent-2",
                     protected="protected-2")
        with self.assertRaisesRegex(ValueError, "already used"):
            incidents.close(self.base, self.config, key, proof)
        self.assertIn(key, incidents.pending(self.base))

    def test_repeated_source_reserves_new_reference_without_resending(self):
        sent = []
        send = lambda *args: sent.append(args[-1]) or "sent"
        key = incidents.report(self.base, self.config, "same-source", "red-1", send)
        self.assertEqual(incidents.report(self.base, self.config, "same-source", "red-2", send), key)
        proof = dict(red="red-3", cause="cause", fix="fix", green="green", related="related",
                     control="control", independent="independent", protected="protected")
        with self.assertRaisesRegex(ValueError, "already used"):
            incidents.close(self.base, self.config, key, dict(proof, related="red-2"))
        self.assertEqual(sent, [key])

    def test_close_rechecks_effect_identity_at_commit(self):
        key = incidents.report(self.base, self.config, "failure-a", "red-1", lambda *args: "sent")
        proof = dict(red="red-2", cause="cause-2", fix="fix-2", green="green-2",
                     related="related-2", control="control-2", independent="independent-2",
                     protected="protected-2")
        with self.assertRaisesRegex(RuntimeError, "stop|expired"):
            import journal
            replace = journal._replace
            def interrupt(path, data, before_commit=None):
                (self.base / "STOP").touch()
                return replace(path, data, before_commit)
            with patch.object(journal, "_replace", side_effect=interrupt):
                incidents.close(self.base, self.config, key, proof)
        self.assertIn(key, incidents.pending(self.base))

    def test_replacement_between_sending_write_and_hook_cannot_receive_repair(self):
        import delivery
        bound = self.config["endpoint"]
        with patch.object(delivery,"endpoint",side_effect=[bound,dict(bound,process="replacement")]), \
                patch.object(delivery,"cmd") as transport:
            key=incidents.report(self.base,self.config,"fault","red",delivery.send_repair)
        transport.assert_not_called()
        self.assertIn(key,incidents.pending(self.base))
        self.assertEqual(journal.history(self.base)[-1]["status"],"unverified")

    def test_close_endpoint_swap_is_rejected_by_cli_boundary(self):
        key = incidents.report(self.base, self.config, "failure-a", "red-1", lambda *args: "sent")
        proof = dict(red="red-2", cause="cause-2", fix="fix-2", green="green-2",
                     related="related-2", control="control-2", independent="independent-2",
                     protected="protected-2")
        with self.assertRaisesRegex(RuntimeError, "coordinator changed"):
            incidents.close(self.base, self.config, key, proof,
                            lambda: (_ for _ in ()).throw(RuntimeError("coordinator changed")))
        self.assertIn(key, incidents.pending(self.base))


if __name__ == "__main__":
    unittest.main()
