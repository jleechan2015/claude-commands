"""Focused offline edge-case unit tests for scripts/mairon_chat_replay.py."""

import contextlib
import io
import json
import sys
import tempfile
import types
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_chat_replay as replay_mod  # noqa: E402


class _FakeRelay:
    """In-memory stand-in for Relay that records POST payloads."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, body, raw=False):
        self.calls.append((body, raw))
        if not self.responses:
            return 200, {"state": "waiting"}, "application/json"
        return self.responses.pop(0)


def _make_handler_module(on_post, accept_attachment_root=False):
    captured = {}

    def _build_handler(state_dir, token, peer, imsg):
        captured["state_dir"] = state_dir
        captured["token"] = token
        captured["peer"] = peer
        captured["imsg"] = imsg

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                status, payload, content_type = on_post(body, imsg, self.headers)
                if isinstance(payload, bytes):
                    raw = payload
                else:
                    raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, _format, *_args):
                return None

        return _Handler

    def create_handler(state_dir, token, peer, imsg):
        return _build_handler(state_dir, token, peer, imsg)

    def create_handler_with_root(state_dir, token, peer, imsg, attachment_root=None):
        captured["attachment_root"] = attachment_root
        return _build_handler(state_dir, token, peer, imsg)

    mod = types.SimpleNamespace(
        create_handler=create_handler_with_root if accept_attachment_root else create_handler,
        captured=captured,
    )
    return mod


class TestFakeImsg(unittest.TestCase):
    def test_chats_returns_synthetic_peer_metadata(self):
        imsg = replay_mod.FakeImsg()
        result = imsg(["imsg", "chats"])
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["id"], 7)
        self.assertEqual(payload["identifier"], replay_mod.PEER)
        self.assertEqual(payload["service"], "iMessage")

    def test_send_records_command_and_returns_empty_object(self):
        imsg = replay_mod.FakeImsg(send_delay=0.0)
        cmd = ["imsg", "send", "--text", "hello"]
        result = imsg(cmd, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "{}")
        self.assertEqual(imsg.sent, [cmd])

    def test_history_empty_when_reply_at_none_or_before_clock(self):
        clock = replay_mod.Clock()
        clock.now = 5.0
        imsg_none = replay_mod.FakeImsg(reply_at=None, clock=clock)
        imsg_none.ids.append("id-1")
        self.assertEqual(imsg_none(["imsg", "history"]).stdout, "")

        imsg_later = replay_mod.FakeImsg(reply_at=10.0, clock=clock)
        imsg_later.ids.append("id-1")
        self.assertEqual(imsg_later(["imsg", "history"]).stdout, "")

    def test_history_returns_jsonl_rows_with_attachments_once_due(self):
        clock = replay_mod.Clock()
        clock.now = 10.0
        atts = [{"guid": "att-1", "filename": "/tmp/a.png", "mime_type": "image/png"}]
        imsg = replay_mod.FakeImsg(reply_at=10.0, clock=clock, attachments=atts)
        imsg.ids.extend(["id-a", "id-b"])
        result = imsg(["imsg", "history"])
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["text"], "MAIRON id-a | synthetic answer")
        self.assertEqual(rows[1]["text"], "MAIRON id-b | synthetic answer")
        self.assertEqual(rows[0]["attachments"], atts)
        self.assertFalse(rows[0]["is_from_me"])
        self.assertEqual(rows[0]["sender"], replay_mod.PEER)

    def test_unknown_verb_raises_assertion_error(self):
        imsg = replay_mod.FakeImsg()
        with self.assertRaises(AssertionError):
            imsg(["imsg", "delete"])


class TestRunClientAndPolicies(unittest.TestCase):
    def test_pre_tab_stops_immediately_on_error_poll(self):
        clock = replay_mod.Clock()
        clock.now = 0.0
        imsg = replay_mod.FakeImsg(clock=clock)
        relay = _FakeRelay([(200, {"state": "waiting"}, "application/json")])
        shown, state = replay_mod.run_client(
            replay_mod.POLICIES["pre-tab"], relay, "turn-1", clock, imsg, error_polls={1}
        )
        self.assertIsNone(shown)
        self.assertEqual(state, "waiting")
        self.assertEqual(imsg.ids, ["turn-1"])
        # Only initial send was sent; poll 1 errored before posting status.
        self.assertEqual([c[0]["op"] for c in relay.calls], ["send"])

    def test_build7_uncertain_override_propagates_at_poll_cap(self):
        clock = replay_mod.Clock()
        clock.now = 0.0
        imsg = replay_mod.FakeImsg(clock=clock)
        responses = [(200, {"state": "waiting"}, "application/json")]
        responses.extend((200, {"state": "uncertain"}, "application/json") for _ in range(25))
        relay = _FakeRelay(responses)
        shown, state = replay_mod.run_client(
            replay_mod.POLICIES["build7"], relay, "turn-2", clock, imsg, error_polls=set()
        )
        self.assertIsNone(shown)
        self.assertEqual(state, "uncertain")
        # 1 send + exactly 20 status polls.
        self.assertEqual(len(relay.calls), 21)

    def test_candidate_backoff_caps_and_resets_after_error(self):
        clock = replay_mod.Clock()
        clock.now = 10.0
        imsg = replay_mod.FakeImsg(clock=clock)
        # Send, poll 6 (waiting), poll 7 (replied). Polls 1..5 error.
        relay = _FakeRelay([
            (200, {"state": "waiting"}, "application/json"),
            (200, {"state": "waiting"}, "application/json"),
            (200, {"state": "replied"}, "application/json"),
        ])
        shown, state = replay_mod.run_client(
            replay_mod.POLICIES["candidate"],
            relay,
            "turn-3",
            clock,
            imsg,
            error_polls={1, 2, 3, 4, 5},
            horizon=120.0,
        )
        # Delays: 0.5 (err->1.0), 1.0 (err->2.0), 2.0 (err->4.0),
        #         4.0 (err->8.0), 8.0 (err->8.0), 8.0 (ok->0.5), 0.5 (replied)
        self.assertEqual(state, "replied")
        self.assertEqual(shown, round(0.5 + 1.0 + 2.0 + 4.0 + 8.0 + 8.0 + 0.5, 2))
        self.assertEqual(clock.now, 10.0 + 24.0)

    def test_candidate_stops_at_horizon_when_never_replied(self):
        clock = replay_mod.Clock()
        clock.now = 0.0
        imsg = replay_mod.FakeImsg(clock=clock)
        relay = _FakeRelay([(200, {"state": "waiting"}, "application/json")])
        shown, state = replay_mod.run_client(
            replay_mod.POLICIES["candidate"],
            relay,
            "turn-4",
            clock,
            imsg,
            error_polls=set(),
            horizon=2.0,
        )
        self.assertIsNone(shown)
        self.assertEqual(state, "waiting")
        self.assertGreaterEqual(clock.now, 2.0)
        # 1 send + 4 polls at 0.5s increments.
        self.assertEqual(len(relay.calls), 5)


class TestLoadAndPathCleanup(unittest.TestCase):
    def test_load_clears_stale_modules_and_restores_sys_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts_path = Path(tmp)
            (scripts_path / "mairon_chat.py").write_text("VALUE = 42\n", encoding="utf-8")
            cleared_names = (
                "mairon_chat",
                "mairon_poll",
                "mairon_routing",
                "mairon_upload",
                "mairon_thread",
                "mairon_reviews",
                "mairon_decision_delivery",
            )
            stale = types.ModuleType("stale")
            saved = {name: sys.modules.get(name) for name in cleared_names}
            for name in cleared_names:
                sys.modules[name] = stale
            try:
                loaded = replay_mod.load(scripts_path)
                self.assertEqual(loaded.VALUE, 42)
                for name in cleared_names:
                    self.assertNotIn(name, sys.modules)
                self.assertNotIn(str(scripts_path.resolve()), sys.path)
            finally:
                for name, original in saved.items():
                    if original is None:
                        sys.modules.pop(name, None)
                    else:
                        sys.modules[name] = original

    def test_load_restores_sys_path_even_on_exec_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts_path = Path(tmp)
            (scripts_path / "mairon_chat.py").write_text(
                "raise RuntimeError('boom')\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(RuntimeError, "boom"):
                replay_mod.load(scripts_path)
            self.assertNotIn(str(scripts_path.resolve()), sys.path)


class TestFixturesAndRelayAndMedia(unittest.TestCase):
    def test_fixtures_have_expected_signatures_and_mimes(self):
        self.assertEqual(set(replay_mod.FIXTURES), {"image", "video", "file"})
        png_name, png_bytes, png_mime = replay_mod.FIXTURES["image"]
        self.assertTrue(png_name.endswith(".png"))
        self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(png_mime, "image/png")

        mp4_name, mp4_bytes, mp4_mime = replay_mod.FIXTURES["video"]
        self.assertTrue(mp4_name.endswith(".mp4"))
        self.assertIn(b"ftypmp42", mp4_bytes)
        self.assertEqual(mp4_mime, "video/mp4")

        file_name, file_bytes, file_mime = replay_mod.FIXTURES["file"]
        self.assertTrue(file_name.endswith(".txt"))
        self.assertGreater(len(file_bytes), 0)
        self.assertEqual(file_mime, "text/plain")

    def test_relay_handles_json_raw_http_error_and_attachment_root(self):
        def on_post(body, _imsg, headers):
            if headers.get("Authorization") != "Bearer " + replay_mod.TOKEN:
                return 401, {"error": "unauthorized"}, "application/json"
            if body["op"] == "err":
                return 404, {"error": "missing"}, "application/json"
            if body["op"] == "raw":
                return 200, b"abc123", "application/octet-stream"
            return 200, {"ok": True, "echo": body["op"]}, "application/json"

        mod_no_root = _make_handler_module(on_post, accept_attachment_root=False)
        relay = replay_mod.Relay(mod_no_root, replay_mod.FakeImsg(), attachment_root="/ignored")
        try:
            self.assertNotIn("attachment_root", mod_no_root.captured)
            code, payload, ctype = relay.post({"op": "ping"})
            self.assertEqual((code, payload, ctype), (200, {"ok": True, "echo": "ping"}, "application/json"))
            code, raw_bytes, ctype = relay.post({"op": "raw"}, raw=True)
            self.assertEqual((code, raw_bytes, ctype), (200, b"abc123", "application/octet-stream"))
            code, err_payload, ctype = relay.post({"op": "err"})
            self.assertEqual((code, err_payload, ctype), (404, {"error": "missing"}, None))
        finally:
            relay.close()

        mod_with_root = _make_handler_module(on_post, accept_attachment_root=True)
        relay_root = replay_mod.Relay(
            mod_with_root, replay_mod.FakeImsg(), attachment_root="/expected/root"
        )
        try:
            self.assertEqual(mod_with_root.captured["attachment_root"], "/expected/root")
        finally:
            relay_root.close()

    def test_media_exercises_all_fixture_kinds(self):
        import base64

        blobs = {}

        def on_post(body, imsg, _headers):
            op = body["op"]
            if op == "send":
                att = body["attachment"]
                blobs[body["id"]] = (base64.b64decode(att["data"]), att["kind"])
                imsg(["imsg", "send", "--file", att["name"]])
                return 200, {"state": "sent"}, "application/json"
            if op == "status":
                _data, kind = blobs[body["id"]]
                return 200, {"state": "replied", "media": [{"id": "m-1", "kind": kind}]}, "application/json"
            if op == "media":
                data, kind = blobs[body["id"]]
                return 200, data, replay_mod.FIXTURES[kind][2]
            return 400, {"error": op}, "application/json"

        mod = _make_handler_module(on_post, accept_attachment_root=True)
        out = replay_mod.media(mod)
        self.assertEqual(set(out), {"image", "video", "file"})
        for kind, (_name, _data, mime) in replay_mod.FIXTURES.items():
            entry = out[kind]
            self.assertEqual(entry["outbound_http"], 200)
            self.assertTrue(entry["send_has_file_flag"])
            self.assertEqual(entry["inline_media_kind"], kind)
            self.assertEqual(entry["media_http"], 200)
            self.assertEqual(entry["media_content_type"], mime)
            self.assertTrue(entry["media_bytes_equal"])


class TestReplayAndMainCLI(unittest.TestCase):
    def test_replay_unknown_revision_raises_key_error(self):
        with mock.patch.object(replay_mod, "load", return_value=types.SimpleNamespace()):
            with self.assertRaises(KeyError):
                replay_mod.replay([("nonexistent-rev", "/tmp")])

    def test_replay_produces_rows_for_all_scenarios(self):
        def on_post(body, imsg, _headers):
            if body["op"] == "send":
                imsg(["imsg", "send", "--text", body["text"]])
                return 200, {"state": "sent"}, "application/json"
            history = imsg(["imsg", "history"]).stdout
            state = "replied" if history else "waiting"
            return 200, {"state": state}, "application/json"

        mod = _make_handler_module(on_post)
        with mock.patch.object(replay_mod, "load", return_value=mod):
            rows = replay_mod.replay([("pre-tab", "/tmp")])
        self.assertEqual(len(rows), len(replay_mod.SCENARIOS))
        expected_keys = {
            "revision",
            "scenario",
            "ack_ms",
            "relay_reply_available_s",
            "app_shows_reply_s",
            "final_app_state",
        }
        for row in rows:
            self.assertEqual(set(row), expected_keys)
            self.assertEqual(row["revision"], "pre-tab")

    def test_main_missing_subcommand_exits_2(self):
        with mock.patch.object(sys, "argv", ["mairon_chat_replay.py"]):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    replay_mod.main()
        self.assertEqual(ctx.exception.code, 2)

    def test_main_replay_dispatches_and_prints_json(self):
        fake_rows = [{"revision": "candidate", "scenario": "S1"}]
        buf = io.StringIO()
        with mock.patch.object(
            sys, "argv", ["mairon_chat_replay.py", "replay", "--rev", "candidate=/tmp/s"]
        ):
            with mock.patch.object(replay_mod, "replay", return_value=fake_rows) as mock_replay:
                with contextlib.redirect_stdout(buf):
                    replay_mod.main()
        mock_replay.assert_called_once_with([("candidate", "/tmp/s")])
        self.assertEqual(json.loads(buf.getvalue()), fake_rows)

    def test_main_media_dispatches_and_prints_json(self):
        fake_mod = object()
        fake_media = {"image": {"media_bytes_equal": True}}
        buf = io.StringIO()
        with mock.patch.object(
            sys, "argv", ["mairon_chat_replay.py", "media", "--scripts", "/tmp/s"]
        ):
            with mock.patch.object(replay_mod, "load", return_value=fake_mod) as mock_load:
                with mock.patch.object(replay_mod, "media", return_value=fake_media) as mock_media:
                    with contextlib.redirect_stdout(buf):
                        replay_mod.main()
        mock_load.assert_called_once_with("/tmp/s")
        mock_media.assert_called_once_with(fake_mod)
        self.assertEqual(json.loads(buf.getvalue()), fake_media)


if __name__ == "__main__":
    unittest.main()
