"""Unit tests for AI Quota Collector providers, pace analytics, smart prime, crypto, and server."""
import datetime
import json
import os
import secrets
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

from collector.config import init_config, load_config
from collector.crypto_relay import decrypt_snapshot, encrypt_snapshot
from collector.pace import (
    calculate_burn_rate_per_hour,
    calculate_elapsed_percent,
    calculate_pace_delta,
    calculate_projected_remaining,
    determine_bucket_status,
    parse_iso_datetime,
)
from collector.providers import (
    AgyProvider,
    GrokProvider,
    OpencodeGoProvider,
    assemble_snapshot,
    normalize_bucket,
)
from collector.server import QuotaHTTPServer
from collector.smart_prime import _is_within_active_hours, evaluate_smart_prime
from collector.storage import QuotaStorage


class TestCollectorProviderParsers(unittest.TestCase):
    """Test defensive parsing across agy, opencode go, and grok providers."""

    def test_agy_parser(self):
        fixture = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.9869,
                                    "reset_time": "2026-11-08T06:29:51Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.9789,
                                    "reset_time": "2026-11-01T20:18:55Z",
                                },
                            ],
                        },
                        {
                            "name": "Gemini 4 Argon",
                            "buckets": [
                                {
                                    "id": "gemini-argon-wtu-weekly",
                                    "name": "Gemini 4 Argon Weekly Limit",
                                    "window": "weekly",
                                    "remaining_fraction": 0.35,
                                    "reset_time": "2026-11-01T19:39:25Z",
                                },
                            ],
                        },
                    ],
                },
            },
        }

        buckets = AgyProvider.parse(fixture)
        self.assertEqual(len(buckets), 3)

        argon = next(b for b in buckets if b["id"] == "gemini-argon-wtu-weekly")
        self.assertEqual(argon["group"], "Gemini 4 Argon")
        self.assertEqual(argon["label"], "Gemini 4 Argon Weekly")
        self.assertEqual(argon["windowType"], "weekly")
        self.assertEqual(argon["windowDurationHours"], 168.0)
        self.assertEqual(argon["remainingPercent"], 35.0)
        self.assertEqual(argon["usedPercent"], 65.0)
        self.assertEqual(argon["resetsAt"], "2026-11-01T19:39:25Z")

        gemini_5h = next(b for b in buckets if b["id"] == "gemini-5h")
        self.assertEqual(gemini_5h["windowDurationHours"], 5.0)
        self.assertEqual(gemini_5h["windowType"], "rolling")
        self.assertEqual(gemini_5h["remainingPercent"], 97.9)
        self.assertEqual(gemini_5h["usedPercent"], 2.1)

    def test_agy_3p_pools_are_labelled_agy_3p_not_claude(self):
        """Issue #26: AGY's third-party pools must never read as the Claude provider."""
        fixture = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-5h", "name": "Five Hour", "window": "5h",
                                 "remaining_fraction": 1.0, "reset_time": "2026-11-01T20:18:55Z"},
                                {"id": "3p-weekly", "name": "Weekly", "window": "weekly",
                                 "remaining_fraction": 0.4, "reset_time": "2026-11-08T06:29:51Z"},
                            ],
                        }
                    ]
                },
            },
        }
        buckets = {b["id"]: b for b in AgyProvider.parse(fixture)}
        self.assertEqual(buckets["3p-5h"]["label"], "AGY 3P 5-Hour")
        self.assertEqual(buckets["3p-weekly"]["label"], "AGY 3P Weekly")
        for bucket in buckets.values():
            self.assertEqual(bucket["group"], "AGY 3P")
            self.assertNotIn("Claude", bucket["label"])
            self.assertNotIn("Claude", bucket["group"])

    def test_agy_parser_skips_missing_remaining_fraction(self):
        """Low 10: verify buckets with missing or None remaining_fraction are skipped."""
        fixture = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    # missing remaining_fraction
                                    "reset_time": "2026-11-08T06:29:51Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": None,
                                    "reset_time": "2026-11-01T20:18:55Z",
                                },
                                {
                                    "id": "gemini-valid",
                                    "name": "Valid Bucket",
                                    "window": "weekly",
                                    "remaining_fraction": 0.85,
                                    "reset_time": "2026-11-08T06:29:51Z",
                                },
                            ],
                        },
                    ],
                },
            },
        }
        buckets = AgyProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(buckets[0]["id"], "gemini-valid")
        self.assertEqual(buckets[0]["remainingPercent"], 85.0)

    def test_opencode_parser_standard(self):
        fixture = {
            "usage": {
                "rolling": {"status": "ok", "percent": 0, "resetsAt": "2026-11-01T21:27:47.468Z"},
                "weekly": {"status": "ok", "percent": 2, "resetsAt": "2026-11-02T00:00:00.000Z"},
                "monthly": {"status": "ok", "percent": 1, "resetsAt": "2026-11-29T08:26:02.000Z"},
            }
        }

        buckets = OpencodeGoProvider.parse(fixture)
        self.assertEqual(len(buckets), 3)

        weekly = next(b for b in buckets if b["id"] == "opencode-weekly")
        self.assertEqual(weekly["group"], "OpenCode Go")
        self.assertEqual(weekly["label"], "Weekly Pool")
        self.assertEqual(weekly["usedPercent"], 2.0)
        self.assertEqual(weekly["remainingPercent"], 98.0)
        self.assertEqual(weekly["windowDurationHours"], 168.0)
        self.assertEqual(weekly["resetsAt"], "2026-11-02T00:00:00.000Z")

        rolling = next(b for b in buckets if b["id"] == "opencode-rolling")
        self.assertEqual(rolling["label"], "5-Hour Rolling")
        self.assertEqual(rolling["windowType"], "rolling")

        monthly = next(b for b in buckets if b["id"] == "opencode-monthly")
        self.assertEqual(monthly["label"], "Monthly Pool")

    def test_opencode_parser_double_nested(self):
        """Verify handling of nested usage.usage response."""
        fixture = {
            "usage": {
                "usage": {
                    "rolling": {"status": "ok", "percent": 5, "resetsAt": "2026-11-01T21:27:47.468Z"},
                    "weekly": {"status": "ok", "percent": 10, "resetsAt": "2026-11-02T00:00:00.000Z"},
                    "monthly": {"status": "ok", "percent": 4, "resetsAt": "2026-11-29T08:26:02.000Z"},
                }
            }
        }

        buckets = OpencodeGoProvider.parse(fixture)
        self.assertEqual(len(buckets), 3)
        rolling = next(b for b in buckets if b["id"] == "opencode-rolling")
        self.assertEqual(rolling["usedPercent"], 5.0)
        self.assertEqual(rolling["remainingPercent"], 95.0)

    def test_grok_parser_standard(self):
        fixture = {
            "config": {
                "currentPeriod": {
                    "type": "USAGE_PERIOD_TYPE_WEEKLY",
                    "start": "2026-10-29T16:45:10.524836+00:00",
                    "end": "2026-11-05T16:45:10.524836+00:00",
                },
                "creditUsagePercent": 3.0,
                "onDemandCap": {"val": 0},
                "onDemandUsed": {"val": 0},
                "productUsage": [{"product": "GrokBuild", "usagePercent": 3.0}],
                "isUnifiedBillingUser": True,
                "prepaidBalance": {"val": 0},
                "topUpMethod": "TOP_UP_METHOD_SAVED_PAYMENT_METHOD",
                "billingPeriodStart": "2026-10-29T16:45:10.524836+00:00",
                "billingPeriodEnd": "2026-11-05T16:45:10.524836+00:00",
            }
        }

        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        grok = buckets[0]
        self.assertEqual(grok["id"], "grok-weekly-credits")
        self.assertEqual(grok["group"], "Grok Unified")
        self.assertEqual(grok["label"], "Grok Weekly Credits")
        self.assertEqual(grok["windowType"], "weekly")
        self.assertEqual(grok["windowDurationHours"], 168.0)
        self.assertEqual(grok["usedPercent"], 3.0)
        self.assertEqual(grok["remainingPercent"], 97.0)
        self.assertEqual(grok["resetsAt"], "2026-11-05T16:45:10.524836+00:00")
        self.assertEqual(
            grok["productBreakdown"],
            [{"product": "GrokBuild", "label": "Grok Build", "usagePercent": 3.0}],
        )

    def test_grok_parser_single_unified_bucket_never_emits_bot_bucket(self):
        """COL-P6: unified billing shares ONE weekly pool, never a separate bot bucket."""
        fixture = {
            "config": {
                "creditUsagePercent": 55.0,
                "productUsage": [
                    {"product": "GrokBot", "usagePercent": 49.0},
                    {"product": "GrokBuild", "usagePercent": 3.0},
                ],
                "isUnifiedBillingUser": True,
                "currentPeriod": {"end": "2026-04-20T00:00:00Z"},
            }
        }

        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(buckets[0]["id"], "grok-weekly-credits")
        self.assertEqual(buckets[0]["usedPercent"], 55.0)
        self.assertNotIn("grok-bot-weekly", [b["id"] for b in buckets])

    def test_grok_parser_multi_product_breakdown(self):
        """Every product in productUsage[] contributes to the single unified pool."""
        fixture = {
            "config": {
                "creditUsagePercent": 57.0,
                "productUsage": [
                    {"product": "GrokBot", "usagePercent": 49.0},
                    {"product": "GrokImagine", "usagePercent": {"val": 3.0}},
                    {"product": "GrokBuild", "usagePercent": 3.0},
                    {"product": "Cursor", "usagePercent": 2.0},
                ],
                "billingPeriodEnd": "2026-04-20T00:00:00Z",
            }
        }

        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        grok = buckets[0]
        self.assertEqual(grok["usedPercent"], 57.0)
        self.assertEqual(grok["remainingPercent"], 43.0)
        self.assertEqual(
            grok["productBreakdown"],
            [
                {"product": "GrokBot", "label": "Grok Bot", "usagePercent": 49.0},
                {"product": "GrokBuild", "label": "Grok Build", "usagePercent": 3.0},
                {"product": "GrokImagine", "label": "Grok Imagine", "usagePercent": 3.0},
                {"product": "Cursor", "label": "Cursor", "usagePercent": 2.0},
            ],
        )

    def test_grok_parser_humanizes_unknown_products(self):
        fixture = {
            "config": {
                "creditUsagePercent": 4.0,
                "productUsage": [
                    {"product": "GrokCodeBeta", "usagePercent": 4.0},
                ],
            }
        }

        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(
            buckets[0]["productBreakdown"],
            [{"product": "GrokCodeBeta", "label": "Grok Code Beta", "usagePercent": 4.0}],
        )

    def test_grok_parser_missing_credit_usage_sums_products(self):
        """Without creditUsagePercent, the pool total is the clamped product sum."""
        fixture = {
            "config": {
                "productUsage": [
                    {"product": "GrokBuild", "usagePercent": 7.5},
                    {"product": "Cursor", "usagePercent": 2.5},
                ],
                "billingPeriodEnd": "2026-04-20T00:00:00Z",
            }
        }

        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(buckets[0]["id"], "grok-weekly-credits")
        self.assertEqual(buckets[0]["usedPercent"], 10.0)
        self.assertEqual(buckets[0]["remainingPercent"], 90.0)

    def test_grok_parser_clamps_product_sum_to_100(self):
        fixture = {
            "config": {
                "creditUsagePercent": None,
                "productUsage": [
                    {"product": "GrokBuild", "usagePercent": 80.0},
                    {"product": "GrokBot", "usagePercent": 40.0},
                ],
            }
        }

        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(buckets[0]["usedPercent"], 100.0)
        self.assertEqual(buckets[0]["remainingPercent"], 0.0)

    def test_grok_parser_duplicate_products_aggregate(self):
        fixture = {
            "config": {
                "creditUsagePercent": None,
                "productUsage": [
                    {"product": "grok-build", "usagePercent": 2.0},
                    {"product": "GrokBuild", "usagePercent": 3.0},
                    {"product": "GROK_BOT", "usagePercent": 4.0},
                ],
            }
        }

        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(buckets[0]["usedPercent"], 9.0)
        self.assertEqual(
            buckets[0]["productBreakdown"],
            [
                {"product": "grok-build", "label": "Grok Build", "usagePercent": 5.0},
                {"product": "GROK_BOT", "label": "Grok Bot", "usagePercent": 4.0},
            ],
        )

    def test_grok_parser_clamps_individual_product_usage(self):
        fixture = {
            "config": {
                "creditUsagePercent": -5.0,
                "productUsage": [
                    {"product": "GrokBuild", "usagePercent": 150.0},
                    {"product": "Cursor", "usagePercent": -20.0},
                ],
            }
        }

        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(buckets[0]["usedPercent"], 0.0)
        self.assertEqual(
            buckets[0]["productBreakdown"],
            [
                {"product": "GrokBuild", "label": "Grok Build", "usagePercent": 100.0},
                {"product": "Cursor", "label": "Cursor", "usagePercent": 0.0},
            ],
        )

    def test_grok_parser_legacy_bot_field_fallback(self):
        """Legacy top-level Grok Bot usage still yields the unified bucket."""
        fixture = {
            "config": {
                "productUsage": [
                    {"product": "", "usagePercent": 25.0},
                    {"product": "Unknown", "usagePercent": "n/a"},
                ],
                "grokBotUsagePercent": 25.0,
                "billingPeriodEnd": "2026-04-20T00:00:00Z",
            }
        }

        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(buckets[0]["id"], "grok-weekly-credits")
        self.assertEqual(buckets[0]["usedPercent"], 25.0)
        self.assertEqual(buckets[0]["remainingPercent"], 75.0)
        self.assertNotIn("productBreakdown", buckets[0])

    def test_grok_parser_fallback_and_bare_numbers(self):
        """Test productUsage fallback and bare numbers."""
        fixture = {
            "billing": {
                "config": {
                    "currentPeriod": {"end": "2026-11-05T16:45:10Z"},
                    "onDemandCap": 0,
                    "productUsage": [{"product": "GrokBuild", "usagePercent": 7.5}],
                }
            }
        }

        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        grok = buckets[0]
        self.assertEqual(grok["usedPercent"], 7.5)
        self.assertEqual(grok["remainingPercent"], 92.5)

    def test_grok_parser_no_numeric_usage_returns_empty(self):
        """If HTTP 200 body has no numeric usage, return empty buckets list."""
        fixture = {
            "config": {
                "currentPeriod": {"end": "2026-11-05T16:45:10Z"},
                "creditUsagePercent": None,
                "productUsage": [
                    {"product": "", "usagePercent": 50.0},
                    {"product": "Unknown", "usagePercent": "not-a-number"},
                    {"product": "Cursor", "usagePercent": None},
                ],
            }
        }
        buckets = GrokProvider.parse(fixture)
        self.assertEqual(buckets, [])

    def test_normalize_bucket_preserves_product_breakdown(self):
        normalized = normalize_bucket(
            {
                "id": "grok-weekly-credits",
                "group": "Grok Unified",
                "label": "Grok Weekly Credits",
                "windowType": "weekly",
                "windowDurationHours": 168.0,
                "remainingPercent": 45.0,
                "usedPercent": 55.0,
                "productBreakdown": [
                    {"product": "GrokBot", "label": "Grok Bot", "usagePercent": 49.0},
                    {"product": "Cursor", "label": "Cursor", "usagePercent": 2.0},
                ],
            },
            captured_at="2026-11-01T16:27:47Z",
        )

        self.assertEqual(
            normalized["productBreakdown"],
            [
                {"product": "GrokBot", "label": "Grok Bot", "usagePercent": 49.0},
                {"product": "Cursor", "label": "Cursor", "usagePercent": 2.0},
            ],
        )

    def test_normalize_bucket_omits_empty_product_breakdown(self):
        normalized = normalize_bucket(
            {
                "id": "gemini-5h",
                "group": "Gemini Models",
                "label": "Gemini 5-Hour",
                "windowType": "rolling",
                "windowDurationHours": 5.0,
                "remainingPercent": 99.0,
                "usedPercent": 1.0,
                "productBreakdown": [],
            },
            captured_at="2026-11-01T16:27:47Z",
        )

        self.assertNotIn("productBreakdown", normalized)

    def test_assemble_snapshot_grok_unified_branding(self):
        grok_buckets = GrokProvider.parse(
            {
                "config": {
                    "creditUsagePercent": 55.0,
                    "productUsage": [
                        {"product": "GrokBot", "usagePercent": 49.0},
                        {"product": "GrokBuild", "usagePercent": 3.0},
                        {"product": "Cursor", "usagePercent": 3.0},
                    ],
                }
            }
        )

        snapshot = assemble_snapshot(
            agy_buckets=[],
            opencode_buckets=[],
            grok_buckets=grok_buckets,
            captured_at="2026-11-01T16:27:47Z",
        )

        grok = next(p for p in snapshot["providers"] if p["id"] == "grok")
        self.assertEqual(grok["displayName"], "Grok")
        self.assertEqual(grok["subtitle"], "Build, Bot & Cursor Weekly")
        self.assertEqual([b["id"] for b in grok["buckets"]], ["grok-weekly-credits"])
        self.assertEqual(grok["buckets"][0]["group"], "Grok Unified")
        self.assertEqual(len(grok["buckets"][0]["productBreakdown"]), 3)

        reviewer = next(r for r in snapshot["orcaRoles"] if r["role"] == "REVIEWER")
        self.assertEqual(reviewer["label"], "Grok Unified")
        self.assertEqual(reviewer["primaryBucketId"], "grok-weekly-credits")
        self.assertEqual(reviewer["remainingPercent"], 45.0)
        self.assertIs(snapshot["smartPrime"]["signInRequired"], False)

    @patch("urllib.request.urlopen")
    def test_grok_collect_parse_error_on_200_without_numeric_usage(self, mock_urlopen):
        """GrokProvider.collect returns (None, 'parse_error') if HTTP 200 response body has no numeric usage."""
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.code = 200
        mock_response.read.return_value = json.dumps({"config": {"creditUsagePercent": None}}).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_response

        prov = GrokProvider()
        with patch("collector.providers.load_grok_auth", return_value={"key": "test-key"}):
            data, err = prov.collect()
            self.assertIsNone(data)
            self.assertEqual(err, "parse_error")

    def test_grok_collect_missing_auth_returns_sign_in_required(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = os.path.join(tmpdir, "missing-auth.json")
            data, err = GrokProvider(auth_path=missing).collect()
        self.assertIsNone(data)
        self.assertEqual(err, "sign_in_required")

    @patch("collector.providers.AgyProvider.collect", return_value=({}, None))
    @patch("collector.providers.OpencodeGoProvider.collect", return_value=({}, None))
    @patch("collector.providers.GrokProvider.collect", return_value=(None, "parse_error"))
    def test_collect_all_quotas_sets_parse_error_status(self, mock_grok, mock_oc, mock_agy):
        """collect_all_quotas sets status = 'parse_error' when grok_err == 'parse_error'."""
        from collector.providers import collect_all_quotas
        snapshot = collect_all_quotas()
        grok_p = next(p for p in snapshot["providers"] if p["id"] == "grok")
        self.assertEqual(grok_p["status"], "parse_error")
        reviewer_role = next(r for r in snapshot["orcaRoles"] if r["role"] == "REVIEWER")
        self.assertEqual(reviewer_role["status"], "parse_error")


class TestPaceMath(unittest.TestCase):
    """Test pace math against verified numbers in docs/providers.md."""

    def test_verified_pace_example(self):
        captured_dt = parse_iso_datetime("2026-11-01T16:27:47Z")
        resets_dt = parse_iso_datetime("2026-11-01T19:39:25Z")
        window_hours = 168.0

        elapsed_pct = calculate_elapsed_percent(captured_dt, resets_dt, window_hours)
        self.assertEqual(elapsed_pct, 98.1)

        pace_delta = calculate_pace_delta(65.0, elapsed_pct)
        self.assertEqual(pace_delta, -33.1)

        elapsed_sec = (window_hours * 3600.0) - (resets_dt - captured_dt).total_seconds()
        elapsed_hours = elapsed_sec / 3600.0
        burn_rate = calculate_burn_rate_per_hour(65.0, elapsed_hours)
        self.assertEqual(burn_rate, 0.39)

        hours_to_reset = (resets_dt - captured_dt).total_seconds() / 3600.0
        projected = calculate_projected_remaining(35.0, burn_rate, hours_to_reset)
        self.assertEqual(projected, 33.8)

        status = determine_bucket_status(35.0, pace_delta, projected)
        self.assertEqual(status, "healthy")

    def test_pace_warning_and_critical(self):
        status_warn = determine_bucket_status(20.0, 30.0, 10.0)
        self.assertEqual(status_warn, "warning")

        status_crit = determine_bucket_status(8.0, 0.0, 5.0)
        self.assertEqual(status_crit, "critical")


class TestSmartPrimeLogic(unittest.TestCase):
    """Test Grok Smart Prime window and token expiry logic with timezone independence."""

    def test_prime_near_expiry_inside_active_hours(self):
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 14, 0, 0, tzinfo=tz_utc)
        auth = {"expires_at": "2026-11-01T14:10:00Z", "key": "dummy"}
        res = evaluate_smart_prime(
            auth_data=auth,
            active_hours_start="08:00",
            active_hours_end="22:00",
            now=now_dt,
            tz=tz_utc,
            grok_bin="/bin/echo",
        )
        self.assertEqual(res["grokTokenRemainingSeconds"], 600)
        self.assertTrue(res["primed"])

    def test_prime_near_expiry_outside_active_hours(self):
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 3, 0, 0, tzinfo=tz_utc)
        auth = {"expires_at": "2026-11-01T03:10:00Z", "key": "dummy"}
        res = evaluate_smart_prime(
            auth_data=auth,
            active_hours_start="08:00",
            active_hours_end="22:00",
            now=now_dt,
            tz=tz_utc,
            grok_bin="/bin/echo",
        )
        self.assertEqual(res["grokTokenRemainingSeconds"], 600)
        self.assertFalse(res["primed"])
        self.assertEqual(res["reason"], "near_expiry_outside_active_hours")

    def test_prime_manual_refresh_outside_active_hours(self):
        """Medium 2: manual_refresh=True primes when 0 < remaining_seconds < 900 regardless of active_hours."""
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 3, 0, 0, tzinfo=tz_utc)
        auth = {"expires_at": "2026-11-01T03:10:00Z", "key": "dummy"}
        res = evaluate_smart_prime(
            auth_data=auth,
            active_hours_start="08:00",
            active_hours_end="22:00",
            manual_refresh=True,
            now=now_dt,
            tz=tz_utc,
            grok_bin="/bin/echo",
        )
        self.assertEqual(res["grokTokenRemainingSeconds"], 600)
        self.assertTrue(res["primed"])

    def test_prime_forced_outside_active_hours(self):
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 3, 0, 0, tzinfo=tz_utc)
        auth = {"expires_at": "2026-11-01T18:00:00Z", "key": "dummy"}
        res = evaluate_smart_prime(
            auth_data=auth,
            active_hours_start="08:00",
            active_hours_end="22:00",
            force=True,
            now=now_dt,
            tz=tz_utc,
            grok_bin="/bin/echo",
        )
        self.assertTrue(res["primed"])

    def test_prime_malformed_active_hours_fails_closed(self):
        """Low 11: Fail closed (return False) if active_hours string is malformed."""
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 12, 0, 0, tzinfo=tz_utc)
        self.assertFalse(_is_within_active_hours(now_dt, "invalid", "22:00"))
        self.assertFalse(_is_within_active_hours(now_dt, "08:00", "not_a_time"))
        self.assertFalse(_is_within_active_hours(now_dt, "25:00", "22:00"))

    def test_prime_expired_or_healthy_not_near_expiry(self):
        """Unified Smart Prime: Expired (remaining <= 0) tokens inside active hours prime; healthy tokens do not."""
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 14, 0, 0, tzinfo=tz_utc)
        # Expired token (remaining <= 0) inside active hours: must be primed!
        auth_expired = {"expires_at": "2026-11-01T13:50:00Z", "key": "dummy"}
        res_expired_inside = evaluate_smart_prime(
            auth_data=auth_expired,
            now=now_dt,
            tz=tz_utc,
            grok_bin="/bin/echo",
        )
        self.assertTrue(res_expired_inside["primed"])
        self.assertEqual(res_expired_inside["reason"], "primed_successfully")

        # Expired token outside active hours (03:00): not primed
        night_dt = datetime.datetime(2026, 11, 1, 3, 0, 0, tzinfo=tz_utc)
        auth_expired_night = {"expires_at": "2026-11-01T02:50:00Z", "key": "dummy"}
        res_expired_outside = evaluate_smart_prime(
            auth_data=auth_expired_night,
            now=night_dt,
            tz=tz_utc,
            grok_bin="/bin/echo",
        )
        self.assertFalse(res_expired_outside["primed"])
        self.assertEqual(res_expired_outside["reason"], "token_expired_outside_active_hours")

        # Healthy token (remaining >= 900): not primed
        auth_healthy = {"expires_at": "2026-11-01T15:00:00Z", "key": "dummy"}
        res_healthy = evaluate_smart_prime(
            auth_data=auth_healthy,
            now=now_dt,
            tz=tz_utc,
            grok_bin="/bin/echo",
        )
        self.assertFalse(res_healthy["primed"])
        self.assertEqual(res_healthy["reason"], "token_healthy")
        self.assertFalse(res_healthy["signInRequired"])

    def _write_stub_grok(self, tmpdir, stderr_text, exit_code):
        path = os.path.join(tmpdir, "grok-stub")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/bin/sh\n"
                f"echo '{stderr_text}' >&2\n"
                f"exit {exit_code}\n"
            )
        os.chmod(path, 0o755)
        return path

    def test_missing_auth_reports_signed_out_without_subprocess(self):
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 14, 0, 0, tzinfo=tz_utc)
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = os.path.join(tmpdir, "missing-auth.json")
            with patch("collector.smart_prime.subprocess.run") as mock_run:
                res = evaluate_smart_prime(
                    auth_path=missing,
                    force=True,
                    now=now_dt,
                    tz=tz_utc,
                )
                mock_run.assert_not_called()
        self.assertEqual(res["reason"], "signed_out")
        self.assertTrue(res["signInRequired"])
        self.assertFalse(res["primed"])

    def test_forced_prime_signed_out_stderr_maps_to_signed_out(self):
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 3, 0, 0, tzinfo=tz_utc)
        auth = {"expires_at": "2026-11-01T03:10:00Z", "key": "dummy"}
        with tempfile.TemporaryDirectory() as tmpdir:
            stub = self._write_stub_grok(tmpdir, "Error: Not signed in.", 1)
            res = evaluate_smart_prime(
                auth_data=auth,
                force=True,
                now=now_dt,
                tz=tz_utc,
                grok_bin=stub,
            )
        self.assertEqual(res["reason"], "signed_out")
        self.assertTrue(res["signInRequired"])
        self.assertFalse(res["primed"])
        self.assertNotIn("Not signed in", json.dumps(res))

    def test_forced_prime_other_nonzero_exit_is_not_signed_out(self):
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 3, 0, 0, tzinfo=tz_utc)
        auth = {"expires_at": "2026-11-01T03:10:00Z", "key": "dummy"}
        with tempfile.TemporaryDirectory() as tmpdir:
            stub = self._write_stub_grok(tmpdir, "some other failure", 2)
            res = evaluate_smart_prime(
                auth_data=auth,
                force=True,
                now=now_dt,
                tz=tz_utc,
                grok_bin=stub,
            )
        self.assertEqual(res["reason"], "prime_subprocess_failed_exit_2")
        self.assertFalse(res["signInRequired"])
        self.assertFalse(res["primed"])
        self.assertNotIn("some other failure", json.dumps(res))


