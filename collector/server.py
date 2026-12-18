"""Tailscale HTTP daemon and quota service with scrubbed error logging."""
import datetime
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional, Tuple

from collector.config import (
    NetworkFingerprint,
    detect_network,
    resolve_trusted_lan_host,
    save_config,
    trusted_network_entries,
)
from collector.crypto_relay import encrypt_snapshot, publish_to_gist
from collector.healthchecks import ping_healthchecks, prepare_healthchecks_url
from collector.providers import collect_all_quotas
from collector.smart_prime import evaluate_smart_prime
from collector.storage import QuotaStorage

# Configure logger with scrubber filter
logger = logging.getLogger("ai_quota_monitor.server")

SIGNATURE_HEADER = "X-AQM-Signature"
RESPONSE_SIGNATURE_HEADER = "X-AQM-Response-Signature"
SIGNATURE_WINDOW_SECONDS = 120
_NONCE_RE = re.compile(r"^[0-9a-f]{16,64}$")
_SIGNATURE_RE = re.compile(r"^[0-9a-f]{64}$")


def compute_request_signature(token: str, method: str, path: str, t: int, nonce: str) -> str:
    """HMAC-SHA256 hex over f"{METHOD}\\n{path}\\n{t}\\n{nonce}" keyed by the bearer token.

    The bearer token never travels on the LAN: the app signs each request with it
    instead. Method is upper-case and path excludes the query string.
    """
    key = (token or "").strip().encode("utf-8")
    message = f"{str(method).upper()}\n{path}\n{int(t)}\n{nonce}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def compute_response_signature(token: str, nonce: str, status_code: int, body_bytes: bytes) -> str:
    """HMAC-SHA256 hex authenticating a collector response on the LAN path.

    Message: f"{nonce}\\n{status_code}\\n{sha256_hex(body_bytes)}" keyed by the
    trimmed bearer token. Binds the response body and status to the nonce the
    client sent, so a hostile Wi-Fi cannot forge a snapshot or replay another.
    """
    key = (token or "").strip().encode("utf-8")
    body_digest = hashlib.sha256(body_bytes or b"").hexdigest()
    message = f"{nonce or ''}\n{int(status_code)}\n{body_digest}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _extract_request_nonce(header_value: Optional[str]) -> str:
    """Best-effort `n=<nonce>` extraction from `X-AQM-Signature`, never raises.

    Returns the nonce only when it matches the expected lowercase hex shape,
    even if `t`/`s` are missing, malformed, expired, or replayed, so every error
    response on the LAN path can still be bound to the request's nonce.
    """
    if not header_value or not isinstance(header_value, str):
        return ""
    try:
        for chunk in header_value.split(","):
            key, sep, raw = chunk.partition("=")
            if not sep or key.strip() != "n":
                continue
            candidate = raw.strip()
            if _NONCE_RE.match(candidate):
                return candidate
    except Exception:
        return ""
    return ""


def _parse_signature_header(value: Optional[str]):
    """Parse ``t=<int>,n=<nonce>,s=<hex>`` or return None when malformed."""
    if not value:
        return None
    fields: Dict[str, str] = {}
    for chunk in value.split(","):
        key, sep, raw = chunk.partition("=")
        if not sep:
            return None
        key = key.strip()
        if key in fields:
            return None
        fields[key] = raw.strip()
    raw_t = fields.get("t")
    nonce = fields.get("n")
    signature = fields.get("s")
    if set(fields) != {"t", "n", "s"}:
        return None
    try:
        t = int(raw_t)
    except (TypeError, ValueError):
        return None
    if not _NONCE_RE.match(nonce):
        return None
    if not _SIGNATURE_RE.match(signature):
        return None
    return t, nonce, signature


