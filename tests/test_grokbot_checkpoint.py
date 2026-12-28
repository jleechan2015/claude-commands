import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / ".claude/skills/grokbot/scripts/checkpoint.py"
URL = "https://grok.com/bot/example"


class CheckpointTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.getenv("OUTPUT_ROOT"))
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        config = self.home / ".config/grokbot/config.json"
        config.parent.mkdir(parents=True)
        self.path = self.home / "existing.json"
        binding = {"writer": "operator", "checkpoint": str(self.path)}
        config.write_text(json.dumps({"owners": {URL: binding}}))
        self.path.write_text(json.dumps({
            "target_url": URL, "state": "DELIVERED", "unrelated": 17,
            "conversation_owner": {"writer": "operator", "state": "READY"},
        }))
        self.payload = self.home / "payload"
        self.payload.write_text("approved message")

    def call(self, marker, action="claim", ticket="", writer="operator"):
        result = subprocess.run(
            [sys.executable, SCRIPT, action, URL, writer, marker, self.payload],
            env={**os.environ, "HOME": str(self.home)},
            text=True, input=ticket, capture_output=True, timeout=20,
        )
        if result.returncode:
            self.assertIn("HOLD", result.stderr)
            return {"state": "HOLD"}
        return json.loads(result.stdout)

    def test_competing_requests_and_interrupted_submission(self):
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.call, ["a", "b"]))
        self.assertCountEqual([r["state"] for r in results], ["PENDING", "HOLD"])
        i = next(i for i, result in enumerate(results) if "ticket" in result)
        marker, ticket = "ab"[i], results[i]["ticket"]
        self.assertEqual(self.call(marker, "submit", "wrong")["state"], "HOLD")
        self.assertEqual(self.call(marker, "submit", ticket)["state"], "UNCERTAIN")
        self.assertEqual(self.call(marker, "submit", ticket)["state"], "HOLD")
        self.assertEqual(self.call("fresh")["state"], "HOLD")
        self.assertEqual(self.call(marker, "confirm", ticket)["state"], "DELIVERED")
        self.assertEqual(self.call(marker), {"state": "DELIVERED"})
        self.payload.write_text("different")
        self.assertEqual(self.call(marker)["state"], "HOLD")
        self.assertEqual(self.call("fresh")["state"], "PENDING")
        self.assertEqual(json.loads(self.path.read_text())["unrelated"], 17)

    def test_legacy_hold_and_wrong_writer_cannot_claim(self):
        self.assertEqual(self.call("m", writer="peer")["state"], "HOLD")
        data = json.loads(self.path.read_text())
        data["conversation_owner"]["state"] = "HOLD"
        self.path.write_text(json.dumps(data))
        self.assertEqual(self.call("m")["state"], "HOLD")
        self.assertEqual(json.loads(self.path.read_text()), data)
