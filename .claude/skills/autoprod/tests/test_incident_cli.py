"""CLI wiring stays inside the approved AutoProd repair boundary."""
import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import incidents


class IncidentCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.base = self.root / "trial-1"
        self.base.mkdir()
        (self.base / "run.json").write_text("{}")
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.config = {"repo": str(self.repo), "started": 1, "until": 9999999999,
                       "endpoint": {"repo": str(self.repo)}}
        self.old_cwd = Path.cwd()
        self.addCleanup(lambda: os.chdir(self.old_cwd))

    def patches(self):
        import delivery, roles, runtime
        return (
            patch.object(runtime, "root", self.root),
            patch.object(runtime, "check_window"),
            patch.object(runtime, "active", return_value=True),
            patch.object(runtime, "check_endpoint"),
            patch.object(incidents, "repo_root", return_value=self.repo.resolve()),
            patch.object(roles, "read", return_value=self.config),
            patch.object(roles, "ownership", return_value=contextlib.nullcontext()),
            patch.object(delivery, "steer", return_value="sent"),
        )

    def test_report_dispatches_only_fixed_repair_command_through_delivery(self):
        import delivery
        sent = []
        def report(base, config, source, ref, send):
            sent.append((base, source, ref, send(base, config, "a" * 64)))
            return "a" * 64
        with contextlib.ExitStack() as stack:
            for p in self.patches():
                stack.enter_context(p)
            sender = stack.enter_context(patch.object(delivery, "steer", return_value="sent"))
            stack.enter_context(patch.object(incidents, "report", side_effect=report))
            with patch("sys.stdout"):
                self.assertEqual(incidents.main(["trial-1", "report", "source-key", "red-proof"]), 0)
        self.assertEqual(sent[0][1:], ("source-key", "red-proof", "sent"))
        sender.assert_called_once_with(self.base, self.config, "/harness --fix " + "a" * 64, repair=True)

    def test_offline_report_is_durable_and_not_resent_after_restart(self):
        import delivery, roles, runtime, journal
        self.config["uuid"] = "workspace"
        with roles.ownership(self.base, self.config, claim=True):
            pass
        roles.save(self.base / "run.json", self.config)
        with patch.object(runtime, "root", self.root), patch.object(runtime, "check_window"), \
                patch.object(incidents, "repo_root", return_value=self.repo.resolve()), \
                patch.object(runtime, "endpoint", side_effect=RuntimeError("offline")), \
                patch.object(delivery, "endpoint", side_effect=RuntimeError("offline")), \
                patch.object(delivery, "cmd") as transport, patch("sys.stdout"):
            self.assertEqual(incidents.main(["trial-1", "report", "fault", "field-report"]), 0)
            self.assertEqual(incidents.main(["trial-1", "report", "fault", "field-report"]), 0)
        transport.assert_not_called()
        self.assertEqual(len(incidents.pending(self.base)), 1)
        self.assertEqual([r["event"] for r in journal.history(self.base)],
                         ["incident_intent", "incident_delivery"])

    def test_close_reads_proof_as_data_and_rejects_extra_command_arguments(self):
        import roles
        proof_file = self.root / "proof.json"
        proof_file.write_text("{}")
        proof = {"red": "red-proof"}
        with contextlib.ExitStack() as stack:
            for p in self.patches():
                stack.enter_context(p)
            reader = stack.enter_context(patch.object(roles, "read", side_effect=[self.config, proof]))
            closer = stack.enter_context(patch.object(incidents, "close", return_value="b" * 64))
            with patch("sys.stdout"):
                self.assertEqual(incidents.main(["trial-1", "close", "b" * 64, str(proof_file)]), 0)
            self.assertEqual(closer.call_args.args[:4],(self.base, self.config, "b" * 64, proof))
            closer.call_args.args[4]()
            with self.assertRaises(ValueError):
                incidents.main(["trial-1", "report", "source-key", "red-proof", "arbitrary-command"])
            self.assertEqual(reader.call_count, 2)


if __name__ == "__main__":
    unittest.main()
