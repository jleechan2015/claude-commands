"""Offline unit tests for scripts/mairon_pair_chat.py."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent / "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import mairon_pair as pairing  # noqa: E402
import mairon_pair_chat  # noqa: E402


def _make_fake_response(status, payload):
    raw = json.dumps(payload).encode("utf-8")
    resp = io.BytesIO(raw)
    resp.status = status
    return resp


def _tailscale_run(dns_name="Mac.Tailnet.ts.net.", handlers=None, allow_funnel=None):
    key = f"{dns_name.rstrip('.').lower()}:10000"
    if handlers is None:
        handlers = {"/": {"Proxy": "http://127.0.0.1:18796"}}
    serve_cfg = {"Web": {key: {"Handlers": handlers}}}
    if allow_funnel is not None:
        serve_cfg["AllowFunnel"] = allow_funnel

    def fake_run(cmd):
        if cmd == ["tailscale", "status", "--json"]:
            return json.dumps({"Self": {"DNSName": dns_name}})
        if cmd == ["tailscale", "serve", "status", "--json"]:
            return json.dumps(serve_cfg)
        raise AssertionError(f"unexpected command: {cmd}")

    return fake_run


class ChatEndpointTests(unittest.TestCase):
    def test_valid_private_route_normalizes_host_and_pings(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("  tok-secret-123  \n")
            conn = MagicMock()
            conn.getresponse.return_value = _make_fake_response(200, {"ok": True})

            with (
                patch.object(
                    pairing,
                    "_run",
                    side_effect=_tailscale_run(dns_name="MyMac.Example.TS.NET."),
                ),
                patch("mairon_pair_chat.http.client.HTTPSConnection", return_value=conn) as cls,
            ):
                endpoint, bearer, extra = mairon_pair_chat.chat_endpoint(state)

            self.assertEqual(endpoint, "https://mymac.example.ts.net:10000")
            self.assertEqual(bearer, "tok-secret-123")
            self.assertIsNone(extra)
            cls.assert_called_once_with("mymac.example.ts.net", 10000, timeout=12)
            conn.request.assert_called_once_with(
                "POST",
                "/v1/chat",
                '{"op":"ping"}',
                {
                    "Authorization": "Bearer tok-secret-123",
                    "Content-Type": "application/json",
                },
            )
            conn.close.assert_called_once()

    def test_rejects_wrong_proxy_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            with (
                patch.object(
                    pairing,
                    "_run",
                    side_effect=_tailscale_run(
                        handlers={"/": {"Proxy": "http://127.0.0.1:18794"}}
                    ),
                ),
                patch("mairon_pair_chat.http.client.HTTPSConnection") as cls,
            ):
                with self.assertRaisesRegex(
                    pairing.PairingError, "private Mac HTTPS origin"
                ):
                    mairon_pair_chat.chat_endpoint(state)
            cls.assert_not_called()

    def test_rejects_extra_handler_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            handlers = {
                "/": {"Proxy": "http://127.0.0.1:18796"},
                "/other": {"Proxy": "http://127.0.0.1:9999"},
            }
            with (
                patch.object(
                    pairing, "_run", side_effect=_tailscale_run(handlers=handlers)
                ),
                patch("mairon_pair_chat.http.client.HTTPSConnection") as cls,
            ):
                with self.assertRaisesRegex(
                    pairing.PairingError, "private Mac HTTPS origin"
                ):
                    mairon_pair_chat.chat_endpoint(state)
            cls.assert_not_called()

    def test_rejects_funnel_enabled_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            with (
                patch.object(
                    pairing,
                    "_run",
                    side_effect=_tailscale_run(
                        allow_funnel={"mac.tailnet.ts.net:10000": True}
                    ),
                ),
                patch("mairon_pair_chat.http.client.HTTPSConnection") as cls,
            ):
                with self.assertRaisesRegex(
                    pairing.PairingError, "private Mac HTTPS origin"
                ):
                    mairon_pair_chat.chat_endpoint(state)
            cls.assert_not_called()

    def test_rejects_non_200_response_and_closes_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            conn = MagicMock()
            conn.getresponse.return_value = _make_fake_response(401, {"ok": True})

            with (
                patch.object(pairing, "_run", side_effect=_tailscale_run()),
                patch("mairon_pair_chat.http.client.HTTPSConnection", return_value=conn),
            ):
                with self.assertRaisesRegex(
                    pairing.PairingError, "Instinct conversation"
                ):
                    mairon_pair_chat.chat_endpoint(state)
            conn.close.assert_called_once()

    def test_rejects_unexpected_ping_body_and_closes_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bearer").write_text("tok")
            conn = MagicMock()
            conn.getresponse.return_value = _make_fake_response(200, {"ok": False})

            with (
                patch.object(pairing, "_run", side_effect=_tailscale_run()),
                patch("mairon_pair_chat.http.client.HTTPSConnection", return_value=conn),
            ):
                with self.assertRaisesRegex(
                    pairing.PairingError, "Instinct conversation"
                ):
                    mairon_pair_chat.chat_endpoint(state)
            conn.close.assert_called_once()


class ReceiptTests(unittest.TestCase):
    def test_accepts_connected_receipt_with_matching_nonce(self):
        raw = json.dumps({"nonce": "abc-123", "status": "connected"})
        self.assertIs(mairon_pair_chat.receipt(raw, "abc-123"), True)

    def test_rejects_non_dict_json(self):
        for payload in ([], "connected", None, 42):
            with self.subTest(payload=payload):
                with self.assertRaises(pairing.StalePairingReceipt):
                    mairon_pair_chat.receipt(json.dumps(payload), "abc-123")

    def test_rejects_mismatched_nonce(self):
        raw = json.dumps({"nonce": "old", "status": "connected"})
        with self.assertRaises(pairing.StalePairingReceipt):
            mairon_pair_chat.receipt(raw, "new")

    def test_rejects_unconnected_status(self):
        raw = json.dumps({"nonce": "abc-123", "status": "failed"})
        with self.assertRaises(pairing.ConnectionUnconfirmed):
            mairon_pair_chat.receipt(raw, "abc-123")

    def test_rejects_invalid_json(self):
        with self.assertRaises(json.JSONDecodeError):
            mairon_pair_chat.receipt("{not json", "abc-123")


class MainTests(unittest.TestCase):
    def _setup_home(self, tmp, peer="+15551234567"):
        home = Path(tmp)
        state = home / ".local/share/mairon/chat"
        state.mkdir(parents=True)
        (state / "peer").write_text(f" {peer} \n")
        contact = home / ".config/instinct/config.json"
        contact.parent.mkdir(parents=True)
        contact.write_text("{}")
        return home, state, contact

    def test_main_pairs_and_prints_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, state, contact = self._setup_home(tmp)
            stdout = io.StringIO()
            with (
                patch("pathlib.Path.home", return_value=home),
                patch("sys.argv", ["mairon_pair_chat.py", "--device", "iphone-dev"]),
                patch.object(pairing, "_load_contact", return_value="+15551234567"),
                patch.object(pairing, "pair") as mock_pair,
                contextlib.redirect_stdout(stdout),
            ):
                mairon_pair_chat.main()

            mock_pair.assert_called_once()
            args, kwargs = mock_pair.call_args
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
            self.assertIn("No message sent.", stdout.getvalue())
            self.assertTrue((home / "Library/Caches/Mairon/pair.lock").exists())

    def test_main_rejects_mismatched_peer(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, _state, _contact = self._setup_home(tmp, peer="+15550001111")
            with (
                patch("pathlib.Path.home", return_value=home),
                patch("sys.argv", ["mairon_pair_chat.py", "--device", "iphone-dev"]),
                patch.object(pairing, "_load_contact", return_value="+15559998888"),
                patch.object(pairing, "pair") as mock_pair,
            ):
                with self.assertRaisesRegex(
                    pairing.PairingError, "does not match Instinct"
                ):
                    mairon_pair_chat.main()
            mock_pair.assert_not_called()

    def test_main_fails_when_lock_already_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, _state, _contact = self._setup_home(tmp)
            with (
                patch("pathlib.Path.home", return_value=home),
                patch("sys.argv", ["mairon_pair_chat.py", "--device", "iphone-dev"]),
                patch(
                    "mairon_pair_chat.fcntl.flock",
                    side_effect=BlockingIOError("locked"),
                ),
                patch.object(pairing, "pair") as mock_pair,
            ):
                with self.assertRaises(BlockingIOError):
                    mairon_pair_chat.main()
            mock_pair.assert_not_called()

    def test_main_requires_device_argument(self):
        with (
            patch("sys.argv", ["mairon_pair_chat.py"]),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(SystemExit) as ctx:
                mairon_pair_chat.main()
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
