import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent / "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import mairon_pair as pairing  # noqa: E402
import mairon_pair_chat  # noqa: E402


class _FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode("utf-8")


class _FakeHTTPSConnection:
    def __init__(self, host, port, timeout=None, *, response=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._response = response or _FakeResponse(200, {"ok": True})
        self.requests = []
        self.closed = False

    def request(self, method, path, body, headers):
        self.requests.append((method, path, body, headers))

    def getresponse(self):
        return self._response

    def close(self):
        self.closed = True


class MaironPairChatTests(unittest.TestCase):
    def _tailscale_runner(self, *, handler=None, funnel=False, dns="Mac-Mini.Tailnet.ts.net."):
        host = dns.rstrip(".").lower()
        key = f"{host}:10000"
        if handler is None:
            handler = {"/": {"Proxy": "http://127.0.0.1:18796"}}
        serve_cfg = {"Web": {key: {"Handlers": handler}}}
        if funnel:
            serve_cfg["AllowFunnel"] = {key: True}

        def _run(cmd):
            if cmd == ["tailscale", "status", "--json"]:
                return json.dumps({"Self": {"DNSName": dns}})
            if cmd == ["tailscale", "serve", "status", "--json"]:
                return json.dumps(serve_cfg)
            raise AssertionError(f"unexpected command: {cmd}")

        return _run

    def test_chat_endpoint_returns_private_origin_and_bearer(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("  secret-token-123\n")
            created = []

            def _make_conn(host, port, timeout=None):
                conn = _FakeHTTPSConnection(host, port, timeout=timeout)
                created.append(conn)
                return conn

            with (
                patch.object(pairing, "_run", side_effect=self._tailscale_runner()),
                patch.object(mairon_pair_chat.http.client, "HTTPSConnection", side_effect=_make_conn),
            ):
                origin, bearer, extra = mairon_pair_chat.chat_endpoint(state)

            self.assertEqual(origin, "https://mac-mini.tailnet.ts.net:10000")
            self.assertEqual(bearer, "secret-token-123")
            self.assertIsNone(extra)
            self.assertEqual(len(created), 1)
            conn = created[0]
            self.assertEqual(conn.host, "mac-mini.tailnet.ts.net")
            self.assertEqual(conn.port, 10000)
            self.assertEqual(conn.timeout, 12)
            self.assertTrue(conn.closed)
            self.assertEqual(
                conn.requests,
                [
                    (
                        "POST",
                        "/v1/chat",
                        '{"op":"ping"}',
                        {
                            "Authorization": "Bearer secret-token-123",
                            "Content-Type": "application/json",
                        },
                    )
                ],
            )

    def test_chat_endpoint_rejects_wrong_proxy_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            runner = self._tailscale_runner(handler={"/": {"Proxy": "http://127.0.0.1:9999"}})
            with (
                patch.object(pairing, "_run", side_effect=runner),
                patch.object(mairon_pair_chat.http.client, "HTTPSConnection") as conn_cls,
            ):
                with self.assertRaises(pairing.PairingError):
                    mairon_pair_chat.chat_endpoint(state)
            conn_cls.assert_not_called()

    def test_chat_endpoint_rejects_funnel_exposure(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            runner = self._tailscale_runner(funnel=True)
            with (
                patch.object(pairing, "_run", side_effect=runner),
                patch.object(mairon_pair_chat.http.client, "HTTPSConnection") as conn_cls,
            ):
                with self.assertRaises(pairing.PairingError):
                    mairon_pair_chat.chat_endpoint(state)
            conn_cls.assert_not_called()

    def test_chat_endpoint_rejects_non_200_and_closes_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            conn = _FakeHTTPSConnection(
                "mac-mini.tailnet.ts.net",
                10000,
                response=_FakeResponse(503, {"ok": True}),
            )
            with (
                patch.object(pairing, "_run", side_effect=self._tailscale_runner()),
                patch.object(mairon_pair_chat.http.client, "HTTPSConnection", return_value=conn),
            ):
                with self.assertRaises(pairing.PairingError):
                    mairon_pair_chat.chat_endpoint(state)
            self.assertTrue(conn.closed)

    def test_chat_endpoint_rejects_unconfirmed_body_and_closes_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            conn = _FakeHTTPSConnection(
                "mac-mini.tailnet.ts.net",
                10000,
                response=_FakeResponse(200, {"ok": False}),
            )
            with (
                patch.object(pairing, "_run", side_effect=self._tailscale_runner()),
                patch.object(mairon_pair_chat.http.client, "HTTPSConnection", return_value=conn),
            ):
                with self.assertRaises(pairing.PairingError):
                    mairon_pair_chat.chat_endpoint(state)
            self.assertTrue(conn.closed)

    def test_receipt_accepts_matching_connected_payload(self):
        raw = json.dumps({"nonce": "n-123", "status": "connected"})
        self.assertTrue(mairon_pair_chat.receipt(raw, "n-123"))

    def test_receipt_rejects_mismatched_nonce(self):
        raw = json.dumps({"nonce": "old-nonce", "status": "connected"})
        with self.assertRaises(pairing.StalePairingReceipt):
            mairon_pair_chat.receipt(raw, "new-nonce")

    def test_receipt_rejects_non_dict_payload(self):
        with self.assertRaises(pairing.StalePairingReceipt):
            mairon_pair_chat.receipt(json.dumps(["n-123"]), "n-123")

    def test_receipt_rejects_non_connected_status(self):
        raw = json.dumps({"nonce": "n-123", "status": "unreachable"})
        with self.assertRaises(pairing.ConnectionUnconfirmed):
            mairon_pair_chat.receipt(raw, "n-123")

    def test_receipt_raises_on_invalid_json(self):
        with self.assertRaises(json.JSONDecodeError):
            mairon_pair_chat.receipt("{not-json", "n-123")

    def test_main_verifies_peer_and_invokes_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = home / ".local/share/mairon/chat"
            state.mkdir(parents=True)
            (state / "peer").write_text("+15550100\n")
            contact = home / ".config/instinct/config.json"
            contact.parent.mkdir(parents=True)
            contact.write_text("{}")

            captured = {}

            def _fake_pair(device, state_dir, contact_path, **kwargs):
                captured["args"] = (device, state_dir, contact_path)
                captured["kwargs"] = kwargs

            buf = io.StringIO()
            with (
                patch.object(Path, "home", return_value=home),
                patch.object(sys, "argv", ["mairon_pair_chat.py", "--device", "iphone-dev"]),
                patch.object(pairing, "_load_contact", return_value="+15550100"),
                patch.object(pairing, "pair", side_effect=_fake_pair),
                redirect_stdout(buf),
            ):
                mairon_pair_chat.main()

            self.assertEqual(captured["args"], ("iphone-dev", state, contact))
            self.assertIs(captured["kwargs"]["get_remote_pair"], mairon_pair_chat.chat_endpoint)
            self.assertIs(captured["kwargs"]["parse_result"], mairon_pair_chat.receipt)
            self.assertEqual(
                captured["kwargs"]["copy_to"].keywords,
                {"target": "Library/Caches/mairon-chat.json"},
            )
            self.assertEqual(
                captured["kwargs"]["read_result"].keywords,
                {"source": "Library/Caches/mairon-chat-result.json"},
            )
            self.assertIn("No message sent.", buf.getvalue())

    def test_main_rejects_mismatched_peer_without_pairing(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            state = home / ".local/share/mairon/chat"
            state.mkdir(parents=True)
            (state / "peer").write_text("+15550100\n")
            contact = home / ".config/instinct/config.json"
            contact.parent.mkdir(parents=True)
            contact.write_text("{}")

            with (
                patch.object(Path, "home", return_value=home),
                patch.object(sys, "argv", ["mairon_pair_chat.py", "--device", "iphone-dev"]),
                patch.object(pairing, "_load_contact", return_value="+15550199"),
                patch.object(pairing, "pair") as mock_pair,
            ):
                with self.assertRaises(pairing.PairingError):
                    mairon_pair_chat.main()
            mock_pair.assert_not_called()

    def test_main_rejects_overlapping_lock(self):
        import fcntl

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cache = home / "Library/Caches/Mairon"
            cache.mkdir(parents=True)
            lock_path = cache / "pair.lock"
            with lock_path.open("a") as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with (
                    patch.object(Path, "home", return_value=home),
                    patch.object(sys, "argv", ["mairon_pair_chat.py", "--device", "iphone-dev"]),
                    patch.object(pairing, "pair") as mock_pair,
                ):
                    with self.assertRaises(BlockingIOError):
                        mairon_pair_chat.main()
                mock_pair.assert_not_called()


if __name__ == "__main__":
    unittest.main()