class TestCryptoRelay(unittest.TestCase):
    """Test AES-256-GCM encryption, decryption, and tamper detection."""

    def setUp(self):
        self.key_hex = secrets.token_hex(32)

    def test_encrypt_decrypt_round_trip(self):
        msg = json.dumps({"schemaVersion": 1, "test": "secret_quota_data"}).encode("utf-8")
        envelope = encrypt_snapshot(msg, self.key_hex, captured_at="2026-11-01T16:00:00Z")

        self.assertEqual(envelope["v"], 1)
        self.assertEqual(envelope["alg"], "AES-256-GCM")
        self.assertIn("nonce", envelope)
        self.assertIn("ciphertext", envelope)
        self.assertIn("tag", envelope)
        self.assertEqual(envelope["capturedAt"], "2026-11-01T16:00:00Z")

        decrypted = decrypt_snapshot(envelope, self.key_hex)
        self.assertEqual(decrypted, msg)

    def test_tamper_detection(self):
        msg = b"Authentic payload"
        envelope = encrypt_snapshot(msg, self.key_hex)

        import base64
        raw_ct = bytearray(base64.b64decode(envelope["ciphertext"]))
        raw_ct[0] ^= 1
        envelope["ciphertext"] = base64.b64encode(raw_ct).decode("ascii")

        with self.assertRaises(ValueError):
            decrypt_snapshot(envelope, self.key_hex)

    def test_deterministic_cross_language_golden_vector(self):
        """Cross-language golden test vector verified byte-for-byte in Python and Kotlin."""
        key_hex = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
        nonce = bytes.fromhex("a0a1a2a3a4a5a6a7a8a9aaab")
        payload = b'{"schemaVersion":1,"capturedAt":"2026-11-01T16:27:47Z","host":"collector","status":"healthy"}'
        envelope = encrypt_snapshot(payload, key_hex, captured_at="2026-11-01T16:27:47Z", nonce=nonce)

        self.assertEqual(envelope["v"], 1)
        self.assertEqual(envelope["alg"], "AES-256-GCM")
        self.assertEqual(envelope["nonce"], "oKGio6Slpqeoqaqr")
        self.assertEqual(
            envelope["ciphertext"],
            "nToPTi2ub940APWgbhWu/EqddTLx1jIY6XxD4j7fVzvwRHfNmQ9iDHKsNZw4TLnLcCFyfzjyNlwpMXgqhkqn09vQ6QpT0YuS1s7da/uvuM++KZGGraT4FpodR7jM",
        )
        self.assertEqual(envelope["tag"], "Dj/3Kj4fHyzmMwdjW4rKGQ==")
        self.assertEqual(envelope["capturedAt"], "2026-11-01T16:27:47Z")

        # Decrypt envelope with Python
        decrypted = decrypt_snapshot(envelope, key_hex)
        self.assertEqual(decrypted, payload)

        # Legacy alias test: 'iv' instead of 'nonce'
        envelope_iv = dict(envelope)
        envelope_iv["iv"] = envelope_iv.pop("nonce")
        decrypted_iv = decrypt_snapshot(envelope_iv, key_hex)
        self.assertEqual(decrypted_iv, payload)

    def test_captured_at_mismatch_fails(self):
        key_hex = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
        nonce = bytes.fromhex("a0a1a2a3a4a5a6a7a8a9aaab")
        payload = b'{"schemaVersion":1,"capturedAt":"2026-11-01T16:27:47Z","host":"collector","status":"healthy"}'
        envelope = encrypt_snapshot(payload, key_hex, captured_at="2026-11-01T16:27:47Z", nonce=nonce)
        envelope["capturedAt"] = "2026-11-01T19:00:00Z"
        with self.assertRaises(ValueError):
            decrypt_snapshot(envelope, key_hex)


