"""Crash recovery and atomic group tests for the private run journal."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import journal


class Journal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / "run"
        self.base.mkdir()

    def test_torn_final_record_preserves_prefix_and_quarantines_tail(self):
        journal.write_event(self.base, "harness_fix_intent", fingerprint="abc", attempt=1)
        path = self.base / "events.jsonl"
        prefix = path.read_bytes()
        path.write_bytes(prefix + b'{"event":"harness_fix_delivery","status":"sen')
        self.assertEqual(journal.history(self.base)[0]["event"], "harness_fix_intent")
        journal.write_event(self.base, "audit", slot=2)
        rows = journal.history(self.base)
        self.assertEqual([r["event"] for r in rows], ["harness_fix_intent", "audit"])
        self.assertEqual(rows[0]["fingerprint"], "abc")
        tails = list(self.base.glob("events.jsonl.torn.*"))
        self.assertEqual(len(tails), 1)
        self.assertEqual(tails[0].read_bytes(), b'{"event":"harness_fix_delivery","status":"sen')

    def test_atomic_batch_recovers_after_torn_batch_or_receipt(self):
        journal.write_event(self.base, "harness_fix_intent", fingerprint="abc", attempt=1)
        for kind in ("batch", "receipt", "audit"):
            path = self.base / "events.jsonl"
            with path.open("ab") as stream:
                stream.write(json.dumps({"event":kind}).encode()[:10])
            journal.write_events(self.base, [
                {"event":"batch", "batch":"b1"},
                {"event":"harness_fix_delivery", "status":"sent"},
                {"event":"audit", "slot":3},
            ])
            rows = journal.history(self.base)
            self.assertEqual(rows[0]["event"], "harness_fix_intent")
            self.assertEqual([r["event"] for r in rows[-3:]], ["batch", "harness_fix_delivery", "audit"])
            self.assertEqual(sum(r["event"] == "harness_fix_intent" for r in rows), 1)

    def test_invalid_middle_record_is_rejected(self):
        path = self.base / "events.jsonl"
        path.write_bytes(b'{"event":"one"}\n{broken}\n{"event":"three"}\n')
        with self.assertRaisesRegex(ValueError, "before final torn tail"):
            journal.history(self.base)

    def test_complete_final_record_without_newline_is_preserved(self):
        path = self.base / "events.jsonl"
        path.write_bytes(b'{"event":"existing"}')
        journal.write_event(self.base, "next")
        self.assertEqual([r["event"] for r in journal.history(self.base)], ["existing", "next"])

    def test_records_are_validated_before_replace(self):
        journal.write_event(self.base, "existing")
        path = self.base / "events.jsonl"
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "utc is assigned"):
            journal.write_events(self.base, [{"event":"invalid", "utc":"yesterday"}])
        self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
