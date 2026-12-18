"""Tests for the optional home-LAN listener and its HMAC request signing."""
import io
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import MagicMock, patch

from collector.config import (
    NetworkFingerprint,
    _detect_lan_ipv4,
    add_trusted_network,
    build_trusted_network_entry,
    detect_network,
    is_trusted,
    load_config,
    normalise_mac,
    resolve_lan_host,
    resolve_trusted_lan_host,
    trusted_network_entries,
)
from collector.server import (
    RESPONSE_SIGNATURE_HEADER,
    QuotaHTTPServer,
    RequestSignatureVerifier,
    _extract_request_nonce,
    compute_request_signature,
    compute_response_signature,
)
import collector.server as server_module
from collector.storage import QuotaStorage

TOKEN = "test-token-0000"
CONTRACT_T = 1700000000
CONTRACT_NONCE = "00112233445566778899aabbccddeeff"
# Shared with the Android test suite: key "test-token-0000", "GET", "/v1/quota".
CONTRACT_HEX = "cdf107c8de97ba1ded8fa4808491e004f4f40991c84463876f6fa293eae1aa38"
# Shared response vector: nonce, status 200, body b'{"ok":true}'.
CONTRACT_RESPONSE_STATUS = 200
CONTRACT_RESPONSE_BODY = b'{"ok":true}'
CONTRACT_RESPONSE_HEX = "8fe8440ef9df5ec9f9f2ce31be6e506510e49a06a05494ee00c5ed367644294e"
SNAPSHOT = {"schemaVersion": 1, "providers": {}}

# Synthetic, locally-administered MAC (not a real device) and RFC1918 fixtures.
GATEWAY_MAC = "02:00:00:00:00:01"
HOME = {"name": "home", "subnet": "192.168.1.0/24", "gatewayMac": GATEWAY_MAC}
OFFICE = {"name": "office", "subnet": "10.0.0.0/24"}


def fingerprint(
    ipv4="192.168.1.20",
    prefix=24,
    gateway_ip="192.168.1.1",
    gateway_mac=GATEWAY_MAC,
    iface="en0",
):
    return NetworkFingerprint(
        iface=iface,
        ipv4=ipv4,
        prefix=prefix,
        gateway_ip=gateway_ip,
        gateway_mac=gateway_mac,
    )


def _header(t, nonce, *, token=TOKEN, method="GET", path="/v1/quota", signature=None):
    if signature is None:
        signature = compute_request_signature(token, method, path, t, nonce)
    return f"t={t},n={nonce},s={signature}"


