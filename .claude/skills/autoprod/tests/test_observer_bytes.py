"""Ensure undecodable observer output consumes any complete evidence it carries."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_audit as fixture
from test_failure_repair import resolve_observer_faults
import delivery
import runtime
from test_regression import report


class ObserverBytes(unittest.TestCase):
    setUp = fixture.Audit.setUp
    events = fixture.Audit.events

    def test_truncated_recovery_report_cannot_be_reused_after_reconciliation(self):
        with patch.object(delivery, "steer",return_value="sent"):
            self.audit(report())
        old=fixture.reviewed_payload(self,[fixture.green()])
        def observe(data):
            response=SimpleNamespace(returncode=0,stdout=data,stderr=b"")
            with patch.object(runtime,"lookup",return_value={}),patch.object(runtime,"notify"), \
                 patch.object(runtime.sp,"run",return_value=response):
                return runtime.check(self.base,self.config,2)
        with self.assertRaises(UnicodeDecodeError):
            observe(json.dumps(old).encode()+b"\xe2\x82")
        fixture.Audit.reconcile(self)
        old["quality"].update(final_cs="after-cs",final_ponytail="after-pt")
        self.assertNotEqual(observe(json.dumps(old).encode()),"clear")
        self.assertFalse(self.events("regression_recovery_verified"))
        fresh=fixture.green()|dict(current_evidence_ref="after-green",
            reproduction=dict(result="not_reproduced",evidence_ref="after-replay"))
        new=fixture.reviewed_payload(self,[fresh])
        new["quality"]=old["quality"]
        resolve_observer_faults(self)
        self.assertEqual(observe(json.dumps(new).encode()),"clear")
        self.assertEqual(len(self.events("regression_recovery_verified")),1)
    audit = fixture.Audit.audit

    def test_invalid_utf8_after_report_is_rejected_and_consumed(self):
        for stream in ("stdout", "stderr"):
            for returncode in (0, 1):
                with self.subTest(stream=stream, returncode=returncode):
                    self.setUp()
                    stale = report()
                    payload = json.dumps(fixture.reviewed_payload(self, [stale])).encode()
                    broken = payload + b"\xff"
                    stdout = broken if stream == "stdout" else payload
                    stderr = broken if stream == "stderr" else b""

                    def run(*args, **kwargs):
                        # subprocess.run(text=True) decodes both captured streams before returning.
                        if kwargs.get("text"):
                            (stderr if stream == "stderr" else stdout).decode("utf-8")
                        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

                    with patch.object(runtime, "lookup", return_value={}), \
                         patch.object(runtime, "notify"), patch.object(runtime.sp, "run", side_effect=run), \
                         self.assertRaises((UnicodeDecodeError, RuntimeError)):
                        runtime.check(self.base, self.config, 1)

                    rejected = self.events("rejected")
                    self.assertTrue(rejected)
                    self.assertIn(stale["current_evidence_ref"], rejected[-1]["references"])
                    self.assertIn(stale["reproduction"]["evidence_ref"], rejected[-1]["references"])

                    build=fixture.reviewed_payload
                    def payload_with_fresh_reviews(case,items):
                        evidence=build(case,items)
                        evidence["quality"].update(final_cs="new-review",final_ponytail="new-pt")
                        return evidence
                    with patch.object(delivery, "steer",return_value="sent") as send, \
                         patch.object(fixture,"reviewed_payload",side_effect=payload_with_fresh_reviews):
                        self.assertNotEqual(self.audit(stale, slot=2), "clear")
                        send.assert_not_called()
                        fresh = stale | {
                            "current_evidence_ref": "fresh-red-" + stream + str(returncode),
                            "reproduction": {"result": "reproduced",
                                             "evidence_ref": "fresh-check-" + stream + str(returncode)},
                        }
                        self.audit(fresh, slot=3)
                        send.assert_called_once()