class TestStorage(unittest.TestCase):
    """Test SQLite storage insertion, permissions, and rolling pace queries."""

    def test_storage_recording_and_history(self):
        storage = QuotaStorage(db_path=":memory:")

        readings_t0 = [
            {"id": "gemini-5h", "remainingPercent": 100.0, "usedPercent": 0.0, "windowDurationHours": 5.0},
            {"id": "opencode-rolling", "remainingPercent": 98.0, "usedPercent": 2.0, "windowDurationHours": 5.0},
        ]
        storage.record_readings(readings_t0, captured_at="2026-11-01T15:00:00Z")

        readings_t1 = [
            {"id": "gemini-5h", "remainingPercent": 90.0, "usedPercent": 10.0, "windowDurationHours": 5.0},
            {"id": "opencode-rolling", "remainingPercent": 95.0, "usedPercent": 5.0, "windowDurationHours": 5.0},
        ]
        storage.record_readings(readings_t1, captured_at="2026-11-01T16:00:00Z")

        history = storage.get_history()
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["capturedAt"], "2026-11-01T15:00:00Z")
        self.assertEqual(history[0]["bucketRemaining"]["gemini-5h"], 100.0)
        self.assertEqual(history[1]["capturedAt"], "2026-11-01T16:00:00Z")
        self.assertEqual(history[1]["bucketRemaining"]["gemini-5h"], 90.0)

        # Burn rate between 15:00 and 16:00 (1h diff, 10% delta)
        burn_rate, _ = storage.get_burn_rate_and_projection(
            bucket_id="gemini-5h",
            current_used=10.0,
            current_remaining=90.0,
            captured_at_str="2026-11-01T16:00:00Z",
            window_hours=5.0,
        )
        self.assertEqual(burn_rate, 10.0)

    def test_storage_chmod_0600(self):
        """Low 9: verify chmod 0o600 on SQLite DB file upon creation."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test_perms.db")
            _storage = QuotaStorage(db_path=db_path)
            self.assertTrue(os.path.exists(db_path))
            st = os.stat(db_path)
            self.assertEqual(oct(st.st_mode & 0o777), oct(0o600))

    def test_activity_summary_window_bin_counts(self):
        """get_activity_summary emits the four fixed activity windows."""
        storage = QuotaStorage(db_path=":memory:")
        summary = storage.get_activity_summary(now_iso="2026-11-18T12:00:00Z")

        self.assertEqual(20, len(summary["window5h"]))
        self.assertEqual(24, len(summary["window24h"]))
        self.assertEqual(28, len(summary["window7d"]))
        self.assertEqual(35, len(summary["window30d"]))
        for name in ("window5h", "window24h", "window7d", "window30d"):
            for bucket in summary[name]:
                self.assertEqual({"startAt", "endAt", "deltas", "wallHits", "resets"}, set(bucket))
                self.assertEqual({}, bucket["deltas"])

    def test_activity_summary_empty_db_is_honest(self):
        """An empty database returns bins with no fabricated deltas or flags."""
        storage = QuotaStorage(db_path=":memory:")
        summary = storage.get_activity_summary(now_iso="2026-11-17T00:00:00Z")

        for name in ("window5h", "window24h", "window7d", "window30d"):
            for bucket in summary[name]:
                self.assertEqual({}, bucket["deltas"])
                self.assertEqual([], bucket["wallHits"])
                self.assertEqual([], bucket["resets"])

    def test_activity_summary_positive_deltas_resets_and_wall_hits(self):
        """Deltas, resets (value drop or reset-time jump), and wall hits land in the right bins."""
        storage = QuotaStorage(db_path=":memory:")
        reset_at = "2026-11-18T18:00:00Z"
        readings = [
            ("2026-11-18T09:00:00Z", 90.0, 10.0, reset_at),
            ("2026-11-18T10:00:00Z", 70.0, 30.0, reset_at),
            ("2026-11-18T10:30:00Z", 95.0, 5.0, "2026-11-18T20:00:00Z"),
            ("2026-11-18T11:00:00Z", 5.0, 95.0, "2026-11-18T20:00:00Z"),
            ("2026-11-18T11:05:00Z", 97.0, 3.0, "2026-11-18T22:00:00Z"),
            ("2026-11-18T11:20:00Z", 97.0, 3.0, "2026-11-18T22:00:00Z"),
        ]
        for captured_at, remaining, used, resets_at in readings:
            storage.record_readings(
                [{
                    "id": "gemini-5h",
                    "remainingPercent": remaining,
                    "usedPercent": used,
                    "windowDurationHours": 5.0,
                    "resetsAt": resets_at,
                }],
                captured_at=captured_at,
            )

        summary = storage.get_activity_summary(now_iso="2026-11-18T12:00:00Z")
        window5h = summary["window5h"]

        # 09:00 is bin 8, 10:00 is bin 12, 10:30 is bin 14, 11:00/11:05/11:20 are bin 16.
        self.assertEqual(20.0, window5h[12]["deltas"]["gemini-5h"])
        self.assertEqual([], window5h[12]["resets"])
        # Reset-time jump (+2h) and value drop are both detected.
        self.assertIn("gemini-5h", window5h[14]["resets"])
        self.assertEqual(90.0, window5h[16]["deltas"]["gemini-5h"])
        self.assertEqual(["gemini-5h"], window5h[16]["wallHits"])
        self.assertEqual(["gemini-5h"], window5h[16]["resets"])
        # A repeated reading produces no zero delta and no extra flags.
        self.assertNotIn("gemini-5h", window5h[17]["deltas"])

        # The daily window aligns Monday..Sunday and still records the burst.
        self.assertEqual(35, len(summary["window30d"]))
        daily = summary["window30d"]
        self.assertEqual(110.0, daily[30]["deltas"]["gemini-5h"])

    def test_activity_summary_includes_reading_at_exact_now_iso(self):
        """A live reading stamped at exact now_iso lands in the final bin of 5h, 24h, 7d, and 30d."""
        storage = QuotaStorage(db_path=":memory:")
        reset_at = "2026-11-18T18:00:00Z"
        for captured_at, remaining, used in (
            ("2026-11-18T11:50:00Z", 90.0, 10.0),
            ("2026-11-18T12:00:00Z", 75.0, 25.0),
        ):
            storage.record_readings(
                [{
                    "id": "gemini-5h",
                    "remainingPercent": remaining,
                    "usedPercent": used,
                    "windowDurationHours": 5.0,
                    "resetsAt": reset_at,
                }],
                captured_at=captured_at,
            )

        summary = storage.get_activity_summary(now_iso="2026-11-18T12:00:00Z")
        self.assertEqual(15.0, summary["window5h"][19]["deltas"].get("gemini-5h"))
        self.assertEqual(15.0, summary["window24h"][23]["deltas"].get("gemini-5h"))
        self.assertEqual(15.0, summary["window7d"][27]["deltas"].get("gemini-5h"))
        self.assertEqual(15.0, summary["window30d"][30]["deltas"].get("gemini-5h"))
        # Interior bins remain half-open and do not double-count the live edge.
        self.assertEqual({}, summary["window5h"][18]["deltas"])


FIXTURE_SYNTHETIC_AGY = {
    "status": "SUCCESS",
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {
                            "id": "gemini-5h",
                            "name": "Five Hour Limit Remaining",
                            "window": "5h",
                            "remaining_fraction": 0.95,
                            "reset_time": "2026-11-01T20:18:55Z",
                        },
                    ],
                },
                {
                    "name": "Gemini 4 Argon",
                    "buckets": [
                        {
                            "id": "gemini-argon-wtu-weekly",
                            "name": "Gemini 4 Argon Weekly Limit",
                            "window": "weekly",
                            "remaining_fraction": 0.50,
                            "reset_time": "2026-11-01T19:39:25Z",
                        },
                    ],
                },
            ],
        },
    },
}

FIXTURE_SYNTHETIC_OPENCODE = {
    "usage": {
        "rolling": {"status": "ok", "percent": 0, "resetsAt": "2026-11-01T21:27:47Z"},
        "weekly": {"status": "ok", "percent": 5, "resetsAt": "2026-11-02T00:00:00Z"},
        "monthly": {"status": "ok", "percent": 1, "resetsAt": "2026-11-29T08:26:02Z"},
    }
}

FIXTURE_SYNTHETIC_GROK = {
    "config": {
        "currentPeriod": {
            "type": "USAGE_PERIOD_TYPE_WEEKLY",
            "end": "2026-11-05T16:45:10Z",
        },
        "creditUsagePercent": 5.0,
        "productUsage": [{"product": "GrokBuild", "usagePercent": 5.0}],
    }
}

FIXTURE_SYNTHETIC_GROK_AUTH = {
    "expires_at": "2026-11-01T14:10:00Z",
    "key": "synthetic_grok_token_fixture",
    "user_id": "00000000-0000-0000-0000-000000000000",
}


class TestHTTPServer(unittest.TestCase):
    """Hermetic unit tests for HTTP server endpoints, bearer auth, and canonical snapshots."""

    @classmethod
    def setUpClass(cls):
        # Pick free port
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        cls.port = s.getsockname()[1]
        s.close()

        cls.bearer_token = "synthetic_test_bearer_token_abc123"
        cls.storage = QuotaStorage(db_path=":memory:")
        cls._config_dir = tempfile.TemporaryDirectory()
        cls._config_path = os.path.join(cls._config_dir.name, "config.json")
        cls._config = {
            "bearerToken": cls.bearer_token,
            "relayKeyHex": "cd" * 32,
            "gistId": "gist_test",
            "healthchecksPingUrl": "",
            "activeHoursStart": "00:00",
            "activeHoursEnd": "23:59",
        }
        with open(cls._config_path, "w", encoding="utf-8") as handle:
            json.dump(cls._config, handle)

        # Hermetic mocks: stub all subprocess and network calls so test finishes in <1s
        cls.patches = [
            patch.object(AgyProvider, "collect", return_value=(FIXTURE_SYNTHETIC_AGY, None)),
            patch.object(OpencodeGoProvider, "collect", return_value=(FIXTURE_SYNTHETIC_OPENCODE, None)),
            patch.object(GrokProvider, "collect", return_value=(FIXTURE_SYNTHETIC_GROK, None)),
            patch("collector.providers.load_grok_auth", return_value=FIXTURE_SYNTHETIC_GROK_AUTH),
            patch("collector.smart_prime.load_grok_auth", return_value=FIXTURE_SYNTHETIC_GROK_AUTH),
            patch("collector.smart_prime.subprocess.run", return_value=MagicMock(returncode=0)),
            patch("collector.server.publish_to_gist", return_value={"ok": True}),
        ]
        for p in cls.patches:
            p.start()

        cls.server = QuotaHTTPServer(
            host="127.0.0.1",
            port=cls.port,
            bearer_token=cls.bearer_token,
            storage=cls.storage,
            config=dict(cls._config),
            config_path=cls._config_path,
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        time.sleep(0.01)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        for p in reversed(cls.patches):
            p.stop()
        config_dir = getattr(cls, "_config_dir", None)
        if config_dir is not None:
            config_dir.cleanup()

    def test_health_endpoint(self):
        url = f"http://127.0.0.1:{self.port}/v1/health"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["status"], "ok")
            self.assertIn("uptimeSeconds", data)

    def test_quota_unauthorized(self):
        url = f"http://127.0.0.1:{self.port}/v1/quota"
        # No auth header
        req = urllib.request.Request(url)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 401)

        # Invalid token
        req_bad = urllib.request.Request(url, headers={"Authorization": "Bearer wrong_token"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req_bad, timeout=5)
        self.assertEqual(ctx.exception.code, 401)

    def test_quota_authorized(self):
        url = f"http://127.0.0.1:{self.port}/v1/quota"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.bearer_token}"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["schemaVersion"], 1)
            self.assertIn("orcaRoles", data)
            self.assertIn("providers", data)

    def test_quota_refresh_authorized(self):
        url = f"http://127.0.0.1:{self.port}/v1/quota/refresh"
        req = urllib.request.Request(url, data=b"{}", headers={"Authorization": f"Bearer {self.bearer_token}"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["schemaVersion"], 1)
            self.assertIn("orcaRoles", data)

    def test_grok_prime_authorized(self):
        """Medium 2 & 3: POST /v1/grok/prime triggers prime and returns full canonical snapshot."""
        url = f"http://127.0.0.1:{self.port}/v1/grok/prime"
        req = urllib.request.Request(url, data=b"{}", headers={"Authorization": f"Bearer {self.bearer_token}"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["schemaVersion"], 1)
            self.assertIn("orcaRoles", data)
            self.assertIn("providers", data)
            self.assertIn("smartPrime", data)
            self.assertEqual(data["smartPrime"]["policy"], "active_hours_or_manual")

    def test_active_hours_endpoint(self):
        """High 4: POST /v1/config/active-hours updates hours and returns canonical QuotaSnapshot."""
        url = f"http://127.0.0.1:{self.port}/v1/config/active-hours"
        payload = json.dumps({"activeHoursStart": "07:30", "activeHoursEnd": "21:45"}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Authorization": f"Bearer {self.bearer_token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["schemaVersion"], 1)
            self.assertEqual(data["smartPrime"]["activeHoursStart"], "07:30")
            self.assertEqual(data["smartPrime"]["activeHoursEnd"], "21:45")

        with open(self._config_path, "r", encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual(saved["activeHoursStart"], "07:30")
        self.assertEqual(saved["activeHoursEnd"], "21:45")
        self.assertEqual(saved["bearerToken"], self.bearer_token)
        self.assertEqual(saved["relayKeyHex"], "cd" * 32)
        self.assertEqual(saved["gistId"], "gist_test")

        # Invalid format fails with 400
        bad_req = urllib.request.Request(
            url,
            data=b'{"activeHoursStart":"invalid"}',
            headers={
                "Authorization": f"Bearer {self.bearer_token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(bad_req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

        # Unauthorized request fails with 401
        unauth_req = urllib.request.Request(url, data=payload, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(unauth_req, timeout=5)
        self.assertEqual(ctx.exception.code, 401)

    def test_history_authorized(self):
        """Medium 3: GET /v1/history returns {'history': storage.get_history(...)}."""
        url = f"http://127.0.0.1:{self.port}/v1/history"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.bearer_token}"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertIn("history", data)
            self.assertIsInstance(data["history"], list)

    def test_history_unauthorized(self):
        url = f"http://127.0.0.1:{self.port}/v1/history"
        req = urllib.request.Request(url)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 401)

    def test_auth_fail_closed_empty_bearer_token(self):
        """High 1: _is_authenticated must fail closed if bearer_token is empty or whitespace."""
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        unauth_port = s.getsockname()[1]
        s.close()

        unauth_server = QuotaHTTPServer(
            host="127.0.0.1",
            port=unauth_port,
            bearer_token="",  # Empty token -> must fail closed
            storage=QuotaStorage(db_path=":memory:"),
        )
        t = threading.Thread(target=unauth_server.serve_forever, daemon=True)
        t.start()
        time.sleep(0.01)
        try:
            url = f"http://127.0.0.1:{unauth_port}/v1/quota"
            # Access without token
            req = urllib.request.Request(url)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            # Access with a token header when server has empty token -> still 401
            req_with_token = urllib.request.Request(url, headers={"Authorization": "Bearer some_token"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_with_token, timeout=5)
            self.assertEqual(ctx.exception.code, 401)
        finally:
            unauth_server.shutdown()


class TestCLIAndConfig(unittest.TestCase):
    """Test collector configuration initialization, safe defaults, and token generation."""

    def test_init_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            cfg = init_config(cfg_path)
            self.assertTrue(os.path.exists(cfg_path))
            self.assertEqual(len(cfg["relayKeyHex"]), 64)
            self.assertEqual(len(cfg["bearerToken"]), 64)
            self.assertEqual(cfg["host"], "127.0.0.1")

            # Check permissions 0600
            st = os.stat(cfg_path)
            self.assertEqual(oct(st.st_mode & 0o777), oct(0o600))

            # Test load_config
            loaded = load_config(cfg_path)
            self.assertEqual(loaded["relayKeyHex"], cfg["relayKeyHex"])
            self.assertEqual(loaded["bearerToken"], cfg["bearerToken"])
            self.assertEqual(loaded["host"], "127.0.0.1")

    def test_init_config_generates_missing_token_on_existing_file(self):
        """High 1 & Medium 5: ensure init_config generates secure token if missing in existing config."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            # Write config with empty bearerToken
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"host": "127.0.0.1", "port": 8741, "bearerToken": ""}, f)

            cfg = init_config(cfg_path, force=False)
            self.assertTrue(len(cfg["bearerToken"]) >= 32)

            loaded = load_config(cfg_path)
            self.assertEqual(loaded["bearerToken"], cfg["bearerToken"])

    def test_partial_save_keeps_secrets_and_updates_hours(self):
        from collector.config import save_config

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            save_config(
                {
                    "bearerToken": "a" * 64,
                    "relayKeyHex": "b" * 64,
                    "gistId": "gist_keep",
                    "healthchecksPingUrl": _HC_BASE,
                    "activeHoursStart": "08:00",
                    "activeHoursEnd": "22:00",
                },
                cfg_path,
            )
            save_config(
                {
                    "activeHoursStart": "07:30",
                    "activeHoursEnd": "21:45",
                    "bearerToken": "",
                    "relayKeyHex": " ",
                    "gistId": "",
                    "healthchecksPingUrl": "",
                },
                cfg_path,
            )
            with open(cfg_path, "r", encoding="utf-8") as handle:
                saved = json.load(handle)
            self.assertEqual(saved["bearerToken"], "a" * 64)
            self.assertEqual(saved["relayKeyHex"], "b" * 64)
            self.assertEqual(saved["gistId"], "gist_keep")
            self.assertEqual(saved["healthchecksPingUrl"], _HC_BASE)
            self.assertEqual(saved["activeHoursStart"], "07:30")
            self.assertEqual(saved["activeHoursEnd"], "21:45")

    def test_tests_refuse_to_write_the_live_user_config(self):
        import hashlib

        from collector.config import save_config

        user_path = os.path.expanduser("~/.config/ai-quota-monitor/config.json")
        before = None
        if os.path.exists(user_path):
            with open(user_path, "rb") as handle:
                before = hashlib.sha256(handle.read()).hexdigest()
        with self.assertRaises(RuntimeError):
            save_config({"activeHoursStart": "07:30", "activeHoursEnd": "21:45"})
        if before is None:
            self.assertFalse(os.path.exists(user_path))
        else:
            with open(user_path, "rb") as handle:
                self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), before)

    def test_active_hours_without_config_path_does_not_save(self):
        import hashlib

        from collector.server import QuotaHTTPServer
        from collector.storage import QuotaStorage

        user_path = os.path.expanduser("~/.config/ai-quota-monitor/config.json")
        before = None
        if os.path.exists(user_path):
            with open(user_path, "rb") as handle:
                before = hashlib.sha256(handle.read()).hexdigest()

        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        server = QuotaHTTPServer(
            host="127.0.0.1",
            port=port,
            bearer_token="synthetic_test_bearer_token_abc123",
            storage=QuotaStorage(db_path=":memory:"),
            config={"activeHoursStart": "00:00", "activeHoursEnd": "23:59"},
            config_path=None,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        time.sleep(0.01)
        try:
            payload = json.dumps({"activeHoursStart": "07:30", "activeHoursEnd": "21:45"}).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/config/active-hours",
                data=payload,
                headers={
                    "Authorization": "Bearer synthetic_test_bearer_token_abc123",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with patch("collector.server.save_config") as save, patch(
                "collector.server.collect_all_quotas",
                return_value={"schemaVersion": 1, "smartPrime": {}},
            ):
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
            save.assert_not_called()
        finally:
            server.shutdown()
        if before is None:
            self.assertFalse(os.path.exists(user_path))
        else:
            with open(user_path, "rb") as handle:
                self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), before)

    def test_default_host_is_loopback(self):
        """Medium 5: default host must be 127.0.0.1, not 0.0.0.0."""
        with tempfile.TemporaryDirectory() as tmpdir:
            non_existent = os.path.join(tmpdir, "missing.json")
            cfg = load_config(non_existent)
            self.assertEqual(cfg["host"], "127.0.0.1")

    @patch("collector.cli.QuotaHTTPServer")
    def test_cmd_serve_with_preconfigured_bearer_token(self, mock_server_cls):
        """Item 1: serve does not raise NameError when bearerToken is already set."""
        from collector import cli
        mock_server = MagicMock()
        mock_server.serve_forever.side_effect = KeyboardInterrupt
        mock_server_cls.return_value = mock_server

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"bearerToken": "already-configured-secret", "host": "127.0.0.1", "port": 8741}, f)

            with patch("sys.argv", ["ai-quota-collector", "serve", "--config", cfg_path]):
                cli.main()

            mock_server_cls.assert_called_once()
            _, kwargs = mock_server_cls.call_args
            self.assertEqual(kwargs.get("bearer_token"), "already-configured-secret")
            self.assertEqual(kwargs.get("config_path"), cfg_path)

    def test_install_launchd_includes_repo_root_and_python_path(self):
        """Item 4: launchd plist includes WorkingDirectory and PYTHONPATH pointing to repo root."""
        from collector import cli
        with tempfile.TemporaryDirectory() as tmpdir:
            target_plist = os.path.join(tmpdir, "launchd.plist")
            with patch("sys.argv", [
                "ai-quota-collector",
                "install-launchd",
                "--plist-path", target_plist,
                "--python-path", "/usr/local/bin/python3"
            ]):
                cli.main()

            self.assertTrue(os.path.exists(target_plist))
            with open(target_plist, "r", encoding="utf-8") as f:
                content = f.read()

            self.assertNotIn("__REPO_ROOT__", content)
            self.assertNotIn("__PYTHON__", content)
            self.assertNotIn("__LOG_DIR__", content)
            self.assertNotIn("/tmp/", content)
            self.assertIn("<key>WorkingDirectory</key>", content)
            self.assertIn("<key>EnvironmentVariables</key>", content)
            self.assertIn("<key>PYTHONPATH</key>", content)
            self.assertIn("<key>ThrottleInterval</key>", content)
            self.assertIn("<string>tailscale</string>", content)
            self.assertIn("/opt/homebrew/bin:", content)
            self.assertIn("collector.log", content)
            self.assertIn("<string>/usr/local/bin/python3</string>", content)


