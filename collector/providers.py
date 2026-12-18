"""Defensive quota collectors and parsers for agy, opencode go, grok, and claude providers."""
import concurrent.futures
import datetime
import json
import math
import os
import shutil
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Set, Tuple

from collector.pace import (
    calculate_elapsed_percent,
    calculate_pace_delta,
    determine_bucket_status,
    parse_iso_datetime,
)
from collector.smart_prime import evaluate_smart_prime, resolve_grok_bin
from collector.storage import QuotaStorage

DEFAULT_AGY_BIN = "/opt/homebrew/bin/agy"
DEFAULT_OPENCODE_DB = os.path.expanduser("~/.local/share/opencode/opencode.db")
DEFAULT_CLAUDE_T3_CACHE = os.path.expanduser("~/.t3/caches/claudeAgent.json")
CLAUDE_CACHE_STALE_SECONDS = 30 * 60
# Manual refresh budget per provider, comfortably inside Android's 10s read timeout.
MANUAL_REFRESH_PROVIDER_TIMEOUT_SECONDS = 5.0
_TIMEOUT_PROVIDER_ERRORS = frozenset({
    "timeout",
    "agy timed out",
    "opencode timed out",
    "usage_command_timeout",
})


class AgyProvider:
    """Official CLI provider for Antigravity (Gemini & 3P Models)."""

    def __init__(self, bin_path: Optional[str] = None):
        self.bin_path = bin_path or shutil.which("agy") or (
            DEFAULT_AGY_BIN if os.path.exists(DEFAULT_AGY_BIN) else None
        )

    def collect(self, timeout: float = 60) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Run agy CLI and return raw parsed output dict or error string."""
        if not self.bin_path or not os.path.exists(self.bin_path):
            return None, "agy binary not found"

        env = {**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
        print_timeout = "20s" if timeout >= 20 else f"{max(1, int(math.ceil(timeout)))}s"
        cmd = [self.bin_path, "-p", "/usage", "--output-format", "json", "--print-timeout", print_timeout]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
            if proc.returncode != 0:
                # Pattern-match timeout stderr only; never log or return raw stderr.
                stderr_lower = (proc.stderr or "").lower()
                if "timed out" in stderr_lower or "timeout" in stderr_lower:
                    return None, "agy timed out"
                return None, f"agy returned exit code {proc.returncode}"
            data = json.loads(proc.stdout)
            return data, None
        except subprocess.TimeoutExpired:
            return None, "agy timed out"
        except Exception as e:
            return None, f"agy invocation error: {type(e).__name__}"

    @staticmethod
    def parse(raw_data: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Defensively parse raw agy CLI output into bucket dictionaries."""
        if not raw_data or not isinstance(raw_data, dict):
            return []

        # Target: raw_data['command']['data']['groups'][].buckets[]
        groups = (
            raw_data.get("command", {})
            .get("data", {})
            .get("groups", [])
        )
        if not isinstance(groups, list):
            return []

        buckets: List[Dict[str, Any]] = []
        for g in groups:
            if not isinstance(g, dict):
                continue
            group_name = g.get("name", "Gemini Models")
            bucket_list = g.get("buckets", [])
            if not isinstance(bucket_list, list):
                continue

            for b in bucket_list:
                if not isinstance(b, dict):
                    continue
                bid = b.get("id", "")
                name = b.get("name", bid)
                window_raw = b.get("window", "")

                # Window duration hours
                if "5h" in bid or "5h" in window_raw:
                    window_hours = 5.0
                    window_type = "rolling"
                else:
                    window_hours = 168.0
                    window_type = "weekly"

                # Standard labels and groups
                label = name
                if bid == "gemini-argon-wtu-weekly":
                    label = "Gemini 4 Argon Weekly"
                    group_name = "Gemini 4 Argon"
                elif bid == "gemini-5h":
                    label = "Gemini 5-Hour"
                    group_name = "Gemini Models"
                elif bid == "gemini-weekly":
                    label = "Gemini Weekly"
                    group_name = "Gemini Models"
                elif bid == "3p-5h":
                    label = "AGY 3P 5-Hour"
                    group_name = "AGY 3P"
                elif bid == "3p-weekly":
                    label = "AGY 3P Weekly"
                    group_name = "AGY 3P"

                # Low 10: Do not default missing agy remaining_fraction to 1.0 (skip bucket if None or invalid)
                raw_frac = b.get("remaining_fraction")
                if raw_frac is None:
                    continue
                try:
                    if isinstance(raw_frac, dict) and "val" in raw_frac:
                        rem_fraction = float(raw_frac["val"])
                    else:
                        rem_fraction = float(raw_frac)
                except (ValueError, TypeError):
                    continue

                rem_fraction = max(0.0, min(1.0, rem_fraction))
                rem_percent = round(rem_fraction * 100.0, 1)
                used_percent = round(100.0 - rem_percent, 1)
                resets_at = b.get("reset_time")

                buckets.append({
                    "id": bid,
                    "group": group_name,
                    "label": label,
                    "windowType": window_type,
                    "windowDurationHours": window_hours,
                    "remainingPercent": rem_percent,
                    "usedPercent": used_percent,
                    "resetsAt": resets_at,
                })

        return buckets