class RequestSignatureVerifier:
    """Verify HMAC-signed requests and reject replayed nonces.

    One instance is shared by every listener of a server so a signature accepted
    on the LAN cannot be replayed against the primary listener. An empty token
    fails closed, exactly like bearer authentication.
    """

    def __init__(
        self,
        token: str,
        *,
        window_seconds: int = SIGNATURE_WINDOW_SECONDS,
        clock: Callable[[], float] = time.time,
    ):
        self._token = (token or "").strip()
        self._window = max(1, int(window_seconds))
        self._clock = clock
        self._seen: Dict[str, int] = {}
        self._lock = threading.Lock()

    def verify(self, header_value: Optional[str], method: str, path: str) -> bool:
        if not self._token:
            return False
        parsed = _parse_signature_header(header_value)
        if parsed is None:
            return False
        t, nonce, signature = parsed
        now = int(self._clock())
        if abs(now - t) > self._window:
            return False
        expected = compute_request_signature(self._token, method, path, t, nonce)
        if not hmac.compare_digest(expected, signature):
            return False
        with self._lock:
            # Remember each nonce until its timestamp can no longer pass the window
            # check (t + window), not for a window after it was first seen: a
            # future-skewed t stays valid longer than `now + window`.
            self._seen = {seen: expiry for seen, expiry in self._seen.items() if expiry >= now}
            if nonce in self._seen:
                return False
            self._seen[nonce] = t + self._window
        return True


def _sanitize_log_text(text: str) -> str:
    """Scrub potential tokens and sensitive values from log output."""
    if not text:
        return text
    # Mask common token patterns
    import re
    scrubbed = re.sub(r"Bearer\s+[A-Za-z0-9_\-\.]+", "Bearer [REDACTED]", text, flags=re.IGNORECASE)
    scrubbed = re.sub(r"xai-[A-Za-z0-9_\-]+", "xai-[REDACTED]", scrubbed)
    scrubbed = re.sub(r"eyJ[A-Za-z0-9_\-\.]+", "eyJ[REDACTED]", scrubbed)
    return scrubbed


def _validate_hh_mm(val: Any) -> bool:
    """Validate that val is a string in HH:MM 24-hour format."""
    if not isinstance(val, str):
        return False
    parts = val.strip().split(":")
    if len(parts) != 2:
        return False
    try:
        h, m = int(parts[0]), int(parts[1])
        return 0 <= h <= 23 and 0 <= m <= 59
    except (ValueError, TypeError):
        return False


class _SharedHandlerState:
    """State every listener of one server sees, including the snapshot cache."""

    def __init__(
        self,
        bearer_token: str,
        storage: Optional[QuotaStorage],
        config: Dict[str, Any],
        config_path: Optional[str],
        lock: threading.Lock,
        signature_verifier: RequestSignatureVerifier,
    ):
        self.bearer_token = bearer_token
        self.storage = storage
        self.config = config
        self.config_path = config_path
        self.lock = lock
        self.signature_verifier = signature_verifier
        self.server_start_time = time.time()
        self.cached_snapshot: Optional[Dict[str, Any]] = None
        self.refresh_sequence = 0
        self.applied_sequence = 0
        self._relay_cond = threading.Condition()
        self._relay_pending: Optional[Tuple[int, Dict[str, Any], str, str]] = None
        self._relay_enqueued_seq = 0
        self._relay_stopped = False
        self._relay_thread: Optional[threading.Thread] = None

    def schedule_relay_publish(
        self,
        snapshot: Dict[str, Any],
        sequence: Optional[int] = None,
    ) -> None:
        """Queue a snapshot for monotonic, coalescing background Gist publishing.

        Uses a single daemon worker so rapid refreshes coalesce to the newest
        snapshot (no thread pile-up) and an older snapshot can never overwrite a
        newer Gist, while never blocking HTTP or background poll callers.
        """
        with self.lock:
            relay_key_hex = self.config.get("relayKeyHex")
            gist_id = self.config.get("gistId")
        if not relay_key_hex or not gist_id:
            return

        with self._relay_cond:
            if self._relay_stopped:
                return
            if sequence is None:
                seq = self._relay_enqueued_seq + 1
            else:
                if sequence <= self._relay_enqueued_seq:
                    return
                seq = sequence
            self._relay_enqueued_seq = seq
            self._relay_pending = (seq, snapshot, relay_key_hex, gist_id)
            if self._relay_thread is None or not self._relay_thread.is_alive():
                self._relay_thread = threading.Thread(
                    target=self._relay_worker,
                    daemon=True,
                    name="relay-publish",
                )
                self._relay_thread.start()
            self._relay_cond.notify()

    def _relay_worker(self) -> None:
        while True:
            with self._relay_cond:
                while self._relay_pending is None and not self._relay_stopped:
                    self._relay_cond.wait()
                if self._relay_stopped:
                    return
                item = self._relay_pending
                self._relay_pending = None
            if item is None:
                continue
            _, snapshot, relay_key_hex, gist_id = item
            try:
                plaintext = json.dumps(snapshot).encode("utf-8")
                envelope = encrypt_snapshot(plaintext, relay_key_hex, snapshot.get("capturedAt"))
                publish_to_gist(envelope, gist_id=gist_id)
            except Exception as e:
                logger.warning("Failed to publish relay snapshot: %s", type(e).__name__)

    def stop_relay_worker(self) -> None:
        with self._relay_cond:
            self._relay_stopped = True
            self._relay_pending = None
            self._relay_cond.notify_all()
            thread = self._relay_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=0.5)


