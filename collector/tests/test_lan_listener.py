"""Tests for the optional home-LAN listener and its HMAC request signing."""
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

from collector.config import _detect_lan_ipv4, load_config, resolve_lan_host
from collector.server import (
    QuotaHTTPServer,
    RequestSignatureVerifier,
    compute_request_signature,
)
from collector.storage import QuotaStorage

TOKEN = "test-token-0000"
CONTRACT_T = 1700000000
CONTRACT_NONCE = "00112233445566778899aabbccddeeff"
# Shared with the Android test suite: key "test-token-0000", "GET", "/v1/quota".
CONTRACT_HEX = "cdf107c8de97ba1ded8fa4808491e004f4f40991c84463876f6fa293eae1aa38"
SNAPSHOT = {"schemaVersion": 1, "providers": {}}


def _header(t, nonce, *, token=TOKEN, method="GET", path="/v1/quota", signature=None):
    if signature is None:
        signature = compute_request_signature(token, method, path, t, nonce)
    return f"t={t},n={nonce},s={signature}"


class TestResolveLanHost(unittest.TestCase):
    def test_empty_disables_the_listener(self):
        self.assertIsNone(resolve_lan_host("", lookup=lambda: "192.168.1.20"))
        self.assertIsNone(resolve_lan_host("   ", lookup=lambda: "192.168.1.20"))

    def test_auto_returns_rfc1918_addresses(self):
        for address in ("10.0.0.5", "172.16.4.9", "192.168.1.20"):
            self.assertEqual(
                resolve_lan_host("auto", lookup=lambda value=address: value),
                address,
            )

    def test_auto_rejects_public_loopback_cgnat_and_garbage(self):
        for address in (
            "8.8.8.8",
            "127.0.0.1",
            "100.64.0.2",
            "172.15.0.1",
            "172.32.0.1",
            "not-an-ip",
            "",
            None,
        ):
            self.assertIsNone(
                resolve_lan_host("auto", lookup=lambda value=address: value),
                msg=f"{address!r} must never be bound",
            )

    def test_auto_without_a_lookup_result_is_none(self):
        self.assertIsNone(resolve_lan_host("auto", lookup=lambda: None))

    def test_explicit_addresses(self):
        self.assertEqual(resolve_lan_host(" 192.168.1.20 "), "192.168.1.20")
        self.assertEqual(resolve_lan_host("10.0.0.5"), "10.0.0.5")
        self.assertIsNone(resolve_lan_host("8.8.8.8"))
        self.assertIsNone(resolve_lan_host("127.0.0.1"))
        self.assertIsNone(resolve_lan_host("100.64.0.2"))

    def test_detection_never_raises(self):
        with patch("collector.config.subprocess.run", side_effect=OSError("boom")):
            self.assertIsNone(_detect_lan_ipv4())

    def test_lan_host_config_key_and_env_override(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AQM_LAN_HOST", None)
            self.assertEqual(load_config(os.path.join(os.sep, "nonexistent-aqm.json"))["lanHost"], "")
        with patch.dict(os.environ, {"AQM_LAN_HOST": "192.168.1.20"}):
            self.assertEqual(
                load_config(os.path.join(os.sep, "nonexistent-aqm.json"))["lanHost"],
                "192.168.1.20",
            )


class TestRequestSignature(unittest.TestCase):
    def test_shared_contract_vector(self):
        self.assertEqual(
            compute_request_signature(TOKEN, "GET", "/v1/quota", CONTRACT_T, CONTRACT_NONCE),
            CONTRACT_HEX,
        )

    def test_method_is_upper_cased(self):
        self.assertEqual(
            compute_request_signature(TOKEN, "get", "/v1/quota", CONTRACT_T, CONTRACT_NONCE),
            CONTRACT_HEX,
        )

    def test_accepts_a_valid_signature(self):
        verifier = RequestSignatureVerifier(TOKEN, clock=lambda: CONTRACT_T)
        self.assertTrue(
            verifier.verify(_header(CONTRACT_T, CONTRACT_NONCE), "GET", "/v1/quota")
        )

    def test_rejects_expired_and_future_skewed_signatures(self):
        expired = RequestSignatureVerifier(TOKEN, clock=lambda: CONTRACT_T + 300)
        self.assertFalse(expired.verify(_header(CONTRACT_T, CONTRACT_NONCE), "GET", "/v1/quota"))

        future = RequestSignatureVerifier(TOKEN, clock=lambda: CONTRACT_T - 300)
        self.assertFalse(future.verify(_header(CONTRACT_T, CONTRACT_NONCE), "GET", "/v1/quota"))

    def test_rejects_replayed_nonce_then_prunes_it(self):
        now = {"t": CONTRACT_T}
        verifier = RequestSignatureVerifier(TOKEN, clock=lambda: now["t"])
        header = _header(CONTRACT_T, CONTRACT_NONCE)
        self.assertTrue(verifier.verify(header, "GET", "/v1/quota"))
        self.assertFalse(verifier.verify(header, "GET", "/v1/quota"))

        now["t"] = CONTRACT_T + 400
        reused = _header(now["t"], CONTRACT_NONCE)
        self.assertTrue(verifier.verify(reused, "GET", "/v1/quota"))

    def test_rejects_wrong_signature(self):
        verifier = RequestSignatureVerifier(TOKEN, clock=lambda: CONTRACT_T)
        wrong = CONTRACT_HEX[:-1] + ("0" if CONTRACT_HEX[-1] != "0" else "1")
        self.assertFalse(
            verifier.verify(
                _header(CONTRACT_T, CONTRACT_NONCE, signature=wrong), "GET", "/v1/quota"
            )
        )

    def test_empty_token_fails_closed(self):
        for token in ("", "   "):
            verifier = RequestSignatureVerifier(token, clock=lambda: CONTRACT_T)
            self.assertFalse(
                verifier.verify(
                    _header(CONTRACT_T, CONTRACT_NONCE, token=token), "GET", "/v1/quota"
                )
            )

    def test_malformed_headers_are_rejected(self):
        verifier = RequestSignatureVerifier(TOKEN, clock=lambda: CONTRACT_T)
        valid_nonce = CONTRACT_NONCE
        cases = [
            None,
            "",
            "garbage",
            f"n={valid_nonce},s={CONTRACT_HEX}",
            f"t=abc,n={valid_nonce},s={CONTRACT_HEX}",
            f"t={CONTRACT_T},n={valid_nonce}",
            f"t={CONTRACT_T},n=SHORT,s={CONTRACT_HEX}",
            f"t={CONTRACT_T},n={valid_nonce},s=ABCDEF",
            f"t={CONTRACT_T},t={CONTRACT_T},n={valid_nonce},s={CONTRACT_HEX}",
        ]
        for header in cases:
            self.assertFalse(
                verifier.verify(header, "GET", "/v1/quota"),
                msg=f"malformed header accepted: {header!r}",
            )


class _LoopbackLanServer(QuotaHTTPServer):
    """Test seam: the RFC1918 filter lives in resolve_lan_host, not the server.

    A loopback address is injected so the listener can be exercised hermetically,
    and port 0 keeps it off the primary listener's port.
    """

    def _lan_should_skip(self, addr):
        return False

    def _lan_bind_port(self):
        return 0


class _LoopbackLanPortServer(QuotaHTTPServer):
    """Same as _LoopbackLanServer but keeps the real primary-host skip check."""

    def _lan_bind_port(self):
        return 0


class _ListenerTestCase(unittest.TestCase):
    def make_server(self, lookup, *, server_cls=None):
        cls = server_cls or _LoopbackLanServer
        server = cls(
            host="127.0.0.1",
            port=0,
            bearer_token=TOKEN,
            storage=QuotaStorage(db_path=":memory:"),
            config={"activeHoursStart": "00:00", "activeHoursEnd": "23:59"},
            lan_host_spec="auto",
            lan_lookup=lookup,
        )
        self.addCleanup(server.shutdown)
        # Serve the primary listener directly so the LAN watcher never overlaps
        # the deterministic _lan_tick() calls below.
        threading.Thread(target=server.server.serve_forever, daemon=True).start()
        return server

    def lan_base(self, server):
        with server._lan_lock:
            lan_server = server._lan_server
        self.assertIsNotNone(lan_server, "LAN listener is not bound")
        return f"http://{server.lan_address}:{lan_server.server_address[1]}"

    def signed_headers(self, method, path):
        t = int(time.time())
        nonce = secrets.token_hex(16)
        return {
            "X-AQM-Signature": _header(t, nonce, method=method, path=path),
        }

    def get(self, url, headers=None):
        request = urllib.request.Request(url, headers=headers or {})
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def assert_status(self, url, status, headers=None):
        request = urllib.request.Request(url, headers=headers or {})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(ctx.exception.code, status)


class TestListenerAuthentication(_ListenerTestCase):
    def test_lan_refuses_bearer_and_accepts_a_signed_get(self):
        server = self.make_server(lambda: "127.0.0.1")
        server._lan_tick()
        base = self.lan_base(server)

        self.assert_status(
            base + "/v1/quota", 401, {"Authorization": f"Bearer {TOKEN}"}
        )

        with patch("collector.server.collect_all_quotas", return_value=SNAPSHOT) as collect:
            status, data = self.get(
                base + "/v1/quota", self.signed_headers("GET", "/v1/quota")
            )
        self.assertEqual(status, 200)
        self.assertEqual(data, SNAPSHOT)
        collect.assert_called_once()

    def test_lan_signature_excludes_the_query_string(self):
        server = self.make_server(lambda: "127.0.0.1")
        server._lan_tick()
        status, data = self.get(
            self.lan_base(server) + "/v1/history?limit=5",
            self.signed_headers("GET", "/v1/history"),
        )
        self.assertEqual(status, 200)
        self.assertIn("history", data)

    def test_lan_rejects_expired_and_replayed_signatures(self):
        server = self.make_server(lambda: "127.0.0.1")
        server._lan_tick()
        base = self.lan_base(server)

        expired = int(time.time()) - 300
        self.assert_status(
            base + "/v1/quota",
            401,
            {"X-AQM-Signature": _header(expired, secrets.token_hex(16))},
        )

        t = int(time.time())
        nonce = secrets.token_hex(16)
        replay_header = {"X-AQM-Signature": _header(t, nonce)}
        with patch("collector.server.collect_all_quotas", return_value=SNAPSHOT):
            status, _ = self.get(base + "/v1/quota", replay_header)
            self.assertEqual(status, 200)
        self.assert_status(base + "/v1/quota", 401, replay_header)

    def test_primary_accepts_bearer_and_signature(self):
        server = self.make_server(lambda: None)
        base = f"http://127.0.0.1:{server.port}"
        with patch("collector.server.collect_all_quotas", return_value=SNAPSHOT):
            status, data = self.get(base + "/v1/quota", {"Authorization": f"Bearer {TOKEN}"})
            self.assertEqual(status, 200)
            self.assertEqual(data, SNAPSHOT)
            status, _ = self.get(
                base + "/v1/quota", self.signed_headers("GET", "/v1/quota")
            )
            self.assertEqual(status, 200)

    def test_both_listeners_share_the_snapshot_cache(self):
        server = self.make_server(lambda: "127.0.0.1")
        server._lan_tick()
        primary = f"http://127.0.0.1:{server.port}"
        with patch("collector.server.collect_all_quotas", return_value=SNAPSHOT) as collect:
            status, _ = self.get(
                self.lan_base(server) + "/v1/quota",
                self.signed_headers("GET", "/v1/quota"),
            )
            self.assertEqual(status, 200)
            status, data = self.get(
                primary + "/v1/quota", {"Authorization": f"Bearer {TOKEN}"}
            )
            self.assertEqual(status, 200)
            self.assertEqual(data, SNAPSHOT)
        collect.assert_called_once()


class TestLanWatcher(_ListenerTestCase):
    def test_binds_late_closes_on_disappearance_and_rebinds(self):
        state = {"addr": None}
        server = self.make_server(lambda: state["addr"])

        server._lan_tick()
        self.assertIsNone(server.lan_address)

        state["addr"] = "127.0.0.1"
        server._lan_tick()
        self.assertEqual(server.lan_address, "127.0.0.1")
        with patch("collector.server.collect_all_quotas", return_value=SNAPSHOT):
            status, _ = self.get(
                self.lan_base(server) + "/v1/quota",
                self.signed_headers("GET", "/v1/quota"),
            )
        self.assertEqual(status, 200)

        stale_base = self.lan_base(server)
        state["addr"] = None
        server._lan_tick()
        self.assertIsNone(server.lan_address)
        with self.assertRaises(urllib.error.URLError):
            urllib.request.urlopen(stale_base + "/v1/quota", timeout=2)

        state["addr"] = "127.0.0.1"
        server._lan_tick()
        self.assertEqual(server.lan_address, "127.0.0.1")
        with patch("collector.server.collect_all_quotas", return_value=SNAPSHOT):
            status, _ = self.get(
                self.lan_base(server) + "/v1/quota",
                self.signed_headers("GET", "/v1/quota"),
            )
        self.assertEqual(status, 200)

    def test_address_change_closes_the_old_listener_and_retries_a_failed_bind(self):
        state = {"addr": "127.0.0.1"}
        server = self.make_server(lambda: state["addr"])
        server._lan_tick()
        self.assertEqual(server.lan_address, "127.0.0.1")
        with server._lan_lock:
            first = server._lan_server
        self.assertIsNotNone(first)

        # 127.0.0.2 is not assigned on macOS, so the bind fails; the old
        # listener must be gone and the failure retried without raising.
        state["addr"] = "127.0.0.2"
        server._lan_tick()
        self.assertIsNone(server.lan_address)
        with server._lan_lock:
            self.assertIsNone(server._lan_server)
        self.assertEqual(first.socket.fileno(), -1)

        server._lan_tick()
        self.assertIsNone(server.lan_address)

        state["addr"] = "127.0.0.1"
        server._lan_tick()
        self.assertEqual(server.lan_address, "127.0.0.1")
        with server._lan_lock:
            self.assertIsNot(server._lan_server, first)

    def test_skips_an_address_equal_to_the_primary_host(self):
        server = self.make_server(
            lambda: "127.0.0.1", server_cls=_LoopbackLanPortServer
        )
        server._lan_tick()
        self.assertIsNone(server.lan_address)

    def test_watcher_thread_binds_without_a_manual_tick(self):
        server = _LoopbackLanServer(
            host="127.0.0.1",
            port=0,
            bearer_token=TOKEN,
            storage=QuotaStorage(db_path=":memory:"),
            config={"activeHoursStart": "00:00", "activeHoursEnd": "23:59"},
            lan_host_spec="auto",
            lan_lookup=lambda: "127.0.0.1",
            lan_poll_seconds=0.05,
        )
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        deadline = time.monotonic() + 1.0
        while server.lan_address is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(server.lan_address, "127.0.0.1")


class TestCliLanHost(unittest.TestCase):
    @patch("collector.cli.QuotaHTTPServer")
    def test_serve_passes_lan_host_from_flag_and_config(self, mock_server_cls):
        from collector import cli

        mock_server = MagicMock()
        mock_server.serve_forever.side_effect = KeyboardInterrupt
        mock_server_cls.return_value = mock_server

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "bearerToken": "synthetic-test-token",
                        "host": "127.0.0.1",
                        "port": 8741,
                        "lanHost": "10.0.0.5",
                    },
                    handle,
                )
            with patch(
                "sys.argv",
                ["ai-quota-collector", "serve", "--config", cfg_path, "--lan-host", "192.168.1.20"],
            ):
                cli.main()
            self.assertEqual(
                mock_server_cls.call_args.kwargs.get("lan_host_spec"), "192.168.1.20"
            )

            with patch(
                "sys.argv", ["ai-quota-collector", "serve", "--config", cfg_path]
            ):
                cli.main()
            self.assertEqual(
                mock_server_cls.call_args.kwargs.get("lan_host_spec"), "10.0.0.5"
            )


if __name__ == "__main__":
    unittest.main()
