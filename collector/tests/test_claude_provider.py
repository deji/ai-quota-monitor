"""Unit tests for the read-only ClaudeProvider backed by T3 Code's cache."""
import datetime
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from collector.providers import (
    CLAUDE_CACHE_STALE_SECONDS,
    ClaudeProvider,
    assemble_snapshot,
    collect_all_quotas,
)
from collector.storage import QuotaStorage


class TestClaudeProvider(unittest.TestCase):
    """Defensive parsing, fail-closed collection, staleness, and secret isolation."""

    def test_collect_file_missing_returns_cache_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_path = os.path.join(tmpdir, "does-not-exist.json")
            data, err = ClaudeProvider(cache_path=missing_path).collect()
            self.assertIsNone(data)
            self.assertEqual(err, "cache_missing")

    def test_collect_usage_limits_absent_returns_not_subscribed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_path = os.path.join(tmpdir, "claudeAgent.json")
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({"auth": {"accessToken": "tok-SYNTHETIC"}}, fh)
            data, err = ClaudeProvider(cache_path=cache_path).collect()
            self.assertIsNone(data)
            self.assertEqual(err, "not_subscribed")

            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({"usageLimits": None, "auth": {"accessToken": "tok-SYNTHETIC"}}, fh)
            data_null, err_null = ClaudeProvider(cache_path=cache_path).collect()
            self.assertIsNone(data_null)
            self.assertEqual(err_null, "not_subscribed")

    def test_collect_malformed_json_and_non_list_windows_return_format_changed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_path = os.path.join(tmpdir, "claudeAgent.json")
            with open(cache_path, "w", encoding="utf-8") as fh:
                fh.write("{not-valid-json tok-SYNTHETIC")
            data, err = ClaudeProvider(cache_path=cache_path).collect()
            self.assertIsNone(data)
            self.assertEqual(err, "format_changed")
            self.assertNotIn("tok-SYNTHETIC", err or "")

            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "auth": {"accessToken": "tok-SYNTHETIC"},
                        "usageLimits": {"checkedAt": "2026-01-01T00:00:00Z", "windows": {}},
                    },
                    fh,
                )
            data2, err2 = ClaudeProvider(cache_path=cache_path).collect()
            self.assertIsNone(data2)
            self.assertEqual(err2, "format_changed")
            self.assertNotIn("tok-SYNTHETIC", err2 or "")

    def test_collect_env_override_and_auth_secret_never_leaks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_path = os.path.join(tmpdir, "claudeAgent.json")
            payload = {
                "auth": {
                    "accessToken": "tok-SYNTHETIC",
                    "refreshToken": "tok-SYNTHETIC-refresh",
                    "account": {"email": "user@example.com"},
                },
                "extraSecret": "tok-SYNTHETIC-extra",
                "usageLimits": {
                    "checkedAt": "2026-01-01T00:00:00.000Z",
                    "auth": "tok-SYNTHETIC-nested",
                    "windows": [
                        {
                            "id": "five_hour",
                            "kind": "session",
                            "label": "Session",
                            "windowDurationMins": 300,
                            "usedPercent": 22,
                            "resetsAt": "2026-01-01T03:00:00.000Z",
                            "secretLeak": "tok-SYNTHETIC-window",
                        },
                        {
                            "id": "seven_day",
                            "kind": "weekly",
                            "label": "Weekly",
                            "windowDurationMins": 10080,
                            "usedPercent": 24,
                            "resetsAt": "2026-01-03T00:00:00.000Z",
                        },
                    ],
                },
            }
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)

            with patch.dict(os.environ, {"AQM_CLAUDE_T3_CACHE": cache_path}):
                collected, err = ClaudeProvider().collect()

            self.assertIsNone(err)
            self.assertIsNotNone(collected)
            self.assertNotIn("tok-SYNTHETIC", json.dumps(collected))

            now = datetime.datetime(2026, 1, 1, 0, 10, 0, tzinfo=datetime.timezone.utc)
            buckets = ClaudeProvider.parse(collected, now=now)
            snapshot = assemble_snapshot(
                agy_buckets=[],
                opencode_buckets=[],
                grok_buckets=[],
                captured_at="2026-01-01T00:10:00Z",
                claude_buckets=buckets,
                claude_checked_at=ClaudeProvider.normalized_checked_at(collected),
            )
            serialized = json.dumps(snapshot)
            self.assertNotIn("tok-SYNTHETIC", serialized)
            self.assertNotIn("user@example.com", serialized)

    def test_parse_one_window_absent_and_unknown_id_ignored(self):
        now = datetime.datetime(2026, 1, 1, 0, 10, 0, tzinfo=datetime.timezone.utc)
        usage_limits = {
            "checkedAt": "2026-01-01T00:00:00.000Z",
            "windows": [
                {
                    "id": "seven_day",
                    "kind": "weekly",
                    "label": "Weekly",
                    "windowDurationMins": 10080,
                    "usedPercent": 24,
                    "resetsAt": "2026-01-03T00:00:00.000Z",
                },
                {
                    "id": "opus_tier",
                    "kind": "model",
                    "label": "Opus",
                    "windowDurationMins": 10080,
                    "usedPercent": 90,
                    "resetsAt": "2026-01-03T00:00:00.000Z",
                },
            ],
        }
        buckets = ClaudeProvider.parse(usage_limits, now=now)
        self.assertEqual(len(buckets), 1)
        b = buckets[0]
        self.assertEqual(b["id"], "claude-weekly")
        self.assertEqual(b["group"], "Claude")
        self.assertEqual(b["label"], "Claude 7d")
        self.assertEqual(b["windowType"], "weekly")
        self.assertEqual(b["windowDurationHours"], 168.0)
        self.assertEqual(b["usedPercent"], 24.0)
        self.assertEqual(b["remainingPercent"], 76.0)
        self.assertEqual(b["resetsAt"], "2026-01-03T00:00:00Z")

    def test_parse_window_past_resets_at_shows_reset(self):
        now = datetime.datetime(2026, 1, 1, 4, 0, 0, tzinfo=datetime.timezone.utc)
        usage_limits = {
            "checkedAt": "2026-01-01T00:00:00.000Z",
            "windows": [
                {
                    "id": "five_hour",
                    "usedPercent": 88,
                    "resetsAt": "2026-01-01T03:00:00.000Z",
                },
                {
                    "id": "seven_day",
                    "usedPercent": 42,
                    "resetsAt": "2026-01-03T00:00:00.000Z",
                },
            ],
        }
        buckets = ClaudeProvider.parse(usage_limits, now=now)
        self.assertEqual(len(buckets), 2)
        b5 = next(b for b in buckets if b["id"] == "claude-5h")
        self.assertEqual(b5["usedPercent"], 0.0)
        self.assertEqual(b5["remainingPercent"], 100.0)
        self.assertIsNone(b5["resetsAt"])

        b7 = next(b for b in buckets if b["id"] == "claude-weekly")
        self.assertEqual(b7["usedPercent"], 42.0)
        self.assertEqual(b7["remainingPercent"], 58.0)
        self.assertEqual(b7["resetsAt"], "2026-01-03T00:00:00Z")

    def test_parse_clamps_percentages_and_skips_non_numeric(self):
        now = datetime.datetime(2026, 1, 1, 0, 10, 0, tzinfo=datetime.timezone.utc)
        usage_limits = {
            "checkedAt": "2026-01-01T00:00:00.000Z",
            "windows": [
                {
                    "id": "five_hour",
                    "usedPercent": 140.5,
                    "resetsAt": "2026-01-01T03:00:00.000Z",
                },
                {
                    "id": "seven_day",
                    "usedPercent": -12.0,
                    "resetsAt": "2026-01-03T00:00:00.000Z",
                },
            ],
        }
        buckets = ClaudeProvider.parse(usage_limits, now=now)
        b5 = next(b for b in buckets if b["id"] == "claude-5h")
        b7 = next(b for b in buckets if b["id"] == "claude-weekly")
        self.assertEqual(b5["usedPercent"], 100.0)
        self.assertEqual(b5["remainingPercent"], 0.0)
        self.assertEqual(b7["usedPercent"], 0.0)
        self.assertEqual(b7["remainingPercent"], 100.0)

        non_numeric = {
            "checkedAt": "2026-01-01T00:00:00.000Z",
            "windows": [
                {"id": "five_hour", "usedPercent": "n/a", "resetsAt": "2026-01-01T03:00:00.000Z"},
                {"id": "seven_day", "usedPercent": True, "resetsAt": "2026-01-03T00:00:00.000Z"},
            ],
        }
        self.assertEqual(ClaudeProvider.parse(non_numeric, now=now), [])

    def test_staleness_threshold_and_assemble_snapshot_keeps_buckets(self):
        checked = datetime.datetime(2026, 1, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)
        fresh_now = checked + datetime.timedelta(seconds=CLAUDE_CACHE_STALE_SECONDS)
        stale_now = checked + datetime.timedelta(seconds=CLAUDE_CACHE_STALE_SECONDS + 1)

        usage_limits = {
            "checkedAt": "2026-01-01T00:00:00.000Z",
            "windows": [
                {"id": "five_hour", "usedPercent": 22, "resetsAt": "2026-01-01T03:00:00.000Z"},
            ],
        }
        self.assertFalse(ClaudeProvider.is_stale(usage_limits, now=fresh_now))
        self.assertTrue(ClaudeProvider.is_stale(usage_limits, now=stale_now))
        self.assertTrue(ClaudeProvider.is_stale({"windows": []}, now=fresh_now))

        buckets = ClaudeProvider.parse(usage_limits, now=stale_now)
        snapshot = assemble_snapshot(
            agy_buckets=[],
            opencode_buckets=[],
            grok_buckets=[],
            captured_at="2026-01-01T00:31:00Z",
            errors={"claude": "stale"},
            claude_buckets=buckets,
            claude_checked_at=ClaudeProvider.normalized_checked_at(usage_limits),
        )

        self.assertEqual([r["role"] for r in snapshot["orcaRoles"]], ["PLANNER", "BUILDER", "REVIEWER"])
        claude_prov = next(p for p in snapshot["providers"] if p["id"] == "claude")
        self.assertEqual(claude_prov["displayName"], "Claude")
        self.assertEqual(claude_prov["subtitle"], "5h & Weekly (via T3 Code)")
        self.assertEqual(claude_prov["status"], "stale")
        self.assertEqual(claude_prov["sourceCheckedAt"], "2026-01-01T00:00:00Z")
        self.assertEqual([b["id"] for b in claude_prov["buckets"]], ["claude-5h"])

    @patch("collector.providers.evaluate_smart_prime", return_value={
        "policy": "active_hours_or_manual",
        "activeHoursStart": "08:00",
        "activeHoursEnd": "22:00",
        "grokTokenExpiresAt": None,
        "grokTokenRemainingSeconds": 0,
        "lastPrimedAt": None,
    })
    @patch("collector.providers.AgyProvider.collect", return_value=({}, None))
    @patch("collector.providers.OpencodeGoProvider.collect", return_value=({}, None))
    @patch("collector.providers.GrokProvider.collect", return_value=(None, "auth_missing"))
    def test_collect_all_quotas_records_fresh_only_and_emits_activity_deltas(
        self, _mock_grok, _mock_oc, _mock_agy, _mock_prime
    ):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_path = os.path.join(tmpdir, "claudeAgent.json")
            storage = QuotaStorage(db_path=":memory:")

            # First reading at t0: 10% used (fresh)
            t0 = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=10)
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "auth": {"accessToken": "tok-SYNTHETIC"},
                        "usageLimits": {
                            "checkedAt": t0.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "windows": [
                                {
                                    "id": "five_hour",
                                    "usedPercent": 10,
                                    "resetsAt": (t0 + datetime.timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                }
                            ],
                        },
                    },
                    fh,
                )

            storage.record_readings(
                [{"id": "claude-5h", "remainingPercent": 90.0, "usedPercent": 10.0, "windowDurationHours": 5.0}],
                captured_at=t0.strftime("%Y-%m-%dT%H:%M:%SZ"),
            )

            # Second reading now: 25% used (fresh)
            now_dt = datetime.datetime.now(datetime.timezone.utc)
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "auth": {"accessToken": "tok-SYNTHETIC"},
                        "usageLimits": {
                            "checkedAt": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "windows": [
                                {
                                    "id": "five_hour",
                                    "usedPercent": 25,
                                    "resetsAt": (now_dt + datetime.timedelta(hours=3, minutes=50)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                }
                            ],
                        },
                    },
                    fh,
                )

            snapshot_fresh = collect_all_quotas(storage=storage, claude_cache_path=cache_path)
            self.assertNotIn("tok-SYNTHETIC", json.dumps(snapshot_fresh))
            claude_p = next(p for p in snapshot_fresh["providers"] if p["id"] == "claude")
            self.assertEqual(claude_p["status"], "ok")
            self.assertEqual(len(claude_p["buckets"]), 1)
            self.assertEqual(claude_p["buckets"][0]["usedPercent"], 25.0)
            deltas_5h = [
                bin_item["deltas"].get("claude-5h", 0.0)
                for bin_item in snapshot_fresh["activity"]["window5h"]
            ]
            self.assertIn(15.0, deltas_5h)

            # Stale reading: status == 'stale', buckets kept, NOT recorded to storage
            stale_dt = now_dt - datetime.timedelta(minutes=45)
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "usageLimits": {
                            "checkedAt": stale_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "windows": [
                                {
                                    "id": "five_hour",
                                    "usedPercent": 77,
                                    "resetsAt": (now_dt + datetime.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                }
                            ],
                        }
                    },
                    fh,
                )

            before_count = len(storage.get_history(limit=100))
            snapshot_stale = collect_all_quotas(storage=storage, claude_cache_path=cache_path)
            after_count = len(storage.get_history(limit=100))
            self.assertEqual(before_count, after_count)
            claude_stale_p = next(p for p in snapshot_stale["providers"] if p["id"] == "claude")
            self.assertEqual(claude_stale_p["status"], "stale")
            self.assertEqual(claude_stale_p["buckets"][0]["usedPercent"], 77.0)


if __name__ == "__main__":
    unittest.main()