class ScrubbedHTTPHandler(BaseHTTPRequestHandler):
    """HTTP request handler with auth enforcement and scrubbed logging."""

    server_start_time: float = time.time()
    bearer_token: str = ""
    storage: Optional[QuotaStorage] = None
    config: Dict[str, Any] = {}
    config_path: Optional[str] = None
    lock: Optional[threading.Lock] = None
    shared_state: Optional[_SharedHandlerState] = None
    # The primary (Tailscale) listener accepts bearer or signature; the LAN
    # listener sets this False so it can only ever see a signed request.
    allow_bearer: bool = True

    def log_message(self, format: str, *args: Any) -> None:
        """Override standard log_message to enforce scrubbed output."""
        message = format % args
        sys.stderr.write(f"[{self.log_date_time_string()}] {_sanitize_log_text(message)}\n")

    def _request_nonce(self) -> str:
        """Safely read the request nonce so LAN error responses can be bound to it."""
        headers = getattr(self, "headers", None)
        if headers is None:
            return ""
        try:
            header_value = headers.get(SIGNATURE_HEADER)
        except Exception:
            return ""
        return _extract_request_nonce(header_value)

    def _send_json_response(self, status_code: int, data: Dict[str, Any]) -> None:
        body = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        if not self.allow_bearer and (self.bearer_token or "").strip():
            signature = compute_response_signature(
                self.bearer_token,
                self._request_nonce(),
                status_code,
                body,
            )
            self.send_header(RESPONSE_SIGNATURE_HEADER, signature)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def send_error(
        self,
        code: int,
        message: Optional[str] = None,
        explain: Optional[str] = None,
    ) -> None:
        """Sign JSON errors on the LAN listener; keep Tailscale's default untouched."""
        if self.allow_bearer:
            super().send_error(code, message, explain)
            return
        self._send_json_response(code, {"error": message or "Error"})

    def _is_bearer_authenticated(self) -> bool:
        """Verify Authorization: Bearer <token> against configured bearer_token.

        Fails closed (returns False) if bearer_token is empty or whitespace.
        """
        if not self.bearer_token or not self.bearer_token.strip():
            return False

        auth_header = self.headers.get("Authorization", "")
        parts = auth_header.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return hmac.compare_digest(parts[1].strip(), self.bearer_token.strip())
        return False

    def _is_signature_authenticated(self) -> bool:
        """Verify the HMAC signing header. Never logs the header or token."""
        state = self.shared_state
        if state is None or state.signature_verifier is None:
            return False
        header_value = self.headers.get(SIGNATURE_HEADER)
        if not header_value:
            return False
        path = self.path.split("?", 1)[0]
        return state.signature_verifier.verify(header_value, self.command, path)

    def _is_authenticated(self) -> bool:
        if self._is_signature_authenticated():
            return True
        if not self.allow_bearer:
            return False
        return self._is_bearer_authenticated()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]

        if path == "/v1/health":
            uptime = int(time.time() - self.server_start_time)
            self._send_json_response(200, {"status": "ok", "uptimeSeconds": uptime})
            return

        if not self._is_authenticated():
            self._send_json_response(401, {"error": "Unauthorized"})
            return

        if path == "/v1/quota":
            state = self.shared_state
            snapshot = None
            if state is not None:
                with state.lock:
                    snapshot = state.cached_snapshot
            if snapshot is None:
                snapshot = self._refresh_quota(publish_relay=False, manual_refresh=False, force_prime=False)
            self._send_json_response(200, snapshot)
            return

        if path == "/v1/history":
            limit = 50
            if "?" in self.path:
                try:
                    import urllib.parse
                    qs = urllib.parse.parse_qs(self.path.split("?", 1)[1])
                    if "limit" in qs and qs["limit"]:
                        limit = int(qs["limit"][0])
                except Exception:
                    limit = 50
            history_data = self.storage.get_history(limit=limit) if self.storage else []
            self._send_json_response(200, {"history": history_data})
            return

        self._send_json_response(404, {"error": "Not Found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]

        if not self._is_authenticated():
            self._send_json_response(401, {"error": "Unauthorized"})
            return

        if path == "/v1/quota/refresh":
            snapshot = self._refresh_quota(publish_relay=True, manual_refresh=True, force_prime=False)
            self._send_json_response(200, snapshot)
            return

        if path == "/v1/grok/prime":
            # Explicit POST /v1/grok/prime triggers prime and re-collects/returns FULL canonical v1 snapshot
            snapshot = self._refresh_quota(publish_relay=True, manual_refresh=False, force_prime=True)
            self._send_json_response(200, snapshot)
            return

        if path == "/v1/config/active-hours":
            content_length = int(self.headers.get("Content-Length", 0))
            if content_length <= 0:
                self._send_json_response(400, {"error": "Missing JSON request body"})
                return
            body_bytes = self.rfile.read(content_length)
            try:
                payload = json.loads(body_bytes.decode("utf-8"))
            except Exception:
                self._send_json_response(400, {"error": "Malformed JSON"})
                return

            if not isinstance(payload, dict):
                self._send_json_response(400, {"error": "JSON body must be an object"})
                return

            start_hhmm = payload.get("activeHoursStart")
            end_hhmm = payload.get("activeHoursEnd")
            if not _validate_hh_mm(start_hhmm) or not _validate_hh_mm(end_hhmm):
                self._send_json_response(400, {"error": "Invalid active hours format; expected HH:MM (00:00 to 23:59)"})
                return

            lock = getattr(self, "lock", None)
            if lock is not None:
                with lock:
                    self.config["activeHoursStart"] = start_hhmm
                    self.config["activeHoursEnd"] = end_hhmm
                    self._persist_active_hours()
            else:
                self.config["activeHoursStart"] = start_hhmm
                self.config["activeHoursEnd"] = end_hhmm
                self._persist_active_hours()

            snapshot = self._refresh_quota(publish_relay=True, manual_refresh=False, force_prime=False)
            self._send_json_response(200, snapshot)
            return

        self._send_json_response(404, {"error": "Not Found"})

    def _persist_active_hours(self) -> None:
        """Write active hours only when this server was given an explicit config file.

        A missing path used to fall through to the login user's config and replace it
        with the in-memory dict, which dropped the bearer token and Healthchecks URL.
        """
        if not self.config_path:
            return
        try:
            save_config(self.config, self.config_path)
        except Exception as e:
            logger.warning("Failed to persist updated active hours to config: %s", type(e).__name__)

    def _schedule_relay_publish(self, snapshot: Dict[str, Any], sequence: Optional[int] = None) -> None:
        state = self.shared_state
        if state is not None:
            state.schedule_relay_publish(snapshot, sequence=sequence)

    def _refresh_quota(
        self,
        publish_relay: bool = True,
        manual_refresh: bool = False,
        force_prime: bool = False,
    ) -> Dict[str, Any]:
        """Collect fresh quota without holding state locks, then publish asynchronously."""
        state = self.shared_state
        lock = state.lock if state is not None else getattr(self, "lock", None)
        if lock is not None:
            with lock:
                active_hours_start = self.config.get("activeHoursStart", "08:00")
                active_hours_end = self.config.get("activeHoursEnd", "22:00")
                prior_snapshot = state.cached_snapshot if state is not None else None
                if state is not None:
                    state.refresh_sequence += 1
                    sequence = state.refresh_sequence
                else:
                    sequence = 0
        else:
            active_hours_start = self.config.get("activeHoursStart", "08:00")
            active_hours_end = self.config.get("activeHoursEnd", "22:00")
            prior_snapshot = state.cached_snapshot if state is not None else None
            if state is not None:
                state.refresh_sequence += 1
                sequence = state.refresh_sequence
            else:
                sequence = 0

        collect_kwargs: Dict[str, Any] = {
            "storage": self.storage,
            "force_prime": force_prime,
            "manual_refresh": manual_refresh,
            "active_hours_start": active_hours_start,
            "active_hours_end": active_hours_end,
        }
        if manual_refresh:
            collect_kwargs["cached_snapshot"] = prior_snapshot
        snapshot = collect_all_quotas(**collect_kwargs)

        applied = True
        if state is not None:
            with state.lock:
                if sequence > state.applied_sequence:
                    state.cached_snapshot = snapshot
                    state.applied_sequence = sequence
                else:
                    applied = False
        if publish_relay and applied:
            self._schedule_relay_publish(snapshot, sequence=sequence if state is not None else None)
        return snapshot


class QuotaHTTPServer:
    """Threaded HTTP daemon: a primary Tailscale listener plus an optional LAN listener."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8741,
        bearer_token: str = "",
        storage: Optional[QuotaStorage] = None,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[str] = None,
        lan_host_spec: str = "",
        lan_lookup: Optional[Callable[[], Optional[str]]] = None,
        lan_poll_seconds: float = 30.0,
        lan_trusted_networks: Any = None,
        lan_detect: Optional[Callable[[], Optional[NetworkFingerprint]]] = None,
    ):
        self.host = host
        self.port = port
        self.bearer_token = bearer_token
        self.storage = storage or QuotaStorage()
        self.config = config or {}
        self.config_path = config_path
        self.lock = threading.Lock()
        self._stop_event = threading.Event()
        self._bg_thread: Optional[threading.Thread] = None
        self._health_thread: Optional[threading.Thread] = None

        self._lan_host_spec = str(lan_host_spec or "").strip()
        # `lan_lookup` is a hermetic test seam that returns an address directly and
        # bypasses trust. Production always goes through `lanTrustedNetworks`.
        self._lan_lookup = lan_lookup
        if lan_trusted_networks is None:
            self._lan_trusted_networks = trusted_network_entries(self.config)
        else:
            self._lan_trusted_networks = trusted_network_entries(
                {"lanTrustedNetworks": lan_trusted_networks}
            )
        self._lan_detect = lan_detect or detect_network
        self._lan_trust_warned = False
        try:
            self._lan_poll_seconds = max(0.05, float(lan_poll_seconds))
        except (TypeError, ValueError):
            self._lan_poll_seconds = 30.0
        self._lan_lock = threading.Lock()
        self._lan_server: Optional[ThreadingHTTPServer] = None
        self._lan_listener_thread: Optional[threading.Thread] = None
        self._lan_address: Optional[str] = None
        self._lan_thread: Optional[threading.Thread] = None

        verifier = RequestSignatureVerifier(self.bearer_token)
        state = _SharedHandlerState(
            bearer_token=self.bearer_token,
            storage=self.storage,
            config=self.config,
            config_path=self.config_path,
            lock=self.lock,
            signature_verifier=verifier,
        )

        # Isolate handler class attributes per server instance, but keep one
        # shared state object so both listeners see the same snapshot cache.
        class InstanceHTTPHandler(ScrubbedHTTPHandler):
            allow_bearer = True

        class LanHTTPHandler(ScrubbedHTTPHandler):
            allow_bearer = False

        for handler_cls in (InstanceHTTPHandler, LanHTTPHandler):
            handler_cls.bearer_token = self.bearer_token
            handler_cls.storage = self.storage
            handler_cls.config = self.config
            handler_cls.config_path = self.config_path
            handler_cls.lock = self.lock
            handler_cls.shared_state = state
            handler_cls.server_start_time = state.server_start_time

        self._state = state
        self._signature_verifier = verifier
        self.handler_cls = InstanceHTTPHandler
        self.lan_handler_cls = LanHTTPHandler
        self.server = ThreadingHTTPServer((self.host, self.port), InstanceHTTPHandler)
        self.port = int(self.server.server_address[1])

    @property
    def lan_address(self) -> Optional[str]:
        """The address the LAN listener is currently bound to, or None."""
        with self._lan_lock:
            return self._lan_address

    def _lan_should_skip(self, addr: str) -> bool:
        """A LAN address equal to the primary bind host would just duplicate it."""
        return addr == self.host

    def _lan_bind_port(self) -> int:
        return self.port

    def _lan_bind_address(self, addr: str) -> str:
        """Address to actually bind for a trusted LAN address.

        Separate from the resolved address so tests can exercise trust gating
        hermetically on loopback without weakening the RFC1918 filter.
        """
        return addr

    def _lan_resolve(self) -> Optional[str]:
        if self._lan_lookup is not None:
            return self._lan_lookup()
        return resolve_trusted_lan_host(
            self._lan_host_spec,
            self._lan_trusted_networks,
            detect=self._lan_detect,
        )

    def _warn_untrusted_once(self) -> None:
        if self._lan_trust_warned:
            return
        self._lan_trust_warned = True
        logger.warning(
            "LAN listener disabled: lanHost is set but lanTrustedNetworks is empty. "
            "Add this network with: python3 -m collector lan-trust --write"
        )

    def _lan_tick(self) -> None:
        """Resolve, then bind/rebind/close the LAN listener. Never raises."""
        if not self._lan_host_spec:
            return
        if self._lan_lookup is None and not self._lan_trusted_networks:
            # Fail closed: an unconfigured trust list must never expose the LAN.
            self._warn_untrusted_once()
            resolved = None
        else:
            try:
                resolved = self._lan_resolve()
            except Exception as exc:  # noqa: BLE001 - a lookup must not kill the watcher
                logger.warning("LAN address lookup failed: %s", type(exc).__name__)
                resolved = None
        addr = str(resolved).strip() if resolved else None
        with self._lan_lock:
            current = self._lan_address
        if addr == current:
            return

        self._close_lan_listener()
        if not addr:
            return
        if self._lan_should_skip(addr):
            logger.warning("LAN listener skipped: address matches the primary bind host")
            return
        bind_addr = self._lan_bind_address(addr)
        try:
            lan_server = ThreadingHTTPServer((bind_addr, self._lan_bind_port()), self.lan_handler_cls)
        except OSError as exc:
            logger.warning("LAN listener bind failed: %s", type(exc).__name__)
            return
        with self._lan_lock:
            if self._stop_event.is_set():
                lan_server.server_close()
                return
            listener = threading.Thread(
                target=lan_server.serve_forever,
                daemon=True,
                name="lan-listener",
            )
            listener.start()
            self._lan_server = lan_server
            self._lan_listener_thread = listener
            self._lan_address = addr
        logger.info("LAN listener bound to %s:%s", addr, lan_server.server_address[1])

    def _close_lan_listener(self) -> None:
        with self._lan_lock:
            lan_server = self._lan_server
            listener = self._lan_listener_thread
            self._lan_server = None
            self._lan_listener_thread = None
            self._lan_address = None
        if lan_server is not None:
            try:
                lan_server.shutdown()
            except Exception as exc:  # noqa: BLE001 - closing must never raise
                logger.warning("LAN listener shutdown failed: %s", type(exc).__name__)
            try:
                lan_server.server_close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("LAN listener close failed: %s", type(exc).__name__)
        if listener is not None and listener is not threading.current_thread() and listener.is_alive():
            listener.join(timeout=1.0)

    def _lan_watcher_worker(self) -> None:
        """Re-resolve the LAN address on a timer so DHCP changes never stop the daemon."""
        self._lan_tick()
        while not self._stop_event.wait(self._lan_poll_seconds):
            self._lan_tick()

    def _start_lan_watcher(self) -> None:
        if not self._lan_host_spec or self._lan_thread is not None:
            return
        self._lan_thread = threading.Thread(
            target=self._lan_watcher_worker,
            daemon=True,
            name="lan-watcher",
        )
        self._lan_thread.start()

    def _background_poll_worker(self) -> None:
        """Periodic background poll that refreshes quotas and publishes to Gist."""
        poll_interval = self.config.get("pollIntervalSeconds", 300)
        while not self._stop_event.is_set():
            if self._stop_event.wait(timeout=poll_interval):
                break
            try:
                with self.lock:
                    active_hours_start = self.config.get("activeHoursStart", "08:00")
                    active_hours_end = self.config.get("activeHoursEnd", "22:00")
                    self._state.refresh_sequence += 1
                    sequence = self._state.refresh_sequence
                snapshot = collect_all_quotas(
                    storage=self.storage,
                    force_prime=False,
                    manual_refresh=False,
                    active_hours_start=active_hours_start,
                    active_hours_end=active_hours_end,
                )
                with self.lock:
                    if sequence > self._state.applied_sequence:
                        self._state.cached_snapshot = snapshot
                        self._state.applied_sequence = sequence
                        applied = True
                    else:
                        applied = False
                if applied:
                    self._state.schedule_relay_publish(snapshot, sequence=sequence)
            except Exception as e:
                logger.warning("Background poll error: %s", type(e).__name__)

    def _health_ping_worker(self) -> None:
        """Ping Healthchecks.io while this process is alive. A missing ping is the failure signal."""
        raw = str(self.config.get("healthchecksPingUrl") or "").strip()
        if not raw:
            return
        if prepare_healthchecks_url(raw) is None:
            logger.warning("healthchecks ping disabled: expected an https://hc-ping.com/<uuid> URL")
            return
        interval = _health_interval_seconds(self.config)
        ping_healthchecks(raw, signal="start")
        ping_healthchecks(raw, signal="success")
        while not self._stop_event.wait(timeout=interval):
            ping_healthchecks(raw, signal="success")

    def serve_forever(self) -> None:
        """Start listening for incoming requests and run background polling daemon."""
        self._start_lan_watcher()
        if self._bg_thread is None:
            self._bg_thread = threading.Thread(
                target=self._background_poll_worker,
                daemon=True,
                name="quota-poll",
            )
            self._bg_thread.start()
        if self._health_thread is None and str(self.config.get("healthchecksPingUrl") or "").strip():
            self._health_thread = threading.Thread(
                target=self._health_ping_worker,
                daemon=True,
                name="healthchecks-ping",
            )
            self._health_thread.start()
        self.server.serve_forever()

    def shutdown(self) -> None:
        """Stop server, close the LAN listener, signal threads, and release ports."""
        self._stop_event.set()
        self._state.stop_relay_worker()
        self._close_lan_listener()
        self.server.shutdown()
        self.server.server_close()
        if self._lan_thread and self._lan_thread.is_alive():
            self._lan_thread.join(timeout=1.0)
        if self._bg_thread and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=1.0)
        if self._health_thread and self._health_thread.is_alive():
            self._health_thread.join(timeout=1.0)


def _health_interval_seconds(config: Dict[str, Any]) -> int:
    raw = config.get("healthchecksIntervalSeconds", 60)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 60
    if value < 30:
        return 30
    if value > 3600:
        return 3600
    return value