class OpencodeGoProvider:
    """Provider for OpenCode Go (DeepSeek 4.1 Flash)."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or DEFAULT_OPENCODE_DB

    def _get_api_key(self) -> Optional[str]:
        # Try sqlite db first
        if os.path.exists(self.db_path):
            try:
                uri = f"file:{self.db_path}?mode=ro"
                with sqlite3.connect(uri, uri=True) as conn:
                    cur = conn.execute(
                        """
                        SELECT value FROM credential
                        WHERE integration_id IN ('opencode-go', 'opencode')
                          AND coalesce(active, 1) = 1;
                        """
                    )
                    rows = cur.fetchall()
                    for (v,) in rows:
                        try:
                            j = json.loads(v)
                            key = j.get("key") or j.get("apiKey") or j.get("access")
                            if key:
                                return key
                        except Exception:
                            if v:
                                return v
            except Exception:
                pass

        return os.environ.get("OPENCODE_API_KEY")

    def collect(self, timeout: float = 20) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Fetch usage from opencode API."""
        key = self._get_api_key()
        if not key:
            return None, "OpenCode credentials not found"

        req = urllib.request.Request(
            "https://opencode.ai/zen/go/v1/usage",
            headers={
                "User-Agent": "opencode/2.2.2",
                "Accept": "application/json",
                "Authorization": f"Bearer {key}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data, None
        except urllib.error.HTTPError as e:
            return None, f"HTTP {e.code}"
        except TimeoutError:
            return None, "opencode timed out"
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                return None, "opencode timed out"
            return None, f"OpenCode request error: {type(e).__name__}"
        except Exception as e:
            return None, f"OpenCode request error: {type(e).__name__}"

    @staticmethod
    def parse(raw_data: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Defensively parse OpenCode Go response.
        
        Handles both usage.{rolling,weekly,monthly} and double-nested usage.usage.{rolling,weekly,monthly}.
        """
        if not raw_data or not isinstance(raw_data, dict):
            return []

        # Handle double nesting or single nesting
        usage = raw_data.get("usage", raw_data)
        if isinstance(usage, dict) and "usage" in usage and isinstance(usage["usage"], dict):
            usage = usage["usage"]

        if not isinstance(usage, dict):
            return []

        specs = [
            ("rolling", "opencode-rolling", "5-Hour Rolling", "rolling", 5.0),
            ("weekly", "opencode-weekly", "Weekly Pool", "weekly", 168.0),
            ("monthly", "opencode-monthly", "Monthly Pool", "monthly", 720.0),
        ]

        buckets: List[Dict[str, Any]] = []
        for key, bid, label, window_type, window_hours in specs:
            w_obj = usage.get(key)
            if not isinstance(w_obj, dict):
                continue

            # Fail closed: skip window if status != 'ok' or percent missing/None/non-numeric
            if w_obj.get("status") != "ok":
                continue

            raw_percent = w_obj.get("percent")
            if raw_percent is None:
                continue

            try:
                if isinstance(raw_percent, dict) and "val" in raw_percent:
                    used_pct = float(raw_percent["val"])
                else:
                    used_pct = float(raw_percent)
            except (ValueError, TypeError):
                continue

            used_pct = max(0.0, min(100.0, round(used_pct, 1)))
            rem_pct = round(100.0 - used_pct, 1)
            resets_at = w_obj.get("resetsAt")

            buckets.append({
                "id": bid,
                "group": "OpenCode Go",
                "label": label,
                "windowType": window_type,
                "windowDurationHours": window_hours,
                "remainingPercent": rem_pct,
                "usedPercent": used_pct,
                "resetsAt": resets_at,
            })

        return buckets


class GrokProvider:
    """Provider for Grok Build CLI via the official non-inference usage command."""

    def __init__(self, grok_bin: Optional[str] = None):
        self.grok_bin = grok_bin

    def collect(self, timeout: float = 60) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Run `grok usage --json` and return its parsed JSON object or a sanitized status."""
        bin_path = resolve_grok_bin(self.grok_bin)
        if not bin_path or not os.path.exists(bin_path):
            return None, "grok_binary_not_found"

        try:
            proc = subprocess.run(
                [bin_path, "usage", "--json"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return None, "usage_command_timeout"
        except Exception as e:
            return None, f"usage_command_error_{type(e).__name__}"

        if proc.returncode != 0:
            # Pattern-match only; never log, return, or embed stdout/stderr contents.
            if "not signed in" in (proc.stderr or "").lower():
                return None, "sign_in_required"
            return None, f"usage_command_failed_exit_{proc.returncode}"

        stdout = proc.stdout or ""
        if "managed by your team" in stdout.lower():
            return None, "team_managed"

        try:
            data = json.loads(stdout)
        except (json.JSONDecodeError, ValueError, TypeError):
            return None, "parse_error"
        if not isinstance(data, dict):
            return None, "parse_error"
        return data, None

    @staticmethod
    def parse(raw_data: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Defensively parse `grok usage --json` into ONE unified weekly bucket.

        Requires ``status == "ok"`` and a numeric (not boolean) ``usedPercent``;
        otherwise fails closed with an empty list so the provider reports
        ``parse_error``. The official command reports only the total pool usage,
        so ``productBreakdown`` is always empty.
        """
        if not raw_data or not isinstance(raw_data, dict):
            return []
        if raw_data.get("status") != "ok":
            return []

        raw_used = raw_data.get("usedPercent")
        if isinstance(raw_used, bool) or not isinstance(raw_used, (int, float)):
            return []
        used_val = float(raw_used)
        if not math.isfinite(used_val):
            return []

        used_pct = max(0.0, min(100.0, round(used_val, 1)))
        resets_raw = raw_data.get("resetsAt")
        resets_at = resets_raw if isinstance(resets_raw, str) else None

        # The official command reports a single weekly pool; any other period
        # keeps the same 168h default until the CLI exposes another window.
        window_hours = 168.0

        return [{
            "id": "grok-weekly-credits",
            "group": "Grok Unified",
            "label": "Grok Weekly Credits",
            "windowType": "weekly",
            "windowDurationHours": window_hours,
            "remainingPercent": round(100.0 - used_pct, 1),
            "usedPercent": used_pct,
            "resetsAt": resets_at,
            "productBreakdown": [],
        }]


class ClaudeProvider:
    """Read-only provider for Claude subscription limits from T3 Code's cache."""

    _WINDOW_SPECS = (
        ("five_hour", "claude-5h", "Claude 5h", "rolling", 5.0),
        ("seven_day", "claude-weekly", "Claude 7d", "weekly", 168.0),
    )

    _SAFE_WINDOW_KEYS = (
        "id",
        "kind",
        "label",
        "windowDurationMins",
        "usedPercent",
        "resetsAt",
    )

    def __init__(self, cache_path: Optional[str] = None):
        raw_path = cache_path or os.environ.get("AQM_CLAUDE_T3_CACHE") or DEFAULT_CLAUDE_T3_CACHE
        self.cache_path = os.path.expanduser(raw_path)

    def collect(self) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Read only usageLimits.{checkedAt, windows} from T3 Code's claudeAgent cache.

        Never copies, logs, returns, or includes in error strings any other key
        (such as ``auth``) or raw file contents.
        """
        if not self.cache_path or not os.path.exists(self.cache_path):
            return None, "cache_missing"

        try:
            with open(self.cache_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except FileNotFoundError:
            return None, "cache_missing"
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return None, "format_changed"
        except OSError as exc:
            return None, f"cache_read_error: {type(exc).__name__}"

        if not isinstance(raw, dict):
            return None, "format_changed"

        usage_limits = raw.get("usageLimits")
        if usage_limits is None:
            return None, "not_subscribed"
        if not isinstance(usage_limits, dict):
            return None, "format_changed"

        windows = usage_limits.get("windows")
        if not isinstance(windows, list):
            return None, "format_changed"

        raw_checked_at = usage_limits.get("checkedAt")
        safe_checked_at = raw_checked_at if isinstance(raw_checked_at, str) else None
        safe_windows: List[Dict[str, Any]] = []
        for item in windows:
            if not isinstance(item, dict):
                continue
            safe_windows.append({
                key: item[key]
                for key in self._SAFE_WINDOW_KEYS
                if key in item
            })

        return {"checkedAt": safe_checked_at, "windows": safe_windows}, None

    @staticmethod
    def normalized_checked_at(usage_limits: Optional[Dict[str, Any]]) -> Optional[str]:
        """Return UTC ISO-8601 checkedAt string if valid, else None."""
        if not isinstance(usage_limits, dict):
            return None
        checked_at = usage_limits.get("checkedAt")
        if not isinstance(checked_at, str) or not checked_at.strip():
            return None
        parsed = parse_iso_datetime(checked_at)
        if parsed is None:
            return None
        return parsed.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def is_stale(
        usage_limits: Optional[Dict[str, Any]],
        now: Optional[datetime.datetime] = None,
    ) -> bool:
        """Return True when checkedAt is missing, unparseable, or older than CLAUDE_CACHE_STALE_SECONDS."""
        if not isinstance(usage_limits, dict):
            return True
        checked_at = usage_limits.get("checkedAt")
        if not isinstance(checked_at, str) or not checked_at.strip():
            return True
        checked_dt = parse_iso_datetime(checked_at)
        if checked_dt is None:
            return True
        now_dt = _coerce_utc(now)
        return (now_dt - checked_dt).total_seconds() > CLAUDE_CACHE_STALE_SECONDS

    @staticmethod
    def parse(
        usage_limits: Optional[Dict[str, Any]],
        now: Optional[datetime.datetime] = None,
    ) -> List[Dict[str, Any]]:
        """Defensively parse T3 Code usageLimits into normalized raw Claude buckets."""
        if not usage_limits or not isinstance(usage_limits, dict):
            return []

        windows = usage_limits.get("windows")
        if not isinstance(windows, list):
            return []

        now_dt = _coerce_utc(now)
        by_id: Dict[str, Dict[str, Any]] = {}
        for item in windows:
            if not isinstance(item, dict):
                continue
            wid = item.get("id")
            if isinstance(wid, str) and wid not in by_id:
                by_id[wid] = item

        buckets: List[Dict[str, Any]] = []
        for wire_id, bid, label, window_type, window_hours in ClaudeProvider._WINDOW_SPECS:
            win = by_id.get(wire_id)
            if win is None:
                continue

            raw_used = win.get("usedPercent")
            if isinstance(raw_used, bool) or not isinstance(raw_used, (int, float)):
                continue
            used_val = float(raw_used)
            if not math.isfinite(used_val):
                continue

            used_pct = max(0.0, min(100.0, round(used_val, 1)))
            rem_pct = round(100.0 - used_pct, 1)

            raw_resets = win.get("resetsAt")
            resets_dt = parse_iso_datetime(raw_resets) if isinstance(raw_resets, str) else None
            if resets_dt is not None:
                if resets_dt <= now_dt:
                    used_pct = 0.0
                    rem_pct = 100.0
                    resets_at: Optional[str] = None
                else:
                    resets_at = resets_dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            else:
                resets_at = None

            buckets.append({
                "id": bid,
                "group": "Claude",
                "label": label,
                "windowType": window_type,
                "windowDurationHours": window_hours,
                "remainingPercent": rem_pct,
                "usedPercent": used_pct,
                "resetsAt": resets_at,
            })

        return buckets


def _coerce_utc(moment: Optional[datetime.datetime]) -> datetime.datetime:
    if moment is None:
        return datetime.datetime.now(datetime.timezone.utc)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=datetime.timezone.utc)
    return moment.astimezone(datetime.timezone.utc)


def normalize_bucket(
    bucket_raw: Dict[str, Any],
    captured_at: str,
    storage: Optional[QuotaStorage] = None,
) -> Dict[str, Any]:
    """Normalize a raw bucket dict into the standard v1 schema with pace and burn analytics."""
    bid = bucket_raw["id"]
    group = bucket_raw.get("group", "")
    label = bucket_raw.get("label", bid)
    window_type = bucket_raw.get("windowType", "weekly")
    window_hours = float(bucket_raw.get("windowDurationHours", 168.0))
    rem_pct = float(bucket_raw.get("remainingPercent", 100.0))
    used_pct = float(bucket_raw.get("usedPercent", 0.0))
    resets_at = bucket_raw.get("resetsAt")

    captured_dt = parse_iso_datetime(captured_at) or datetime.datetime.now(datetime.timezone.utc)
    resets_dt = parse_iso_datetime(resets_at) if resets_at else None

    # Calculate elapsed percent & pace delta
    elapsed_pct = calculate_elapsed_percent(captured_dt, resets_dt, window_hours)
    pace_delta = calculate_pace_delta(used_pct, elapsed_pct)

    # Burn rate & projected remaining
    if storage:
        burn_rate, projected_rem = storage.get_burn_rate_and_projection(
            bucket_id=bid,
            current_used=used_pct,
            current_remaining=rem_pct,
            captured_at_str=captured_at,
            resets_at_str=resets_at,
            window_hours=window_hours,
        )
    else:
        # Fallback without storage
        elapsed_hours = 0.0
        if resets_dt and window_hours > 0:
            elapsed_sec = (window_hours * 3600.0) - (resets_dt - captured_dt).total_seconds()
            elapsed_hours = max(0.0, elapsed_sec / 3600.0)
        burn_rate = round(used_pct / elapsed_hours, 2) if elapsed_hours > 0 else 0.0

        hours_to_reset = max(0.0, (resets_dt - captured_dt).total_seconds() / 3600.0) if resets_dt else 0.0
        projected_rem = round(max(0.0, min(100.0, rem_pct - (burn_rate * hours_to_reset))), 1)

    status = determine_bucket_status(rem_pct, pace_delta, projected_rem)

    normalized: Dict[str, Any] = {
        "id": bid,
        "group": group,
        "label": label,
        "windowType": window_type,
        "windowDurationHours": int(window_hours) if window_hours.is_integer() else window_hours,
        "remainingPercent": rem_pct,
        "usedPercent": used_pct,
        "resetsAt": resets_at,
        "elapsedPercent": elapsed_pct,
        "paceDeltaPercent": pace_delta,
        "burnRatePerHour": burn_rate,
        "projectedRemainingAtReset": projected_rem,
        "status": status,
    }

    product_breakdown = bucket_raw.get("productBreakdown")
    if isinstance(product_breakdown, list):
        normalized["productBreakdown"] = product_breakdown

    return normalized


_PRE_NORMALIZED_BUCKET_FIELDS = (
    "elapsedPercent",
    "paceDeltaPercent",
    "burnRatePerHour",
    "projectedRemainingAtReset",
    "status",
)


def _preserve_or_normalize_bucket(
    bucket: Dict[str, Any],
    captured_at: str,
    storage: Optional[QuotaStorage],
) -> Dict[str, Any]:
    """Preserve already-normalized cached buckets verbatim so stale fallback does not corrupt burn/status."""
    if all(field in bucket for field in _PRE_NORMALIZED_BUCKET_FIELDS):
        return dict(bucket)
    return normalize_bucket(bucket, captured_at, storage)


def assemble_snapshot(
    agy_buckets: List[Dict[str, Any]],
    opencode_buckets: List[Dict[str, Any]],
    grok_buckets: List[Dict[str, Any]],
    storage: Optional[QuotaStorage] = None,
    smart_prime_info: Optional[Dict[str, Any]] = None,
    host_name: Optional[str] = None,
    captured_at: Optional[str] = None,
    errors: Optional[Dict[str, str]] = None,
    claude_buckets: Optional[List[Dict[str, Any]]] = None,
    claude_checked_at: Optional[str] = None,
    pre_normalized_providers: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Assemble normalized v1 Quota Snapshot from provider buckets."""
    timestamp = captured_at or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    host = "collector"
    errs = errors or {}
    pre_norm = pre_normalized_providers or set()

    # Normalize fresh buckets; preserve already-normalized cached buckets on stale fallback.
    norm_agy = [
        _preserve_or_normalize_bucket(b, timestamp, storage) if "agy" in pre_norm else normalize_bucket(b, timestamp, storage)
        for b in agy_buckets
    ]
    norm_oc = [
        _preserve_or_normalize_bucket(b, timestamp, storage) if "opencode_go" in pre_norm else normalize_bucket(b, timestamp, storage)
        for b in opencode_buckets
    ]
    norm_grok = [
        _preserve_or_normalize_bucket(b, timestamp, storage) if "grok" in pre_norm else normalize_bucket(b, timestamp, storage)
        for b in grok_buckets
    ]
    norm_claude = [
        _preserve_or_normalize_bucket(b, timestamp, storage) if "claude" in pre_norm else normalize_bucket(b, timestamp, storage)
        for b in (claude_buckets or [])
    ]

    # Map bucket IDs for role lookups
    all_buckets_map = {b["id"]: b for b in (norm_agy + norm_oc + norm_grok + norm_claude)}

    # Orca Roles resolution
    # PLANNER: Gemini 4 Argon
    planner_bucket = all_buckets_map.get("gemini-argon-wtu-weekly")
    planner_rem = planner_bucket["remainingPercent"] if planner_bucket else 0.0
    planner_status = planner_bucket["status"] if planner_bucket else "unknown"

    # BUILDER: min(gemini-5h, opencode-rolling)
    gemini_5h = all_buckets_map.get("gemini-5h")
    oc_rolling = all_buckets_map.get("opencode-rolling")

    if gemini_5h and oc_rolling:
        if gemini_5h["remainingPercent"] <= oc_rolling["remainingPercent"]:
            builder_bucket = gemini_5h
        else:
            builder_bucket = oc_rolling
    elif gemini_5h:
        builder_bucket = gemini_5h
    elif oc_rolling:
        builder_bucket = oc_rolling
    else:
        builder_bucket = None

    builder_rem = builder_bucket["remainingPercent"] if builder_bucket else 0.0
    builder_status = builder_bucket["status"] if builder_bucket else "unknown"
    builder_primary_id = builder_bucket["id"] if builder_bucket else "gemini-5h"

    # REVIEWER: Grok (single unified weekly credit pool)
    reviewer_bucket = all_buckets_map.get("grok-weekly-credits")
    reviewer_rem = reviewer_bucket["remainingPercent"] if reviewer_bucket else 0.0
    reviewer_status = "primed"
    rem_sec = smart_prime_info.get("grokTokenRemainingSeconds") if smart_prime_info else None
    if reviewer_bucket and reviewer_bucket["status"] in ("warning", "critical"):
        reviewer_status = reviewer_bucket["status"]
    elif errs.get("grok") == "parse_error":
        reviewer_status = "parse_error"
    elif rem_sec is not None and 0 < rem_sec < 900:
        reviewer_status = "near_expiry"

    orca_roles = [
        {
            "role": "PLANNER",
            "label": "Gemini 4 Argon",
            "primaryBucketId": "gemini-argon-wtu-weekly",
            "remainingPercent": planner_rem,
            "status": planner_status,
        },
        {
            "role": "BUILDER",
            "label": "Gemini Pool / OpenCode",
            "primaryBucketId": builder_primary_id,
            "remainingPercent": builder_rem,
            "status": builder_status,
        },
        {
            "role": "REVIEWER",
            "label": "Grok Unified",
            "primaryBucketId": "grok-weekly-credits",
            "remainingPercent": reviewer_rem,
            "status": reviewer_status,
        },
    ]

    providers = [
        {
            "id": "agy",
            "displayName": "Antigravity (CLI)",
            "subtitle": "Gemini 4 Argon, Gemini Pool & 3P",
            "status": errs.get("agy", "ok"),
            "buckets": norm_agy,
        },
        {
            "id": "opencode_go",
            "displayName": "OpenCode Go",
            "subtitle": "5h, Weekly & Monthly",
            "status": errs.get("opencode_go", "ok"),
            "buckets": norm_oc,
        },
        {
            "id": "grok",
            "displayName": "Grok",
            "subtitle": "Build, Bot & Cursor Weekly",
            "status": errs.get("grok", "ok"),
            "buckets": norm_grok,
        },
        {
            "id": "claude",
            "displayName": "Claude",
            "subtitle": "5h & Weekly (via T3 Code)",
            "status": errs.get("claude", "ok"),
            "sourceCheckedAt": claude_checked_at,
            "buckets": norm_claude,
        },
    ]

    history = storage.get_history(limit=50) if storage else []

    if storage is not None:
        activity = storage.get_activity_summary(now_iso=timestamp)
    else:
        activity = {
            "window5h": [],
            "window24h": [],
            "window7d": [],
            "window30d": [],
        }

    smart_prime = smart_prime_info or {
        "policy": "active_hours_or_manual",
        "activeHoursStart": "08:00",
        "activeHoursEnd": "22:00",
        "grokTokenExpiresAt": None,
        "grokTokenRemainingSeconds": 0,
        "lastPrimedAt": None,
        "signInRequired": False,
    }

    return {
        "schemaVersion": 1,
        "capturedAt": timestamp,
        "host": host,
        "smartPrime": smart_prime,
        "orcaRoles": orca_roles,
        "providers": providers,
        "history": history,
        "activity": activity,
    }


def collect_all_quotas(
    storage: Optional[QuotaStorage] = None,
    force_prime: bool = False,
    manual_refresh: bool = False,
    active_hours_start: str = "08:00",
    active_hours_end: str = "22:00",
    grok_auth_path: Optional[str] = None,
    tz: Optional[datetime.tzinfo] = None,
    claude_cache_path: Optional[str] = None,
    cached_snapshot: Optional[Dict[str, Any]] = None,
    manual_refresh_timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Orchestrate concurrent provider collection, record fresh readings, and assemble snapshot."""
    budget = (
        manual_refresh_timeout
        if manual_refresh_timeout is not None
        else MANUAL_REFRESH_PROVIDER_TIMEOUT_SECONDS
    )

    agy_prov = AgyProvider()
    oc_prov = OpencodeGoProvider()
    grok_prov = GrokProvider()
    claude_prov = ClaudeProvider(cache_path=claude_cache_path)

    timeout_kwargs: Dict[str, Any] = {"timeout": budget} if manual_refresh else {}

    def _collect_agy():
        return agy_prov.collect(**timeout_kwargs)

    def _collect_opencode():
        return oc_prov.collect(**timeout_kwargs)

    def _collect_grok():
        started = time.monotonic()
        prime = evaluate_smart_prime(
            auth_path=grok_auth_path,
            active_hours_start=active_hours_start,
            active_hours_end=active_hours_end,
            force=force_prime,
            manual_refresh=manual_refresh,
            tz=tz,
            **timeout_kwargs,
        )
        if (
            manual_refresh
            and isinstance(prime, dict)
            and prime.get("reason") == "prime_subprocess_timeout"
        ):
            # Never double-spend the manual budget on a second Grok subprocess.
            return prime, None, "usage_command_timeout"
        if manual_refresh:
            remaining_budget = max(0.1, budget - (time.monotonic() - started))
            raw, err = grok_prov.collect(timeout=remaining_budget)
        else:
            raw, err = grok_prov.collect()
        return prime, raw, err

    def _collect_claude():
        return claude_prov.collect()

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=4)
    futures = {
        "agy": executor.submit(_collect_agy),
        "opencode_go": executor.submit(_collect_opencode),
        "grok": executor.submit(_collect_grok),
        "claude": executor.submit(_collect_claude),
    }
    results: Dict[str, Any] = {}
    try:
        if manual_refresh:
            concurrent.futures.wait(futures.values(), timeout=budget)
        else:
            concurrent.futures.wait(futures.values())
        for name, fut in futures.items():
            if not fut.done():
                results[name] = None
                continue
            try:
                results[name] = fut.result()
            except Exception:
                results[name] = None
    finally:
        # Never block on a hung worker during a bounded manual refresh: `with`
        # ThreadPoolExecutor would join every thread on __exit__.
        executor.shutdown(wait=not manual_refresh, cancel_futures=manual_refresh)

    def _fallback_prime_info() -> Dict[str, Any]:
        if isinstance(cached_snapshot, dict):
            candidate = cached_snapshot.get("smartPrime")
            if isinstance(candidate, dict):
                return dict(candidate)
        return {
            "policy": "active_hours_or_manual",
            "activeHoursStart": active_hours_start,
            "activeHoursEnd": active_hours_end,
            "grokTokenExpiresAt": None,
            "grokTokenRemainingSeconds": 0,
            "lastPrimedAt": None,
            "signInRequired": False,
            "reason": "prime_subprocess_timeout",
        }

    agy_result = results.get("agy")
    if agy_result is None:
        agy_raw, agy_err = None, "timeout"
    else:
        agy_raw, agy_err = agy_result

    oc_result = results.get("opencode_go")
    if oc_result is None:
        oc_raw, oc_err = None, "timeout"
    else:
        oc_raw, oc_err = oc_result

    grok_result = results.get("grok")
    if grok_result is None:
        prime_info = _fallback_prime_info()
        grok_raw, grok_err = None, "timeout"
    else:
        prime_info, grok_raw, grok_err = grok_result
        if not isinstance(prime_info, dict):
            prime_info = _fallback_prime_info()

    claude_result = results.get("claude")
    if claude_result is None:
        claude_raw, claude_err = None, "timeout"
    else:
        claude_raw, claude_err = claude_result

    now_dt = datetime.datetime.now(datetime.timezone.utc)
    now_str = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    errors = {}
    if agy_err:
        errors["agy"] = agy_err
    if oc_err:
        errors["opencode_go"] = oc_err
    if grok_err:
        errors["grok"] = grok_err

    agy_b = AgyProvider.parse(agy_raw)
    oc_b = OpencodeGoProvider.parse(oc_raw)
    grok_b = GrokProvider.parse(grok_raw)
    claude_b = ClaudeProvider.parse(claude_raw, now=now_dt) if claude_raw is not None else []
    claude_checked_at = ClaudeProvider.normalized_checked_at(claude_raw)

    if not oc_err and oc_raw is not None and len(oc_b) == 0:
        errors["opencode_go"] = "parse_error"
    if grok_err == "parse_error" or (not grok_err and grok_raw is not None and len(grok_b) == 0):
        errors["grok"] = "parse_error"

    claude_stale = False
    if claude_err:
        errors["claude"] = claude_err
    elif claude_raw is not None and ClaudeProvider.is_stale(claude_raw, now=now_dt):
        errors["claude"] = "stale"
        claude_stale = True

    def _cached_provider(provider_id: str) -> Optional[Dict[str, Any]]:
        if not isinstance(cached_snapshot, dict):
            return None
        providers = cached_snapshot.get("providers")
        if not isinstance(providers, list):
            return None
        for provider in providers:
            if isinstance(provider, dict) and provider.get("id") == provider_id:
                return provider
        return None

    def _cached_buckets(provider: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not isinstance(provider, dict):
            return []
        buckets = provider.get("buckets")
        if not isinstance(buckets, list):
            return []
        return [dict(bucket) for bucket in buckets if isinstance(bucket, dict)]

    stale_fallback_ids = set()
    if manual_refresh:
        for provider_id in ("agy", "opencode_go", "grok", "claude"):
            if errors.get(provider_id) not in _TIMEOUT_PROVIDER_ERRORS:
                continue
            cached_provider = _cached_provider(provider_id)
            cached_buckets = _cached_buckets(cached_provider)
            if not cached_buckets:
                continue
            stale_fallback_ids.add(provider_id)
            errors[provider_id] = "stale"
            if provider_id == "agy":
                agy_b = cached_buckets
            elif provider_id == "opencode_go":
                oc_b = cached_buckets
            elif provider_id == "grok":
                grok_b = cached_buckets
            elif provider_id == "claude":
                claude_b = cached_buckets
                if isinstance(cached_provider, dict) and cached_provider.get("sourceCheckedAt") is not None:
                    claude_checked_at = cached_provider.get("sourceCheckedAt")

    # Record fresh readings only (never stale Claude or stale timeout fallbacks).
    all_raw_buckets = []
    if "agy" not in stale_fallback_ids:
        all_raw_buckets += agy_b
    if "opencode_go" not in stale_fallback_ids:
        all_raw_buckets += oc_b
    if "grok" not in stale_fallback_ids:
        all_raw_buckets += grok_b
    if "claude" not in stale_fallback_ids and not claude_stale:
        all_raw_buckets += claude_b
    if storage and all_raw_buckets:
        storage.record_readings(all_raw_buckets, captured_at=now_str)

    snapshot = assemble_snapshot(
        agy_buckets=agy_b,
        opencode_buckets=oc_b,
        grok_buckets=grok_b,
        storage=storage,
        smart_prime_info=prime_info,
        host_name="collector",
        captured_at=now_str,
        errors=errors,
        claude_buckets=claude_b,
        claude_checked_at=claude_checked_at,
        pre_normalized_providers=stale_fallback_ids,
    )

    return snapshot