def _read_text(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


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


class TestMacNormalisation(unittest.TestCase):
    def test_pads_and_lower_cases_macos_style_output(self):
        self.assertEqual(normalise_mac("2:0:0:0:0:1"), GATEWAY_MAC)
        self.assertEqual(normalise_mac("02:00:00:00:00:01"), GATEWAY_MAC)
        self.assertEqual(normalise_mac("  2:0:0:0:0:1  "), GATEWAY_MAC)
        self.assertEqual(normalise_mac("0A:0B:0C:0D:0E:0F"), "0a:0b:0c:0d:0e:0f")

    def test_rejects_incomplete_and_malformed_values(self):
        for value in ("(incomplete)", "", "   ", None, "2:0:0:0:0", "2:0:0:0:0:1:1", "zz:00:00:00:00:01"):
            self.assertIsNone(normalise_mac(value), msg=f"{value!r} must not normalise")


class TestIsTrusted(unittest.TestCase):
    def test_subnet_match_returns_the_entry_name(self):
        self.assertEqual(is_trusted(fingerprint(), [HOME]), "home")
        self.assertEqual(is_trusted(fingerprint(ipv4="10.0.0.9"), [HOME, OFFICE]), "office")

    def test_subnet_mismatch_is_not_trusted(self):
        self.assertIsNone(is_trusted(fingerprint(ipv4="192.168.2.20"), [HOME]))

    def test_gateway_mac_match_mismatch_and_absent(self):
        self.assertEqual(is_trusted(fingerprint(), [HOME]), "home")
        self.assertIsNone(is_trusted(fingerprint(gateway_mac="02:00:00:00:00:02"), [HOME]))
        self.assertIsNone(is_trusted(fingerprint(gateway_mac=None), [HOME]))
        subnet_only = {"name": "home", "subnet": "192.168.1.0/24"}
        self.assertEqual(is_trusted(fingerprint(gateway_mac=None), [subnet_only]), "home")

    def test_padded_and_unpadded_macs_are_equivalent(self):
        entry = {"name": "home", "subnet": "192.168.1.0/24", "gatewayMac": "2:0:0:0:0:1"}
        self.assertEqual(is_trusted(fingerprint(gateway_mac=GATEWAY_MAC), [entry]), "home")

    def test_empty_and_missing_trust_lists_fail_closed(self):
        self.assertIsNone(is_trusted(fingerprint(), []))
        self.assertIsNone(is_trusted(fingerprint(), None))
        self.assertIsNone(is_trusted(fingerprint(), {}))
        self.assertIsNone(is_trusted(None, [HOME]))

    def test_public_or_wildcard_subnets_are_ignored(self):
        for subnet in ("0.0.0.0/0", "8.8.8.0/24", "100.64.0.0/10", "not-a-subnet"):
            entry = {"name": "unsafe", "subnet": subnet}
            self.assertIsNone(
                is_trusted(fingerprint(ipv4="8.8.8.8", prefix=32), [entry]),
                msg=f"{subnet} must never be trusted",
            )
            self.assertIsNone(is_trusted(fingerprint(), [entry]))

    def test_invalid_gateway_mac_in_config_fails_closed(self):
        entry = {"name": "home", "subnet": "192.168.1.0/24", "gatewayMac": "(incomplete)"}
        self.assertIsNone(is_trusted(fingerprint(), [entry]))


class TestDetectNetwork(unittest.TestCase):
    ROUTE = (
        "   route to: default\n"
        "destination: default\n"
        "       mask: default\n"
        "    gateway: 192.168.1.1\n"
        "  interface: en0\n"
        "      flags: <UP,GATEWAY,DONE,STATIC,PRCLONING>\n"
    )

    def runner(self, overrides=None):
        responses = {
            ("/sbin/route", "-n", "get", "default"): self.ROUTE,
            ("/usr/sbin/ipconfig", "getifaddr", "en0"): "192.168.1.20\n",
            ("/usr/sbin/ipconfig", "getoption", "en0", "subnet_mask"): "255.255.255.0\n",
            ("/usr/sbin/arp", "-n", "192.168.1.1"): (
                "? (192.168.1.1) at 2:0:0:0:0:1 on en0 ifscope [ethernet]\n"
            ),
        }
        responses.update(overrides or {})
        return lambda command: responses.get(tuple(command))

    def test_detects_interface_address_prefix_gateway_and_mac(self):
        self.assertEqual(
            detect_network(self.runner()),
            NetworkFingerprint(
                iface="en0",
                ipv4="192.168.1.20",
                prefix=24,
                gateway_ip="192.168.1.1",
                gateway_mac=GATEWAY_MAC,
            ),
        )

    def test_missing_subnet_mask_falls_back_to_24(self):
        run = self.runner({("/usr/sbin/ipconfig", "getoption", "en0", "subnet_mask"): None})
        self.assertEqual(detect_network(run).prefix, 24)

    def test_non_standard_subnet_mask_is_honoured(self):
        run = self.runner({("/usr/sbin/ipconfig", "getoption", "en0", "subnet_mask"): "255.255.0.0\n"})
        self.assertEqual(detect_network(run).prefix, 16)

    def test_incomplete_arp_leaves_the_gateway_mac_none(self):
        run = self.runner(
            {("/usr/sbin/arp", "-n", "192.168.1.1"): "? (192.168.1.1) at (incomplete) on en0 [ethernet]\n"}
        )
        detected = detect_network(run)
        self.assertEqual(detected.ipv4, "192.168.1.20")
        self.assertIsNone(detected.gateway_mac)

    def test_no_default_route_or_address_is_none(self):
        self.assertIsNone(detect_network(lambda command: None))

    def test_detection_never_raises(self):
        def boom(command):
            raise OSError("boom")

        self.assertIsNone(detect_network(boom))


class TestResolveTrustedLanHost(unittest.TestCase):
    def test_auto_binds_only_inside_a_trusted_subnet(self):
        self.assertEqual(
            resolve_trusted_lan_host("auto", [HOME], detect=lambda: fingerprint()),
            "192.168.1.20",
        )
        self.assertIsNone(
            resolve_trusted_lan_host(
                "auto", [HOME], detect=lambda: fingerprint(ipv4="192.168.2.20")
            )
        )

    def test_empty_trust_list_never_binds(self):
        self.assertIsNone(resolve_trusted_lan_host("auto", [], detect=lambda: fingerprint()))
        self.assertIsNone(resolve_trusted_lan_host("auto", None, detect=lambda: fingerprint()))

    def test_explicit_ipv4_is_subject_to_the_same_trust_check(self):
        self.assertEqual(
            resolve_trusted_lan_host("192.168.1.50", [HOME], detect=lambda: fingerprint()),
            "192.168.1.50",
        )
        self.assertIsNone(
            resolve_trusted_lan_host("192.168.1.50", [OFFICE], detect=lambda: fingerprint())
        )
        self.assertIsNone(
            resolve_trusted_lan_host("10.0.0.5", [HOME], detect=lambda: fingerprint())
        )
        self.assertIsNone(
            resolve_trusted_lan_host("8.8.8.8", [{"name": "any", "subnet": "0.0.0.0/0"}], detect=lambda: fingerprint())
        )

    def test_gateway_mac_mismatch_and_missing_detection_fail_closed(self):
        self.assertIsNone(
            resolve_trusted_lan_host(
                "auto", [HOME], detect=lambda: fingerprint(gateway_mac="02:00:00:00:00:02")
            )
        )
        self.assertIsNone(resolve_trusted_lan_host("auto", [HOME], detect=lambda: None))

    def test_detection_exceptions_fail_closed(self):
        def boom():
            raise RuntimeError("boom")

        self.assertIsNone(resolve_trusted_lan_host("auto", [HOME], detect=boom))

    def test_empty_lan_host_stays_disabled(self):
        self.assertIsNone(resolve_trusted_lan_host("", [HOME], detect=lambda: fingerprint()))


class TestTrustedNetworkConfig(unittest.TestCase):
    def test_default_is_an_empty_list(self):
        self.assertEqual(
            load_config(os.path.join(os.sep, "nonexistent-aqm-trust.json"))["lanTrustedNetworks"],
            [],
        )

    def test_build_entry_refuses_public_networks(self):
        with self.assertRaises(ValueError):
            build_trusted_network_entry(fingerprint(ipv4="8.8.8.8", prefix=32))

    def test_build_entry_uses_the_actual_network_and_name(self):
        entry = build_trusted_network_entry(fingerprint(ipv4="192.168.1.20"), "home")
        self.assertEqual(entry, {"name": "home", "subnet": "192.168.1.0/24", "gatewayMac": GATEWAY_MAC})
        self.assertEqual(
            build_trusted_network_entry(fingerprint(), include_gateway_mac=False),
            {"name": "en0 network", "subnet": "192.168.1.0/24"},
        )

    def test_add_trusted_network_dedupes_by_subnet_and_mac(self):
        cfg = {"lanTrustedNetworks": []}
        entry = build_trusted_network_entry(fingerprint(), "home")
        self.assertTrue(add_trusted_network(cfg, entry))
        self.assertFalse(add_trusted_network(cfg, dict(entry)))
        self.assertEqual(cfg["lanTrustedNetworks"], [entry])

        other_router = dict(entry, gatewayMac="02:00:00:00:00:02")
        self.assertTrue(add_trusted_network(cfg, other_router))
        self.assertEqual(len(cfg["lanTrustedNetworks"]), 2)

    def test_trusted_network_entries_tolerates_malformed_config(self):
        self.assertEqual(trusted_network_entries({}), [])
        self.assertEqual(trusted_network_entries({"lanTrustedNetworks": "nope"}), [])
        self.assertEqual(trusted_network_entries({"lanTrustedNetworks": [HOME]}), [HOME])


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

    def test_rejects_replay_of_a_future_skewed_signature_until_it_expires(self):
        # Client clock 100s ahead: t stays valid until now = t + 120, so the nonce
        # must be remembered that long, not just 120s after it was first seen.
        now = {"t": CONTRACT_T - 100}
        verifier = RequestSignatureVerifier(TOKEN, clock=lambda: now["t"])
        header = _header(CONTRACT_T, CONTRACT_NONCE)
        self.assertTrue(verifier.verify(header, "GET", "/v1/quota"))
        now["t"] = CONTRACT_T - 100 + 121
        self.assertFalse(verifier.verify(header, "GET", "/v1/quota"))
        now["t"] = CONTRACT_T + 120
        self.assertFalse(verifier.verify(header, "GET", "/v1/quota"))

    def test_rejects_unexpected_header_fields(self):
        verifier = RequestSignatureVerifier(TOKEN, clock=lambda: CONTRACT_T)
        header = _header(CONTRACT_T, CONTRACT_NONCE) + ",foo=bar"
        self.assertFalse(verifier.verify(header, "GET", "/v1/quota"))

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


class TestResponseSignature(unittest.TestCase):
    def test_shared_contract_vector(self):
        self.assertEqual(
            compute_response_signature(
                TOKEN, CONTRACT_NONCE, CONTRACT_RESPONSE_STATUS, CONTRACT_RESPONSE_BODY
            ),
            CONTRACT_RESPONSE_HEX,
        )

    def test_signature_binds_token_nonce_status_and_body(self):
        base = compute_response_signature(
            TOKEN, CONTRACT_NONCE, CONTRACT_RESPONSE_STATUS, CONTRACT_RESPONSE_BODY
        )
        self.assertNotEqual(
            base,
            compute_response_signature(
                "other-token-0000",
                CONTRACT_NONCE,
                CONTRACT_RESPONSE_STATUS,
                CONTRACT_RESPONSE_BODY,
            ),
        )
        self.assertNotEqual(
            base,
            compute_response_signature(
                TOKEN,
                "ff" * 16,
                CONTRACT_RESPONSE_STATUS,
                CONTRACT_RESPONSE_BODY,
            ),
        )
        self.assertNotEqual(
            base,
            compute_response_signature(
                TOKEN, CONTRACT_NONCE, 201, CONTRACT_RESPONSE_BODY
            ),
        )
        self.assertNotEqual(
            base,
            compute_response_signature(
                TOKEN, CONTRACT_NONCE, CONTRACT_RESPONSE_STATUS, b'{"ok":false}'
            ),
        )

    def test_extract_request_nonce_survives_malformed_and_expired_fields(self):
        nonce = CONTRACT_NONCE
        for header in (
            f"t=1,n={nonce},s=short",
            f"t=abc,n={nonce},s={CONTRACT_HEX}",
            f"n={nonce},s={CONTRACT_HEX}",
            f"t=1700000000,n={nonce}",
            f"n={nonce}",
        ):
            self.assertEqual(_extract_request_nonce(header), nonce, msg=header)
        for header in (None, "", "garbage", "t=1,n=SHORT,s=x", f"t=1,n={nonce}x,s=x"):
            self.assertEqual(_extract_request_nonce(header), "", msg=repr(header))


class _LoopbackLanServer(QuotaHTTPServer):
    """Test seam: `lan_lookup` injects an address directly, bypassing trust.

    A loopback address is injected so the listener can be exercised hermetically,
    and port 0 keeps it off the primary listener's port. Trust gating itself is
    covered by TestTrustGatedWatcher, which goes through the real resolver.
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
        return self.signed_headers_for(method, path)[0]

    def signed_headers_for(self, method, path, *, t=None, nonce=None):
        t = int(time.time()) if t is None else t
        nonce = secrets.token_hex(16) if nonce is None else nonce
        return {"X-AQM-Signature": _header(t, nonce, method=method, path=path)}, nonce

    def request_raw(self, url, headers=None, *, method=None, data=None):
        request = urllib.request.Request(
            url, data=data, headers=headers or {}, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), exc.headers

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


class TestLanResponseAuth(_ListenerTestCase):
    def assert_signed_response(self, headers, nonce, status, body):
        signature = headers.get(RESPONSE_SIGNATURE_HEADER)
        self.assertIsNotNone(signature, f"Missing {RESPONSE_SIGNATURE_HEADER}")
        self.assertEqual(
            compute_response_signature(TOKEN, nonce, status, body), signature
        )

    def test_lan_200_responses_are_signed(self):
        server = self.make_server(lambda: "127.0.0.1")
        server._lan_tick()
        base = self.lan_base(server)

        with patch("collector.server.collect_all_quotas", return_value=SNAPSHOT):
            headers, nonce = self.signed_headers_for("GET", "/v1/quota")
            status, body, response_headers = self.request_raw(base + "/v1/quota", headers)
            self.assertEqual(status, 200)
            self.assert_signed_response(response_headers, nonce, status, body)

            headers, nonce = self.signed_headers_for("POST", "/v1/quota/refresh")
            status, body, response_headers = self.request_raw(
                base + "/v1/quota/refresh", headers, data=b""
            )
            self.assertEqual(status, 200)
            self.assert_signed_response(response_headers, nonce, status, body)

        headers, nonce = self.signed_headers_for("GET", "/v1/health")
        status, body, response_headers = self.request_raw(base + "/v1/health", headers)
        self.assertEqual(status, 200)
        self.assert_signed_response(response_headers, nonce, status, body)

    def test_lan_401_responses_are_signed_with_available_nonce(self):
        server = self.make_server(lambda: "127.0.0.1")
        server._lan_tick()
        base = self.lan_base(server)
        url = base + "/v1/quota"

        expired_nonce = secrets.token_hex(16)
        expired_header = {
            "X-AQM-Signature": _header(int(time.time()) - 300, expired_nonce)
        }
        status, body, response_headers = self.request_raw(url, expired_header)
        self.assertEqual(status, 401)
        self.assert_signed_response(response_headers, expired_nonce, status, body)

        wrong_nonce = secrets.token_hex(16)
        wrong_header = {
            "X-AQM-Signature": _header(
                int(time.time()), wrong_nonce, signature="0" * 64
            )
        }
        status, body, response_headers = self.request_raw(url, wrong_header)
        self.assertEqual(status, 401)
        self.assert_signed_response(response_headers, wrong_nonce, status, body)

        for headers in ({}, {"X-AQM-Signature": "garbage"}, {"X-AQM-Signature": "t=1,n=SHORT,s=x"}):
            status, body, response_headers = self.request_raw(url, headers)
            self.assertEqual(status, 401)
            self.assert_signed_response(response_headers, "", status, body)

    def test_lan_404_and_400_responses_are_signed(self):
        server = self.make_server(lambda: "127.0.0.1")
        server._lan_tick()
        base = self.lan_base(server)

        headers, nonce = self.signed_headers_for("GET", "/v1/unknown")
        status, body, response_headers = self.request_raw(
            base + "/v1/unknown", headers
        )
        self.assertEqual(status, 404)
        self.assert_signed_response(response_headers, nonce, status, body)

        headers, nonce = self.signed_headers_for("POST", "/v1/config/active-hours")
        headers["Content-Type"] = "application/json"
        status, body, response_headers = self.request_raw(
            base + "/v1/config/active-hours", headers, data=b"{"
        )
        self.assertEqual(status, 400)
        self.assert_signed_response(response_headers, nonce, status, body)

    def test_lan_501_unsupported_method_error_response_is_signed(self):
        server = self.make_server(lambda: "127.0.0.1")
        server._lan_tick()
        base = self.lan_base(server)

        headers, nonce = self.signed_headers_for("DELETE", "/v1/quota")
        status, body, response_headers = self.request_raw(
            base + "/v1/quota", headers, method="DELETE"
        )
        self.assertEqual(status, 501)
        self.assert_signed_response(response_headers, nonce, status, body)
        self.assertIn(b"error", body)

    def test_primary_bearer_responses_do_not_emit_response_signature(self):
        server = self.make_server(lambda: "127.0.0.1")
        server._lan_tick()
        primary = f"http://127.0.0.1:{server.port}"
        with patch("collector.server.collect_all_quotas", return_value=SNAPSHOT):
            status, body, response_headers = self.request_raw(
                primary + "/v1/quota", {"Authorization": f"Bearer {TOKEN}"}
            )
            self.assertEqual(status, 200)
            self.assertIsNone(response_headers.get(RESPONSE_SIGNATURE_HEADER))

            headers, _ = self.signed_headers_for("GET", "/v1/quota")
            status, body, response_headers = self.request_raw(
                primary + "/v1/quota", headers
            )
            self.assertEqual(status, 200)
            self.assertIsNone(response_headers.get(RESPONSE_SIGNATURE_HEADER))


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

        # Simulate the bind failure: Linux routes all of 127.0.0.0/8 to lo, so an
        # unassigned loopback address only fails to bind on macOS. The old
        # listener must be gone and the failure retried without raising.
        real_server_cls = server_module.ThreadingHTTPServer

        def failing_bind(address, handler, *args, **kwargs):
            if address[0] == "127.0.0.2":
                raise OSError("simulated bind failure")
            return real_server_cls(address, handler, *args, **kwargs)

        state["addr"] = "127.0.0.2"
        with patch("collector.server.ThreadingHTTPServer", side_effect=failing_bind):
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


class _LoopbackBindTrustedServer(QuotaHTTPServer):
    """Trust-gated watcher on loopback: the resolved address stays RFC1918.

    `_lan_bind_address` swizzles only the socket address so trust transitions can
    be exercised without owning 192.168.1.20; `lan_address` still reports the
    trusted address the collector would really bind.
    """

    def _lan_should_skip(self, addr):
        return False

    def _lan_bind_port(self):
        return 0

    def _lan_bind_address(self, addr):
        return "127.0.0.1"


class TestTrustGatedWatcher(unittest.TestCase):
    def make_server(self, detect, *, trusted=None):
        server = _LoopbackBindTrustedServer(
            host="127.0.0.1",
            port=0,
            bearer_token=TOKEN,
            storage=QuotaStorage(db_path=":memory:"),
            config={"activeHoursStart": "00:00", "activeHoursEnd": "23:59"},
            lan_host_spec="auto",
            lan_trusted_networks=[HOME] if trusted is None else trusted,
            lan_detect=detect,
        )
        self.addCleanup(server.shutdown)
        # Serve the primary listener so shutdown() has a loop to stop; trust
        # transitions are driven by direct _lan_tick() calls below.
        threading.Thread(target=server.server.serve_forever, daemon=True).start()
        return server

    def test_losing_trust_closes_the_listener_and_returning_reopens_it(self):
        state = {"fp": fingerprint()}
        server = self.make_server(lambda: state["fp"])

        server._lan_tick()
        self.assertEqual(server.lan_address, "192.168.1.20")
        with server._lan_lock:
            first = server._lan_server
        self.assertIsNotNone(first)

        # Same subnet, different router: only the gateway MAC can tell them apart.
        state["fp"] = fingerprint(gateway_mac="02:00:00:00:00:02")
        server._lan_tick()
        self.assertIsNone(server.lan_address)
        with server._lan_lock:
            self.assertIsNone(server._lan_server)

        state["fp"] = fingerprint()
        server._lan_tick()
        self.assertEqual(server.lan_address, "192.168.1.20")
        with server._lan_lock:
            self.assertIsNotNone(server._lan_server)
            self.assertIsNot(server._lan_server, first)

    def test_leaving_the_network_closes_the_listener(self):
        state = {"fp": fingerprint()}
        server = self.make_server(lambda: state["fp"])

        server._lan_tick()
        self.assertEqual(server.lan_address, "192.168.1.20")

        state["fp"] = fingerprint(ipv4="192.168.2.20")  # different Wi-Fi subnet
        server._lan_tick()
        self.assertIsNone(server.lan_address)

        state["fp"] = None  # radio asleep / no default route
        server._lan_tick()
        self.assertIsNone(server.lan_address)

    def test_empty_trust_list_never_binds_and_warns_once(self):
        server = self.make_server(lambda: fingerprint(), trusted=[])
        with self.assertLogs("ai_quota_monitor.server", level="WARNING") as captured:
            server._lan_tick()
            server._lan_tick()
        self.assertIsNone(server.lan_address)
        self.assertEqual(len(captured.records), 1)
        self.assertIn("lan-trust --write", captured.records[0].getMessage())

    def test_trusted_network_config_is_read_from_the_config_dict(self):
        server = QuotaHTTPServer(
            host="127.0.0.1",
            port=0,
            bearer_token=TOKEN,
            storage=QuotaStorage(db_path=":memory:"),
            config={"lanTrustedNetworks": [HOME]},
            lan_host_spec="auto",
        )
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.server.serve_forever, daemon=True).start()
        self.assertEqual(server._lan_trusted_networks, [HOME])


class TestCliLanTrust(unittest.TestCase):
    def run_cli(self, argv, detected):
        from collector import cli

        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch("collector.cli.detect_network", return_value=detected), patch(
            "sys.argv", ["ai-quota-collector", "lan-trust"] + argv
        ), redirect_stdout(stdout), redirect_stderr(stderr):
            cli.main()
        return stdout.getvalue(), stderr.getvalue()

    def write_config(self, path):
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "bearerToken": "synthetic-test-token",
                    "relayKeyHex": "00" * 32,
                    "lanHost": "auto",
                },
                handle,
            )

    def test_prints_the_detected_entry_without_writing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            self.write_config(cfg_path)
            before = _read_text(cfg_path)

            stdout, _ = self.run_cli(["--name", "home", "--config", cfg_path], fingerprint())

            self.assertEqual(
                json.loads(stdout),
                {"name": "home", "subnet": "192.168.1.0/24", "gatewayMac": GATEWAY_MAC},
            )
            self.assertEqual(_read_text(cfg_path), before)

    def test_no_gateway_mac_omits_the_mac(self):
        stdout, _ = self.run_cli(["--name", "home", "--no-gateway-mac"], fingerprint())
        self.assertNotIn("gatewayMac", json.loads(stdout))

    def test_refuses_a_public_network(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            self.write_config(cfg_path)
            before = _read_text(cfg_path)
            from collector import cli

            with patch(
                "collector.cli.detect_network", return_value=fingerprint(ipv4="8.8.8.8", prefix=32)
            ), patch("sys.argv", ["ai-quota-collector", "lan-trust", "--write", "--config", cfg_path]), redirect_stderr(
                io.StringIO()
            ), redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    cli.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(_read_text(cfg_path), before)

    def test_write_appends_dedupes_and_preserves_secrets(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            self.write_config(cfg_path)

            _, _ = self.run_cli(["--name", "home", "--write", "--config", cfg_path], fingerprint())
            stdout, _ = self.run_cli(
                ["--name", "home", "--write", "--config", cfg_path], fingerprint()
            )
            self.assertIn("already configured", stdout)

            with open(cfg_path, "r", encoding="utf-8") as handle:
                saved = json.load(handle)
            self.assertEqual(saved["bearerToken"], "synthetic-test-token")
            self.assertEqual(saved["relayKeyHex"], "00" * 32)
            self.assertEqual(saved["lanHost"], "auto")
            self.assertEqual(
                saved["lanTrustedNetworks"],
                [{"name": "home", "subnet": "192.168.1.0/24", "gatewayMac": GATEWAY_MAC}],
            )

    def test_write_adds_a_second_network(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            self.write_config(cfg_path)

            self.run_cli(["--name", "home", "--write", "--config", cfg_path], fingerprint())
            self.run_cli(
                ["--name", "office", "--write", "--config", cfg_path],
                fingerprint(ipv4="10.0.0.9", prefix=24, gateway_ip="10.0.0.1", gateway_mac="02:00:00:00:00:02"),
            )

            with open(cfg_path, "r", encoding="utf-8") as handle:
                saved = json.load(handle)
            self.assertEqual([entry["name"] for entry in saved["lanTrustedNetworks"]], ["home", "office"])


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
