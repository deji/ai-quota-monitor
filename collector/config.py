"""Configuration loader and initializer for AI Quota Monitor."""
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

DEFAULT_CONFIG_DIR = os.path.expanduser("~/.config/ai-quota-monitor")
DEFAULT_CONFIG_FILE = os.path.join(DEFAULT_CONFIG_DIR, "config.json")
DEFAULT_DB_PATH = os.path.expanduser("~/.local/share/ai-quota-monitor/history.db")
# Partial writes must not blank these. Empty-to-empty is fine; non-empty to empty is not.
_PRESERVED_SECRET_KEYS = ("bearerToken", "relayKeyHex", "gistId", "healthchecksPingUrl")
TAILSCALE_WAIT_SECONDS = 120
TAILSCALE_POLL_SECONDS = 2.0

_IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
_RFC1918_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_ROUTE_BINARY = "/sbin/route"
_IPCONFIG_BINARY = "/usr/sbin/ipconfig"
_ARP_BINARY = "/usr/sbin/arp"
_DEFAULT_PREFIX = 24
_MAC_RE = re.compile(r"^(?:[0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2}$")
_TAILSCALE_BINARIES = (
    "/opt/homebrew/bin/tailscale",
    "/usr/local/bin/tailscale",
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
)


def _parse_ipv4(text: str) -> Optional[str]:
    for line in (text or "").splitlines():
        candidate = line.strip()
        if not _IPV4_RE.match(candidate):
            continue
        try:
            octets = [int(part) for part in candidate.split(".")]
        except ValueError:
            continue
        if all(0 <= octet <= 255 for octet in octets):
            return candidate
    return None


def _tailscale_binaries() -> list:
    """Absolute Tailscale CLIs first. launchd's default PATH does not include Homebrew."""
    found = []
    for candidate in _TAILSCALE_BINARIES:
        if os.path.exists(candidate):
            found.append(candidate)
    env_path = os.pathsep.join([
        "/opt/homebrew/bin",
        "/usr/local/bin",
        os.environ.get("PATH", ""),
    ])
    which = shutil.which("tailscale", path=env_path)
    if which and which not in found:
        found.append(which)
    return found


