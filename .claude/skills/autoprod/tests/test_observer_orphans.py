"""Crash/restart after recovering an orphan observer fault, with no live transport."""
import unittest
from unittest.mock import patch
import test_audit as fixture
import runtime
import delivery
import incidents

class ObserverOrphan(unittest.TestCase):
    setUp = fixture.Audit.setUp
    events = fixture.Audit.events
    audit = fixture.Audit.audit

    def test_interrupted_replay_after_intent_is_never_resent(self):
        repo = self.base.parent.resolve()
        self.config["endpoint"]["repo"] = str(repo)
        with patch.object(incidents, "repo_root", side_effect=OSError("probe unavailable")), \
                patch.object(runtime, "observe", side_effect=RuntimeError("original failure")), \
                patch.object(delivery, "cmd") as transport:
            with self.assertRaisesRegex(RuntimeError, "original failure"):
                runtime.check(self.base, self.config, 0)
            transport.assert_not_called()
        self.assertTrue(incidents.pending(self.base))
        self.assertFalse(self.events("incident_intent"))
        with patch.object(incidents, "repo_root", return_value=repo), \
                patch.object(delivery, "endpoint", return_value=self.config["endpoint"]), \
                patch.object(delivery, "cmd", side_effect=KeyboardInterrupt) as transport:
            with self.assertRaises(KeyboardInterrupt):
                self.audit(fixture.green(), slot="resume")
            transport.assert_called_once()
        key, = incidents.pending(self.base)
        self.assertEqual(len(self.events("incident_intent")), 1)
        self.assertFalse(self.events("incident_delivery"))
        with patch.object(incidents, "repo_root", return_value=repo), \
                patch.object(delivery, "cmd") as transport:
            self.assertEqual(self.audit(fixture.green(), slot=2), "pending incident")
            self.assertEqual(incidents.pending(self.base), {key})
            self.assertEqual(len(self.events("incident_intent")), 1)
            transport.assert_not_called()
