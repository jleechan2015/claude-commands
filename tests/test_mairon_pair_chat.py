"""Offline unit tests for scripts/mairon_pair_chat.py."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = str(REPO_ROOT / "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import mairon_pair as pairing  # noqa: E402
import mairon_pair_chat  # noqa: E402


class FakeResponse:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._buf = io.BytesIO(body)

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)


class FakeHTTPSConnection:
    def __init__(self, response: FakeResponse):
        self.response = response
        self.init_args = None
        self.request_args = None
        self.closed = False

    def __call__(self, host, port, timeout=None):
        self.init_args = (host, port, timeout)
        return self

    def request(self, method, path, body=None, headers=None):
        self.request_args = (method, path, body, headers)

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


class TestChatEndpoint(unittest.TestCase):
    def _make_state(self, tmp: str, bearer: str = "secret-bearer-token-1234567890") -> Path:
        state = Path(tmp) / "state"
        state.mkdir(parents=True)
        (state / "bearer").write_text(f"{bearer}\n")
        return state

    def _run_outputs(self, dns_name="MyMac.TailNet.ts.net.", handlers=None, allow_funnel=None):
        key = f"{dns_name.rstrip('.').lower()}:10000"
        if handlers is None:
            handlers = {"/": {"Proxy": "http://127.0.0.1:18796"}}
        status_json = json.dumps({"Self": {"DNSName": dns_name}})
        serve_payload = {"Web": {key: {"Handlers": handlers}}}
        if allow_funnel is not None:
            serve_payload["AllowFunnel"] = allow_funnel
        serve_json = json.dumps(serve_payload)
        return [status_json, serve_json]

    def test_valid_private_origin_and_ping_succeeds(self):
        conn = FakeHTTPSConnection(FakeResponse(200, b'{"ok": true}'))
        with tempfile.TemporaryDirectory() as tmp:
            state = self._make_state(tmp)
            with mock.patch.object(
                pairing, "_run", side_effect=self._run_outputs()
            ), mock.patch.object(mairon_pair_chat.http.client, "HTTPSConnection", conn):
                endpoint, bearer, extra = mairon_pair_chat.chat_endpoint(state)

        self.assertEqual(endpoint, "https://mymac.tailnet.ts.net:10000")
        self.assertEqual(bearer, "secret-bearer-token-1234567890")
        self.assertIsNone(extra)
        self.assertEqual(conn.init_args, ("mymac.tailnet.ts.net", 10000, 12))
        self.assertEqual(conn.request_args[0], "POST")
        self.assertEqual(conn.request_args[1], "/v1/chat")
        self.assertEqual(conn.request_args[2], '{"op":"ping"}')
        self.assertEqual(
            conn.request_args[3],
            {
                "Authorization": "Bearer secret-bearer-token-1234567890",
                "Content-Type": "application/json",
            },
        )
        self.assertTrue(conn.closed)

    def test_rejects_wrong_proxy_handler(self):
        conn = FakeHTTPSConnection(FakeResponse(200, b'{"ok": true}'))
        with tempfile.TemporaryDirectory() as tmp:
            state = self._make_state(tmp)
            outputs = self._run_outputs(handlers={"/": {"Proxy": "http://127.0.0.1:18794"}})
            with mock.patch.object(pairing, "_run", side_effect=outputs), mock.patch.object(
                mairon_pair_chat.http.client, "HTTPSConnection", conn
            ):
                with self.assertRaises(pairing.PairingError) as ctx:
                    mairon_pair_chat.chat_endpoint(state)

        self.assertIn("private Mac HTTPS origin", str(ctx.exception))
        self.assertIsNone(conn.init_args)

    def test_rejects_funnel_enabled_origin(self):
        conn = FakeHTTPSConnection(FakeResponse(200, b'{"ok": true}'))
        with tempfile.TemporaryDirectory() as tmp:
            state = self._make_state(tmp)
            outputs = self._run_outputs(
                allow_funnel={"mymac.tailnet.ts.net:10000": True}
            )
            with mock.patch.object(pairing, "_run", side_effect=outputs), mock.patch.object(
                mairon_pair_chat.http.client, "HTTPSConnection", conn
            ):
                with self.assertRaises(pairing.PairingError) as ctx:
                    mairon_pair_chat.chat_endpoint(state)

        self.assertIn("private Mac HTTPS origin", str(ctx.exception))
        self.assertIsNone(conn.init_args)

    def test_rejects_non_200_ping_and_closes_connection(self):
        conn = FakeHTTPSConnection(FakeResponse(503, b'{"ok": true}'))
        with tempfile.TemporaryDirectory() as tmp:
            state = self._make_state(tmp)
            with mock.patch.object(
                pairing, "_run", side_effect=self._run_outputs()
            ), mock.patch.object(mairon_pair_chat.http.client, "HTTPSConnection", conn):
                with self.assertRaises(pairing.PairingError) as ctx:
                    mairon_pair_chat.chat_endpoint(state)

        self.assertIn("Instinct conversation", str(ctx.exception))
        self.assertTrue(conn.closed)

    def test_rejects_unexpected_ping_payload_and_closes_connection(self):
        conn = FakeHTTPSConnection(FakeResponse(200, b'{"ok": false}'))
        with tempfile.TemporaryDirectory() as tmp:
            state = self._make_state(tmp)
            with mock.patch.object(
                pairing, "_run", side_effect=self._run_outputs()
            ), mock.patch.object(mairon_pair_chat.http.client, "HTTPSConnection", conn):
                with self.assertRaises(pairing.PairingError):
                    mairon_pair_chat.chat_endpoint(state)

        self.assertTrue(conn.closed)


class TestReceipt(unittest.TestCase):
    def test_connected_receipt_with_matching_nonce_returns_true(self):
        raw = json.dumps({"nonce": "abc-123", "status": "connected"})
        self.assertTrue(mairon_pair_chat.receipt(raw, "abc-123"))

    def test_mismatched_nonce_raises_stale_receipt(self):
        raw = json.dumps({"nonce": "old-nonce", "status": "connected"})
        with self.assertRaises(pairing.StalePairingReceipt):
            mairon_pair_chat.receipt(raw, "new-nonce")

    def test_non_dict_payload_raises_stale_receipt(self):
        with self.assertRaises(pairing.StalePairingReceipt):
            mairon_pair_chat.receipt('["connected"]', "abc-123")

    def test_non_connected_status_raises_connection_unconfirmed(self):
        raw = json.dumps({"nonce": "abc-123", "status": "failed"})
        with self.assertRaises(pairing.ConnectionUnconfirmed):
            mairon_pair_chat.receipt(raw, "abc-123")

    def test_invalid_json_raises_value_error(self):
        with self.assertRaises(json.JSONDecodeError):
            mairon_pair_chat.receipt("{not-json", "abc-123")


class TestMain(unittest.TestCase):
    def _setup_home(self, tmp: str, peer: str = "peer-id-1"):
        home = Path(tmp)
        state = home / ".local/share/mairon/chat"
        state.mkdir(parents=True)
        (state / "peer").write_text(f"{peer}\n")
        contact_dir = home / ".config/instinct"
        contact_dir.mkdir(parents=True)
        contact = contact_dir / "config.json"
        contact.write_text("{}")
        return home, state, contact

    def test_main_rejects_mismatched_peer(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, _state, _contact = self._setup_home(tmp, peer="peer-a")
            with mock.patch.object(mairon_pair_chat.Path, "home", return_value=home), mock.patch.object(
                pairing, "_load_contact", return_value="peer-b"
            ), mock.patch.object(pairing, "pair") as pair_mock, mock.patch.object(
                sys, "argv", ["mairon_pair_chat.py", "--device", "dev-1"]
            ):
                with self.assertRaises(pairing.PairingError) as ctx:
                    mairon_pair_chat.main()

            self.assertIn("bridge peer does not match", str(ctx.exception))
            pair_mock.assert_not_called()

    def test_main_invokes_pair_with_chat_paths_and_prints_confirmation(self):
        stdout = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            home, state, contact = self._setup_home(tmp, peer="peer-match")
            with mock.patch.object(mairon_pair_chat.Path, "home", return_value=home), mock.patch.object(
                pairing, "_load_contact", return_value="peer-match"
            ), mock.patch.object(pairing, "pair") as pair_mock, mock.patch.object(
                sys, "argv", ["mairon_pair_chat.py", "--device", "iphone-dev"]
            ), mock.patch.object(sys, "stdout", stdout):
                mairon_pair_chat.main()

            pair_mock.assert_called_once()
            args, kwargs = pair_mock.call_args
            self.assertEqual(args, ("iphone-dev", state, contact))
            self.assertIs(kwargs["get_remote_pair"], mairon_pair_chat.chat_endpoint)
            self.assertIs(kwargs["parse_result"], mairon_pair_chat.receipt)
            self.assertEqual(
                kwargs["copy_to"].keywords,
                {"target": "Library/Caches/mairon-chat.json"},
            )
            self.assertEqual(
                kwargs["read_result"].keywords,
                {"source": "Library/Caches/mairon-chat-result.json"},
            )
            self.assertTrue((home / "Library/Caches/Mairon/pair.lock").exists())

        self.assertIn("No message sent.", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