def get_tailscale_ip() -> Optional[str]:
    """Return the Tailscale IPv4 address, or None when the CLI is missing or not up."""
    for binary in _tailscale_binaries():
        try:
            proc = subprocess.run(
                [binary, "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode != 0:
            continue
        ip = _parse_ipv4(proc.stdout)
        if ip:
            return ip
    return None


def resolve_listen_host(
    host: str,
    *,
    wait_seconds: float = 0,
    interval_seconds: float = TAILSCALE_POLL_SECONDS,
    sleeper: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    lookup: Optional[Callable[[], Optional[str]]] = None,
    on_wait: Optional[Callable[[], None]] = None,
) -> Optional[str]:
    """Resolve a bind address.

    The sentinel ``tailscale`` waits until an IPv4 appears or the deadline passes.
    It never falls back to loopback: a missed lookup must exit so launchd can retry
    after Tailscale has come up at login.
    """
    if host != "tailscale":
        return host
    lookup_fn = lookup or get_tailscale_ip
    deadline = clock() + max(0.0, float(wait_seconds))
    while True:
        ip = lookup_fn()
        if ip:
            return ip
        remaining = deadline - clock()
        if remaining <= 0:
            return None
        if on_wait is not None:
            on_wait()
        sleeper(min(float(interval_seconds), remaining))


def _run_quietly(command: list) -> Optional[str]:
    """Run a small system command, returning stdout or None. Never raises."""
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _default_route_interface(runner: Optional[Callable[[list], Optional[str]]] = None) -> Optional[str]:
    """Return the interface name holding the default route, or None."""
    run = runner or _run_quietly
    output = run([_ROUTE_BINARY, "-n", "get", "default"])
    if not output:
        return None
    for line in output.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "interface":
            candidate = value.strip()
            if candidate and all(ch.isalnum() or ch in "._-" for ch in candidate):
                return candidate
    return None


def _default_gateway_ip(runner: Optional[Callable[[list], Optional[str]]] = None) -> Optional[str]:
    """Return the default gateway IPv4, or None."""
    run = runner or _run_quietly
    output = run([_ROUTE_BINARY, "-n", "get", "default"])
    if not output:
        return None
    for line in output.splitlines():
        key, _, value = line.partition(":")
        if key.strip() != "gateway":
            continue
        candidate = value.strip()
        if _IPV4_RE.match(candidate):
            try:
                octets = [int(part) for part in candidate.split(".")]
            except ValueError:
                continue
            if all(0 <= octet <= 255 for octet in octets):
                return candidate
    return None


def normalise_mac(value: Any) -> Optional[str]:
    """Normalise ``a:b:c:d:e:f`` to lower-case, zero-padded ``aa:bb:cc:dd:ee:ff``.

    macOS prints ARP entries without zero padding, so a raw comparison would make
    every entry look unique. Anything that is not six hex octets returns None.
    """
    candidate = str(value or "").strip()
    if not _MAC_RE.match(candidate):
        return None
    return ":".join(f"{int(part, 16):02x}" for part in candidate.split(":"))


def _gateway_mac(
    gateway_ip: Optional[str],
    runner: Optional[Callable[[list], Optional[str]]] = None,
) -> Optional[str]:
    """Return the gateway's ARP MAC, or None when it is unknown or incomplete."""
    if not gateway_ip:
        return None
    run = runner or _run_quietly
    output = run([_ARP_BINARY, "-n", gateway_ip])
    if not output:
        return None
    for line in output.splitlines():
        if " at " not in line:
            continue
        token = line.split(" at ", 1)[1].split(" ", 1)[0]
        return normalise_mac(token)
    return None


def _subnet_prefix(
    interface: str,
    runner: Optional[Callable[[list], Optional[str]]] = None,
) -> int:
    """Return the interface prefix length from its subnet mask, defaulting to /24."""
    run = runner or _run_quietly
    output = run([_IPCONFIG_BINARY, "getoption", interface, "subnet_mask"])
    mask = _parse_ipv4(output or "")
    if not mask:
        return _DEFAULT_PREFIX
    try:
        return ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen
    except ValueError:
        return _DEFAULT_PREFIX


@dataclass(frozen=True)
class NetworkFingerprint:
    """The current network as far as trust is concerned: no SSID, no secrets.

    ``gateway_mac`` is optional because a sleeping router or an incomplete ARP
    entry must degrade to subnet-only matching rather than raise.
    """

    iface: str
    ipv4: str
    prefix: int
    gateway_ip: Optional[str] = None
    gateway_mac: Optional[str] = None

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.IPv4Network(f"{self.ipv4}/{self.prefix}", strict=False)


def detect_network(
    runner: Optional[Callable[[list], Optional[str]]] = None,
) -> Optional[NetworkFingerprint]:
    """Best-effort fingerprint of the default-route network. Never raises.

    Wi-Fi SSIDs are not readable from a launchd agent on current macOS
    (``ipconfig getsummary`` redacts them without Location Services), so trust is
    decided by interface address, prefix, gateway IP, and gateway MAC.
    """
    run = runner or _run_quietly
    try:
        interface = _default_route_interface(run)
        if not interface:
            return None
        ipv4 = _parse_ipv4(run([_IPCONFIG_BINARY, "getifaddr", interface]) or "")
        if not ipv4:
            return None
        gateway_ip = _default_gateway_ip(run)
        return NetworkFingerprint(
            iface=interface,
            ipv4=ipv4,
            prefix=_subnet_prefix(interface, run),
            gateway_ip=gateway_ip,
            gateway_mac=_gateway_mac(gateway_ip, run),
        )
    except Exception:  # noqa: BLE001 - detection must never kill the watcher
        return None


def _detect_lan_ipv4() -> Optional[str]:
    """Return the IPv4 bound to the default-route interface, or None.

    launchd's PATH has no Homebrew entries, so both helpers are absolute. This
    never raises: a missing route, a sleeping Wi-Fi radio, or a timeout all read
    as "no LAN address right now" and the watcher retries on its next tick.
    """
    interface = _default_route_interface()
    if not interface:
        return None
    output = _run_quietly([_IPCONFIG_BINARY, "getifaddr", interface])
    if not output:
        return None
    return _parse_ipv4(output)


def _is_rfc1918(ip: str) -> bool:
    """True only for 10/8, 172.16/12, and 192.168/16 IPv4 addresses."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if address.version != 4:
        return False
    return any(address in network for network in _RFC1918_NETWORKS)


def resolve_lan_host(
    value: str,
    *,
    lookup: Optional[Callable[[], Optional[str]]] = None,
) -> Optional[str]:
    """Resolve the optional home-LAN bind address.

    ``""`` disables the LAN listener, ``auto`` detects the default-route
    interface's IPv4, and anything else must be an explicit IPv4. Only RFC1918
    addresses are ever returned, so a public, loopback, or CGNAT result cannot
    be bound by accident.
    """
    spec = (value or "").strip()
    if not spec:
        return None
    if spec == "auto":
        candidate = (lookup or _detect_lan_ipv4)()
    else:
        candidate = spec
    if not candidate:
        return None
    candidate = str(candidate).strip()
    if not _is_rfc1918(candidate):
        return None
    return candidate


def _entry_network(entry: Any) -> Optional[ipaddress.IPv4Network]:
    """Parse one trusted-network entry's subnet, refusing anything but RFC1918.

    A typo such as ``0.0.0.0/0`` would otherwise trust every network, so the
    whole entry is unusable unless its network is inside RFC1918.
    """
    if not isinstance(entry, dict):
        return None
    raw = entry.get("subnet")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        network = ipaddress.ip_network(raw.strip(), strict=False)
    except ValueError:
        return None
    if network.version != 4:
        return None
    if not any(network.subnet_of(private) for private in _RFC1918_NETWORKS):
        return None
    return network


def _mac_matches(entry: Dict[str, Any], gateway_mac: Optional[str]) -> bool:
    """An entry without ``gatewayMac`` matches on subnet alone.

    A present-but-invalid MAC fails closed: a typo must not silently downgrade to
    subnet-only matching.
    """
    raw = entry.get("gatewayMac")
    if raw is None or not str(raw).strip():
        return True
    expected = normalise_mac(raw)
    if expected is None:
        return False
    return gateway_mac is not None and normalise_mac(gateway_mac) == expected


def _matched_entry(
    fingerprint: NetworkFingerprint,
    entries: Any,
):
    """Return ``(entry, network)`` for the first trust match, or None."""
    try:
        current = ipaddress.ip_address(fingerprint.ipv4)
    except (TypeError, ValueError):
        return None
    if getattr(current, "version", None) != 4:
        return None
    if not isinstance(entries, (list, tuple)):
        return None
    for entry in entries:
        network = _entry_network(entry)
        if network is None or current not in network:
            continue
        if not _mac_matches(entry, fingerprint.gateway_mac):
            continue
        return entry, network
    return None


def is_trusted(fingerprint: Optional[NetworkFingerprint], entries: Any) -> Optional[str]:
    """Name of the first trusted-network entry matching ``fingerprint``, or None.

    Fails closed: no fingerprint, an empty/missing list, a public subnet, or a
    gateway-MAC mismatch all mean "not trusted".
    """
    if fingerprint is None:
        return None
    matched = _matched_entry(fingerprint, entries)
    if matched is None:
        return None
    entry, network = matched
    name = str(entry.get("name") or "").strip()
    return name or f"{network.network_address}/{network.prefixlen}"


def resolve_trusted_lan_host(
    value: str,
    trusted_networks: Any = None,
    *,
    detect: Optional[Callable[[], Optional[NetworkFingerprint]]] = None,
) -> Optional[str]:
    """Resolve the LAN bind address only when the current network is trusted.

    ``lanHost`` keeps its ``""`` / ``auto`` / explicit-IPv4 meaning, but it is now
    gated on ``lanTrustedNetworks``: an empty or missing list never binds, and an
    explicit IPv4 must still sit inside the matched entry's subnet. The watcher
    calls this on every tick, so leaving a trusted network closes the listener and
    returning reopens it.
    """
    spec = (value or "").strip()
    if not spec:
        return None
    entries = trusted_networks if isinstance(trusted_networks, (list, tuple)) else []
    if not entries:
        return None
    detect_fn = detect or detect_network
    try:
        fingerprint = detect_fn()
    except Exception:  # noqa: BLE001 - detection must never kill the watcher
        return None
    matched = _matched_entry(fingerprint, entries) if fingerprint is not None else None
    if matched is None:
        return None
    candidate = fingerprint.ipv4 if spec == "auto" else spec
    candidate = str(candidate or "").strip()
    if not _is_rfc1918(candidate):
        return None
    _, network = matched
    try:
        if ipaddress.ip_address(candidate) not in network:
            return None
    except ValueError:
        return None
    return candidate


def build_trusted_network_entry(
    fingerprint: NetworkFingerprint,
    name: Optional[str] = None,
    *,
    include_gateway_mac: bool = True,
) -> Dict[str, str]:
    """Build the config entry ``lan-trust`` prints and appends.

    Raises ValueError for a non-RFC1918 network so a public Wi-Fi can never be
    written into the trust list.
    """
    network = fingerprint.network
    if not any(network.subnet_of(private) for private in _RFC1918_NETWORKS):
        raise ValueError("Only RFC1918 networks can be trusted")
    label = (name or "").strip() or f"{fingerprint.iface} network"
    entry: Dict[str, str] = {
        "name": label,
        "subnet": f"{network.network_address}/{network.prefixlen}",
    }
    mac = normalise_mac(fingerprint.gateway_mac) if include_gateway_mac else None
    if mac:
        entry["gatewayMac"] = mac
    return entry


def trusted_network_entries(cfg: Dict[str, Any]) -> List[Any]:
    """The configured trust list, or an empty list when it is absent or malformed."""
    raw = (cfg or {}).get("lanTrustedNetworks")
    return list(raw) if isinstance(raw, list) else []


def add_trusted_network(cfg: Dict[str, Any], entry: Dict[str, Any]) -> bool:
    """Append ``entry`` to ``cfg["lanTrustedNetworks"]`` unless it already exists.

    Deduplication is by subnet plus normalised gateway MAC, so re-running
    ``lan-trust --write`` on the same network is idempotent. Returns True when the
    list changed.
    """
    entries = trusted_network_entries(cfg)
    subnet = str((entry or {}).get("subnet") or "").strip()
    mac = normalise_mac((entry or {}).get("gatewayMac")) or ""
    for existing in entries:
        if not isinstance(existing, dict):
            continue
        if str(existing.get("subnet") or "").strip() != subnet:
            continue
        if (normalise_mac(existing.get("gatewayMac")) or "") != mac:
            continue
        cfg["lanTrustedNetworks"] = entries
        return False
    entries.append(dict(entry or {}))
    cfg["lanTrustedNetworks"] = entries
    return True


def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """Load configuration from JSON file and merge with environment variable overrides."""
    path = config_path or os.environ.get("AQM_CONFIG_PATH") or DEFAULT_CONFIG_FILE
    cfg: Dict[str, Any] = {
        "host": "127.0.0.1",
        "port": 8741,
        "lanHost": "",
        "lanTrustedNetworks": [],
        "dbPath": DEFAULT_DB_PATH,
        "activeHoursStart": "08:00",
        "activeHoursEnd": "22:00",
        "bearerToken": "",
        "relayKeyHex": "",
        "gistId": "",
        "pollIntervalSeconds": 300,
        "healthchecksPingUrl": "",
        "healthchecksIntervalSeconds": 60,
    }

    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    cfg.update(loaded)
        except Exception:
            pass

    # Environment variables take precedence over config file values
    if os.environ.get("AQM_BEARER_TOKEN"):
        cfg["bearerToken"] = os.environ["AQM_BEARER_TOKEN"]
    if os.environ.get("AQM_RELAY_KEY_HEX"):
        cfg["relayKeyHex"] = os.environ["AQM_RELAY_KEY_HEX"]
    if os.environ.get("AQM_GIST_ID"):
        cfg["gistId"] = os.environ["AQM_GIST_ID"]
    if os.environ.get("AQM_DB_PATH"):
        cfg["dbPath"] = os.path.expanduser(os.environ["AQM_DB_PATH"])
    if os.environ.get("AQM_HOST"):
        cfg["host"] = os.environ["AQM_HOST"]
    if "AQM_LAN_HOST" in os.environ:
        cfg["lanHost"] = os.environ["AQM_LAN_HOST"]
    if os.environ.get("AQM_PORT"):
        try:
            cfg["port"] = int(os.environ["AQM_PORT"])
        except ValueError:
            pass
    if os.environ.get("AQM_ACTIVE_HOURS_START"):
        cfg["activeHoursStart"] = os.environ["AQM_ACTIVE_HOURS_START"]
    if os.environ.get("AQM_ACTIVE_HOURS_END"):
        cfg["activeHoursEnd"] = os.environ["AQM_ACTIVE_HOURS_END"]
    if os.environ.get("AQM_POLL_INTERVAL_SECONDS"):
        try:
            cfg["pollIntervalSeconds"] = int(os.environ["AQM_POLL_INTERVAL_SECONDS"])
        except ValueError:
            pass
    if os.environ.get("AQM_HEALTHCHECKS_PING_URL"):
        cfg["healthchecksPingUrl"] = os.environ["AQM_HEALTHCHECKS_PING_URL"].strip()
    if os.environ.get("AQM_HEALTHCHECKS_INTERVAL_SECONDS"):
        try:
            cfg["healthchecksIntervalSeconds"] = int(os.environ["AQM_HEALTHCHECKS_INTERVAL_SECONDS"])
        except ValueError:
            pass

    return cfg


def live_user_config_path() -> str:
    """The on-disk collector config for this user, independent of test monkeypatches."""
    return os.path.realpath(
        os.path.join(os.path.expanduser("~"), ".config", "ai-quota-monitor", "config.json")
    )


def _refuse_live_config_write_from_tests(path: str) -> None:
    """Unit tests must never replace the login collector's config."""
    if "unittest" not in sys.modules and not os.environ.get("PYTEST_CURRENT_TEST"):
        return
    try:
        writing_live_file = os.path.realpath(path) == live_user_config_path()
    except OSError:
        return
    if writing_live_file:
        raise RuntimeError("Refusing to write the user collector config from a test")


def _merge_preserving_secrets(cfg: Dict[str, Any], existing: Dict[str, Any]) -> Dict[str, Any]:
    """Overlay cfg onto existing. Never replace a non-empty secret with a blank."""
    merged = dict(existing)
    merged.update(cfg)
    for key in _PRESERVED_SECRET_KEYS:
        if key not in cfg:
            continue
        incoming = cfg.get(key)
        previous = existing.get(key)
        incoming_blank = incoming is None or not str(incoming).strip()
        if incoming_blank and str(previous or "").strip():
            merged[key] = previous
    return merged


def save_config(cfg: Dict[str, Any], config_path: Optional[str] = None) -> None:
    """Atomically save configuration to JSON file with 0600 permissions.

    An existing file is the base. Keys in cfg overlay it. bearerToken, relayKeyHex,
    gistId, and healthchecksPingUrl are kept when the incoming value is blank.
    """
    path = config_path or os.environ.get("AQM_CONFIG_PATH") or DEFAULT_CONFIG_FILE
    _refuse_live_config_write_from_tests(path)
    to_write: Dict[str, Any] = dict(cfg)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception as exc:
            raise RuntimeError("Refusing to replace an unreadable collector config") from exc
        if isinstance(existing, dict):
            to_write = _merge_preserving_secrets(cfg, existing)
    parent_dir = os.path.dirname(path)
    if parent_dir and not os.path.exists(parent_dir):
        os.makedirs(parent_dir, mode=0o700, exist_ok=True)

    temp_path = f"{path}.tmp.{secrets.token_hex(4)}"
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(to_write, f, indent=2)
    os.chmod(temp_path, 0o600)
    os.replace(temp_path, path)


def init_config(config_path: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    """Initialize a default configuration file with secure randomly generated keys.
    
    Creates ~/.config/ai-quota-monitor/config.json with 0600 permissions if not present.
    Ensures bearerToken and relayKeyHex are generated if missing.
    """
    path = config_path or os.environ.get("AQM_CONFIG_PATH") or DEFAULT_CONFIG_FILE
    parent_dir = os.path.dirname(path)
    if parent_dir and not os.path.exists(parent_dir):
        os.makedirs(parent_dir, mode=0o700, exist_ok=True)

    if os.path.exists(path) and not force:
        existing = load_config(path)
        changed = False
        if not existing.get("bearerToken") or not str(existing["bearerToken"]).strip():
            existing["bearerToken"] = secrets.token_hex(32)
            changed = True
        if not existing.get("relayKeyHex") or not str(existing["relayKeyHex"]).strip():
            existing["relayKeyHex"] = secrets.token_hex(32)
            changed = True
        if changed:
            save_config(existing, path)
        return existing

    new_cfg = {
        "host": "127.0.0.1",
        "port": 8741,
        "lanHost": "",
        "lanTrustedNetworks": [],
        "dbPath": DEFAULT_DB_PATH,
        "activeHoursStart": "08:00",
        "activeHoursEnd": "22:00",
        "bearerToken": secrets.token_hex(32),
        "relayKeyHex": secrets.token_hex(32),
        "gistId": "",
        "pollIntervalSeconds": 300,
        "healthchecksPingUrl": "",
        "healthchecksIntervalSeconds": 60,
    }

    save_config(new_cfg, path)
    return new_cfg