_HC_UUID = "00000000-0000-4000-8000-000000000000"
_HC_BASE = f"https://hc-ping.com/{_HC_UUID}"


class TestRestartSurvival(unittest.TestCase):
    """Issue #11: login agent must bind Tailscale after restart and can ping Healthchecks."""

    def test_checked_in_plist_template_has_no_tmp_logs(self):
        plist_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "com.aiquotamonitor.collector.plist",
        )
        with open(plist_path, "r", encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("__PYTHON__", text)
        self.assertIn("__REPO_ROOT__", text)
        self.assertIn("__LOG_DIR__", text)
        self.assertIn("tailscale", text)
        self.assertIn("RunAtLoad", text)
        self.assertIn("KeepAlive", text)
        self.assertNotIn("/tmp/", text)
        self.assertNotIn("/Users/", text)

    def test_render_launchd_plist_substitutes_and_escapes(self):
        from collector.launchd_agent import render_launchd_plist

        text = render_launchd_plist(
            repo_root="/opt/a&b",
            python_bin="/usr/bin/python3",
            log_dir="/var/log/aqm",
        )
        self.assertIn("/opt/a&amp;b", text)
        self.assertNotIn("/opt/a&b<", text)
        self.assertIn("/var/log/aqm/collector.log", text)
        self.assertIn("<string>tailscale</string>", text)
        self.assertNotIn("__REPO_ROOT__", text)
        self.assertNotIn("__PYTHON__", text)
        self.assertNotIn("__LOG_DIR__", text)
        self.assertNotIn("/tmp/", text)
        self.assertNotIn("/Users/", text)

    def test_install_outside_launch_agents_does_not_bootstrap(self):
        from collector.launchd_agent import install_launch_agent

        def runner(cmd):
            raise AssertionError(f"launchctl should not run: {cmd}")

        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "agent.plist")
            install_launch_agent(
                target_path=target,
                python_bin="/usr/bin/python3",
                repo_root="/opt/aqm",
                log_dir=os.path.join(tmpdir, "logs"),
                load=True,
                runner=runner,
            )
            self.assertTrue(os.path.exists(target))
            with open(target, "r", encoding="utf-8") as handle:
                self.assertIn("/opt/aqm", handle.read())

    def test_bootstrap_launch_agent_enables_and_kickstarts(self):
        from collector.launchd_agent import bootstrap_launch_agent

        calls = []

        def runner(cmd):
            calls.append(list(cmd))

            class Result:
                returncode = 0
                stdout = ""
                stderr = ""

            return Result()

        bootstrap_launch_agent("/Library/LaunchAgents/com.aiquotamonitor.collector.plist", runner=runner)
        self.assertEqual(calls[0][1], "bootout")
        self.assertEqual(calls[1][1], "bootstrap")
        self.assertEqual(calls[2][1], "enable")
        self.assertEqual(calls[3][:3], ["launchctl", "kickstart", "-k"])

    def test_load_config_preserves_tailscale_sentinel(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as handle:
                json.dump({"host": "tailscale"}, handle)
            with patch("collector.config.get_tailscale_ip", side_effect=AssertionError("resolved too early")):
                cfg = load_config(cfg_path)
            self.assertEqual(cfg["host"], "tailscale")

    def test_healthchecks_env_overrides_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as handle:
                json.dump({"healthchecksPingUrl": ""}, handle)
            with patch.dict(os.environ, {"AQM_HEALTHCHECKS_PING_URL": _HC_BASE}):
                cfg = load_config(cfg_path)
            self.assertEqual(cfg["healthchecksPingUrl"], _HC_BASE)

    def test_get_tailscale_ip_prefers_homebrew_binary(self):
        from collector.config import get_tailscale_ip

        class Proc:
            returncode = 0
            stdout = "100.90.1.2\n"
            stderr = ""

        with patch("collector.config.shutil.which", return_value=None), patch(
            "collector.config.os.path.exists",
            side_effect=lambda path: path == "/opt/homebrew/bin/tailscale",
        ), patch("collector.config.subprocess.run", return_value=Proc()) as run:
            self.assertEqual(get_tailscale_ip(), "100.90.1.2")
            self.assertEqual(run.call_args.args[0][0], "/opt/homebrew/bin/tailscale")

    def test_resolve_listen_host_waits_for_tailscale(self):
        from collector.config import resolve_listen_host

        now = {"t": 0.0}

        def clock():
            return now["t"]

        def sleeper(seconds):
            now["t"] += seconds

        calls = {"n": 0}

        def lookup():
            calls["n"] += 1
            if calls["n"] < 3:
                return None
            return "100.64.0.9"

        waited = {"n": 0}

        def on_wait():
            waited["n"] += 1

        ip = resolve_listen_host(
            "tailscale",
            wait_seconds=10,
            interval_seconds=2,
            sleeper=sleeper,
            clock=clock,
            lookup=lookup,
            on_wait=on_wait,
        )
        self.assertEqual(ip, "100.64.0.9")
        self.assertGreaterEqual(waited["n"], 1)

    def test_resolve_listen_host_times_out_without_loopback(self):
        from collector.config import resolve_listen_host

        now = {"t": 0.0}

        def clock():
            return now["t"]

        def sleeper(seconds):
            now["t"] += seconds

        ip = resolve_listen_host(
            "tailscale",
            wait_seconds=4,
            interval_seconds=2,
            sleeper=sleeper,
            clock=clock,
            lookup=lambda: None,
        )
        self.assertIsNone(ip)

    def test_resolve_listen_host_passes_loopback_through(self):
        from collector.config import resolve_listen_host

        self.assertEqual(resolve_listen_host("127.0.0.1", lookup=lambda: None), "127.0.0.1")

    def test_ping_rejects_unsafe_urls(self):
        from collector.healthchecks import ping_healthchecks

        def opener(req, timeout):
            raise AssertionError(f"should not ping {req}")

        self.assertFalse(ping_healthchecks(f"http://hc-ping.com/{_HC_UUID}", urlopen=opener))
        self.assertFalse(ping_healthchecks(f"https://example.com/{_HC_UUID}", urlopen=opener))
        self.assertFalse(ping_healthchecks("", urlopen=opener))
        self.assertFalse(ping_healthchecks(None, urlopen=opener))

    def test_ping_posts_start_fail_and_success(self):
        from collector.healthchecks import ping_healthchecks

        seen = []

        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def opener(req, timeout):
            seen.append(req.full_url)
            return Resp()

        self.assertTrue(ping_healthchecks(_HC_BASE, signal="start", urlopen=opener))
        self.assertTrue(ping_healthchecks(_HC_BASE + "/start", signal="fail", urlopen=opener))
        self.assertTrue(ping_healthchecks(_HC_BASE, signal="success", urlopen=opener))
        self.assertEqual(seen, [_HC_BASE + "/start", _HC_BASE + "/fail", _HC_BASE])

    @patch("collector.cli.QuotaHTTPServer")
    @patch("collector.cli.resolve_listen_host", return_value=None)
    def test_serve_exits_when_tailscale_is_down(self, _resolve, server_cls):
        from collector import cli

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as handle:
                json.dump({"host": "127.0.0.1", "bearerToken": "already-set", "port": 8741}, handle)
            with patch("sys.argv", ["ai-quota-collector", "serve", "--host", "tailscale", "--config", cfg_path]):
                with self.assertRaises(SystemExit) as ctx:
                    cli.main()
            self.assertEqual(ctx.exception.code, 75)
            server_cls.assert_not_called()

    @patch("collector.cli.resolve_listen_host", return_value="100.64.0.2")
    @patch("collector.cli.QuotaHTTPServer")
    def test_serve_does_not_persist_resolved_tailscale_ip(self, server_cls, _resolve):
        from collector import cli

        mock_server = MagicMock()
        mock_server.serve_forever.side_effect = KeyboardInterrupt
        server_cls.return_value = mock_server

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as handle:
                json.dump({"host": "tailscale", "bearerToken": "", "port": 8741}, handle)
            with patch("sys.argv", ["ai-quota-collector", "serve", "--config", cfg_path]):
                cli.main()
            with open(cfg_path, "r", encoding="utf-8") as handle:
                saved = json.load(handle)
            self.assertEqual(saved["host"], "tailscale")
            self.assertNotIn("100.64.0.2", json.dumps(saved))
            _, kwargs = server_cls.call_args
            self.assertEqual(kwargs.get("host"), "100.64.0.2")

    @patch("collector.server.ping_healthchecks", return_value=True)
    def test_health_ping_worker_sends_start_then_success(self, ping):
        server = QuotaHTTPServer(
            host="127.0.0.1",
            port=0,
            bearer_token="test-token",
            config={
                "healthchecksPingUrl": _HC_BASE,
                "healthchecksIntervalSeconds": 30,
            },
        )
        try:
            server._stop_event.set()
            server._health_ping_worker()
        finally:
            server.server.server_close()
        signals = [call.kwargs.get("signal") for call in ping.call_args_list]
        self.assertEqual(signals, ["start", "success"])


if __name__ == "__main__":
    unittest.main()
