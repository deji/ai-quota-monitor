"""Issue #27: bounded concurrent manual refresh, stale fallback, and async Gist publish."""
import datetime
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

import collector.server as server_module
from collector.providers import (
    AgyProvider,
    ClaudeProvider,
    GrokProvider,
    MANUAL_REFRESH_PROVIDER_TIMEOUT_SECONDS,
    OpencodeGoProvider,
    collect_all_quotas,
)
from collector.server import QuotaHTTPServer
from collector.smart_prime import evaluate_smart_prime
from collector.storage import QuotaStorage

TOKEN = "synthetic-test-token-0000"

FIXTURE_AGY = {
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
                            "remaining_fraction": 0.8,
                            "reset_time": "2026-11-01T20:18:55Z",
                        }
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
                            "reset_time": "2026-11-08T06:29:51Z",
                        }
                    ],
                },
            ]
        },
    },
}

FIXTURE_OPENCODE = {
    "usage": {
        "rolling": {
            "status": "ok",
            "percent": 10,
            "resetsAt": "2026-11-01T21:27:47Z",
        },
        "weekly": {
            "status": "ok",
            "percent": 20,
            "resetsAt": "2026-11-08T00:00:00Z",
        },
    }
}

FIXTURE_GROK = {
    "status": "ok",
    "usedPercent": 45.0,
    "resetsAt": "2026-11-08T00:00:00Z",
}

HTTP_SNAPSHOT = {
    "schemaVersion": 1,
    "capturedAt": "2026-01-01T00:00:00Z",
    "smartPrime": {"policy": "active_hours_or_manual"},
    "providers": [],
}


def _prime_info(reason="token_healthy"):
    return {
        "policy": "active_hours_or_manual",
        "activeHoursStart": "08:00",
        "activeHoursEnd": "22:00",
        "grokTokenExpiresAt": None,
        "grokTokenRemainingSeconds": 0,
        "lastPrimedAt": None,
        "primed": False,
        "reason": reason,
        "signInRequired": False,
    }


def _fresh_claude_raw():
    checked_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "checkedAt": checked_at,
        "windows": [
            {
                "id": "five_hour",
                "kind": "session",
                "label": "Session",
                "windowDurationMins": 300,
                "usedPercent": 22,
                "resetsAt": "2099-01-01T03:00:00Z",
            }
        ],
    }


def _cached_snapshot(*, agy_buckets=None, grok_buckets=None, claude_checked_at=None, smart_prime=None):
    return {
        "schemaVersion": 1,
        "capturedAt": "2026-01-01T00:00:00Z",
        "smartPrime": smart_prime or _prime_info(reason="token_healthy"),
        "providers": [
            {"id": "agy", "status": "ok", "buckets": list(agy_buckets or [])},
            {"id": "opencode_go", "status": "ok", "buckets": []},
            {"id": "grok", "status": "ok", "buckets": list(grok_buckets or [])},
            {
                "id": "claude",
                "status": "ok",
                "sourceCheckedAt": claude_checked_at,
                "buckets": [],
            },
        ],
    }


def _cached_bucket(
    bucket_id,
    remaining=77.0,
    used=23.0,
    *,
    elapsed=42.0,
    pace_delta=19.5,
    burn_rate=10.0,
    projected_remaining=5.0,
    status="critical",
):
    return {
        "id": bucket_id,
        "group": "Gemini Models",
        "label": "Gemini 5-Hour",
        "windowType": "rolling",
        "windowDurationHours": 5.0,
        "remainingPercent": remaining,
        "usedPercent": used,
        "resetsAt": "2026-11-01T20:18:55Z",
        "elapsedPercent": elapsed,
        "paceDeltaPercent": pace_delta,
        "burnRatePerHour": burn_rate,
        "projectedRemainingAtReset": projected_remaining,
        "status": status,
    }


class TestConcurrentCollection(unittest.TestCase):
    def test_three_sleeping_providers_run_concurrently(self):
        def slow(payload):
            def _collect(*args, **kwargs):
                time.sleep(0.15)
                return payload, None
            return _collect

        with patch(
            "collector.providers.evaluate_smart_prime",
            return_value=_prime_info(),
        ), patch.object(
            AgyProvider, "collect", side_effect=slow(FIXTURE_AGY)
        ), patch.object(
            OpencodeGoProvider, "collect", side_effect=slow(FIXTURE_OPENCODE)
        ), patch.object(
            GrokProvider, "collect", side_effect=slow(FIXTURE_GROK)
        ), patch.object(
            ClaudeProvider, "collect", side_effect=lambda *a, **kw: (_fresh_claude_raw(), None)
        ):
            started = time.monotonic()
            snapshot = collect_all_quotas(
                manual_refresh=True,
                manual_refresh_timeout=2.0,
            )
            elapsed = time.monotonic() - started

        self.assertLess(
            elapsed,
            0.40,
            f"providers ran sequentially ({elapsed:.3f}s); expected parallel completion",
        )
        statuses = {provider["id"]: provider["status"] for provider in snapshot["providers"]}
        self.assertEqual(statuses, {"agy": "ok", "opencode_go": "ok", "grok": "ok", "claude": "ok"})


class TestManualRefreshTimeoutFallback(unittest.TestCase):
    def test_slow_provider_with_cached_snapshot_returns_stale_buckets_without_duplicate_readings(self):
        release = threading.Event()
        done = threading.Event()
        started = threading.Event()

        def slow_agy(*args, **kwargs):
            started.set()
            release.wait(timeout=2.0)
            done.set()
            return FIXTURE_AGY, None

        cached_bucket = _cached_bucket("gemini-5h")
        cached = _cached_snapshot(agy_buckets=[cached_bucket])
        storage = QuotaStorage(db_path=":memory:")
        # Seed a prior reading >5m earlier with the same usedPercent; re-normalizing
        # would compute delta_used=0 -> burnRatePerHour=0.0 and rewrite status.
        prior_ts = (
            datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=10)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        storage.record_readings([cached_bucket], captured_at=prior_ts)

        try:
            with patch(
                "collector.providers.evaluate_smart_prime",
                return_value=_prime_info(),
            ), patch.object(
                AgyProvider, "collect", side_effect=slow_agy
            ), patch.object(
                OpencodeGoProvider, "collect", return_value=(FIXTURE_OPENCODE, None)
            ), patch.object(
                GrokProvider, "collect", return_value=(FIXTURE_GROK, None)
            ), patch.object(
                ClaudeProvider, "collect", return_value=(_fresh_claude_raw(), None)
            ):
                started_at = time.monotonic()
                snapshot = collect_all_quotas(
                    storage=storage,
                    manual_refresh=True,
                    manual_refresh_timeout=0.2,
                    cached_snapshot=cached,
                )
                elapsed = time.monotonic() - started_at

            self.assertLess(elapsed, 0.7, f"manual refresh blocked for {elapsed:.3f}s")
            self.assertTrue(started.wait(1.0))

            providers = {p["id"]: p for p in snapshot["providers"]}
            self.assertEqual(providers["agy"]["status"], "stale")
            self.assertEqual([b["id"] for b in providers["agy"]["buckets"]], ["gemini-5h"])
            stale_bucket = providers["agy"]["buckets"][0]
            self.assertEqual(stale_bucket["remainingPercent"], 77.0)
            self.assertEqual(stale_bucket["burnRatePerHour"], 10.0)
            self.assertEqual(stale_bucket["projectedRemainingAtReset"], 5.0)
            self.assertEqual(stale_bucket["paceDeltaPercent"], 19.5)
            self.assertEqual(stale_bucket["elapsedPercent"], 42.0)
            self.assertEqual(stale_bucket["status"], "critical")

            self.assertEqual(providers["opencode_go"]["status"], "ok")
            self.assertTrue(providers["opencode_go"]["buckets"])
            self.assertEqual(providers["grok"]["status"], "ok")
            self.assertTrue(providers["grok"]["buckets"])
            self.assertEqual(providers["claude"]["status"], "ok")
            self.assertTrue(providers["claude"]["buckets"])

            with storage._get_connection() as conn:
                agy_count = conn.execute(
                    "SELECT COUNT(*) FROM readings WHERE bucket_id = 'gemini-5h'"
                ).fetchone()[0]
                oc_count = conn.execute(
                    "SELECT COUNT(*) FROM readings WHERE bucket_id LIKE 'opencode-%'"
                ).fetchone()[0]
            self.assertEqual(agy_count, 1, "stale fallback bucket must not append duplicate readings")
            self.assertGreater(oc_count, 0)
        finally:
            release.set()
            done.wait(timeout=1.0)

    def test_slow_provider_without_cached_snapshot_returns_empty_timeout_status(self):
        release = threading.Event()
        done = threading.Event()
        started = threading.Event()

        def slow_agy(*args, **kwargs):
            started.set()
            release.wait(timeout=2.0)
            done.set()
            return FIXTURE_AGY, None

        storage = QuotaStorage(db_path=":memory:")
        try:
            with patch(
                "collector.providers.evaluate_smart_prime",
                return_value=_prime_info(),
            ), patch.object(
                AgyProvider, "collect", side_effect=slow_agy
            ), patch.object(
                OpencodeGoProvider, "collect", return_value=(FIXTURE_OPENCODE, None)
            ), patch.object(
                GrokProvider, "collect", return_value=(FIXTURE_GROK, None)
            ), patch.object(
                ClaudeProvider, "collect", return_value=(_fresh_claude_raw(), None)
            ):
                started_at = time.monotonic()
                snapshot = collect_all_quotas(
                    storage=storage,
                    manual_refresh=True,
                    manual_refresh_timeout=0.2,
                )
                elapsed = time.monotonic() - started_at

            self.assertLess(elapsed, 0.7, f"manual refresh blocked for {elapsed:.3f}s")
            self.assertTrue(started.wait(1.0))

            providers = {p["id"]: p for p in snapshot["providers"]}
            self.assertEqual(providers["agy"]["status"], "timeout")
            self.assertEqual(providers["agy"]["buckets"], [])
            for provider_id in ("opencode_go", "grok", "claude"):
                self.assertEqual(providers[provider_id]["status"], "ok")
                self.assertTrue(providers[provider_id]["buckets"])
        finally:
            release.set()
            done.wait(timeout=1.0)


class TestSmartPrimeBudget(unittest.TestCase):
    def test_manual_refresh_passes_bounded_timeout_and_skips_grok_after_prime_timeout(self):
        prime_calls = {}

        def fake_prime(**kwargs):
            prime_calls.update(kwargs)
            return _prime_info(reason="prime_subprocess_timeout")

        with patch(
            "collector.providers.evaluate_smart_prime", side_effect=fake_prime
        ), patch.object(
            AgyProvider, "collect", return_value=(FIXTURE_AGY, None)
        ), patch.object(
            OpencodeGoProvider, "collect", return_value=(FIXTURE_OPENCODE, None)
        ), patch.object(
            GrokProvider, "collect", return_value=(FIXTURE_GROK, None)
        ) as grok_collect, patch.object(
            ClaudeProvider, "collect", return_value=(_fresh_claude_raw(), None)
        ):
            snapshot = collect_all_quotas(
                manual_refresh=True,
                manual_refresh_timeout=0.25,
            )

        self.assertAlmostEqual(prime_calls.get("timeout"), 0.25)
        grok_collect.assert_not_called()
        providers = {p["id"]: p for p in snapshot["providers"]}
        self.assertEqual(providers["grok"]["status"], "usage_command_timeout")
        self.assertEqual(providers["grok"]["buckets"], [])
        self.assertEqual(snapshot["smartPrime"]["reason"], "prime_subprocess_timeout")

    def test_slow_prime_does_not_block_past_budget_or_call_grok_collect(self):
        release = threading.Event()
        done = threading.Event()
        started = threading.Event()
        prime_calls = {}

        def slow_prime(**kwargs):
            prime_calls.update(kwargs)
            started.set()
            release.wait(timeout=2.0)
            done.set()
            return _prime_info(reason="token_healthy")

        cached_grok_bucket = {
            "id": "grok-weekly-credits",
            "group": "Grok Unified",
            "label": "Grok Weekly Credits",
            "windowType": "weekly",
            "windowDurationHours": 168.0,
            "remainingPercent": 64.0,
            "usedPercent": 36.0,
            "resetsAt": "2026-11-08T00:00:00Z",
            "productBreakdown": [],
        }
        cached_prime = _prime_info(reason="token_healthy")
        cached = _cached_snapshot(
            grok_buckets=[cached_grok_bucket],
            smart_prime=cached_prime,
        )

        try:
            with patch(
                "collector.providers.evaluate_smart_prime", side_effect=slow_prime
            ), patch.object(
                AgyProvider, "collect", return_value=(FIXTURE_AGY, None)
            ), patch.object(
                OpencodeGoProvider, "collect", return_value=(FIXTURE_OPENCODE, None)
            ), patch.object(
                GrokProvider, "collect", return_value=(FIXTURE_GROK, None)
            ) as grok_collect, patch.object(
                ClaudeProvider, "collect", return_value=(_fresh_claude_raw(), None)
            ):
                started_at = time.monotonic()
                snapshot = collect_all_quotas(
                    manual_refresh=True,
                    manual_refresh_timeout=0.2,
                    cached_snapshot=cached,
                )
                elapsed = time.monotonic() - started_at

            self.assertLess(elapsed, 0.7, f"slow Smart Prime blocked for {elapsed:.3f}s")
            self.assertTrue(started.wait(1.0))
            self.assertAlmostEqual(prime_calls.get("timeout"), 0.2)
            grok_collect.assert_not_called()
            self.assertEqual(snapshot["smartPrime"]["reason"], "token_healthy")
            providers = {p["id"]: p for p in snapshot["providers"]}
            self.assertEqual(providers["grok"]["status"], "stale")
            self.assertEqual(
                [b["id"] for b in providers["grok"]["buckets"]],
                ["grok-weekly-credits"],
            )
        finally:
            release.set()
            done.wait(timeout=1.0)

    def test_slow_prime_without_cache_uses_safe_default_prime_info(self):
        release = threading.Event()
        done = threading.Event()

        def slow_prime(**kwargs):
            release.wait(timeout=2.0)
            done.set()
            return _prime_info(reason="token_healthy")

        try:
            with patch(
                "collector.providers.evaluate_smart_prime", side_effect=slow_prime
            ), patch.object(
                AgyProvider, "collect", return_value=(FIXTURE_AGY, None)
            ), patch.object(
                OpencodeGoProvider, "collect", return_value=(FIXTURE_OPENCODE, None)
            ), patch.object(
                GrokProvider, "collect", return_value=(FIXTURE_GROK, None)
            ) as grok_collect, patch.object(
                ClaudeProvider, "collect", return_value=(_fresh_claude_raw(), None)
            ):
                snapshot = collect_all_quotas(
                    manual_refresh=True,
                    manual_refresh_timeout=0.15,
                    active_hours_start="09:00",
                    active_hours_end="21:00",
                )

            grok_collect.assert_not_called()
            prime = snapshot["smartPrime"]
            self.assertEqual(prime["policy"], "active_hours_or_manual")
            self.assertEqual(prime["activeHoursStart"], "09:00")
            self.assertEqual(prime["activeHoursEnd"], "21:00")
            self.assertIsNone(prime["grokTokenExpiresAt"])
            self.assertEqual(prime["grokTokenRemainingSeconds"], 0)
            self.assertIsNone(prime["lastPrimedAt"])
            self.assertIs(prime["signInRequired"], False)
            self.assertEqual(prime["reason"], "prime_subprocess_timeout")
        finally:
            release.set()
            done.wait(timeout=1.0)

    def test_background_poll_keeps_default_timeouts(self):
        prime_calls = []
        agy_calls = []
        oc_calls = []
        grok_calls = []

        def fake_prime(**kwargs):
            prime_calls.append(kwargs)
            return _prime_info()

        def fake_agy(*args, **kwargs):
            agy_calls.append((args, kwargs))
            return FIXTURE_AGY, None

        def fake_oc(*args, **kwargs):
            oc_calls.append((args, kwargs))
            return FIXTURE_OPENCODE, None

        def fake_grok(*args, **kwargs):
            grok_calls.append((args, kwargs))
            return FIXTURE_GROK, None

        with patch(
            "collector.providers.evaluate_smart_prime", side_effect=fake_prime
        ), patch.object(
            AgyProvider, "collect", side_effect=fake_agy
        ), patch.object(
            OpencodeGoProvider, "collect", side_effect=fake_oc
        ), patch.object(
            GrokProvider, "collect", side_effect=fake_grok
        ), patch.object(
            ClaudeProvider, "collect", return_value=(_fresh_claude_raw(), None)
        ):
            snapshot = collect_all_quotas(manual_refresh=False)

        self.assertEqual(snapshot["providers"][0]["id"], "agy")
        self.assertEqual(len(prime_calls), 1)
        self.assertNotIn("timeout", prime_calls[0])
        self.assertEqual(agy_calls, [((), {})])
        self.assertEqual(oc_calls, [((), {})])
        self.assertEqual(grok_calls, [((), {})])

    def test_manual_refresh_uses_five_second_default_budget(self):
        prime_timeouts = []
        agy_timeouts = []
        oc_timeouts = []
        grok_timeouts = []

        def fake_prime(**kwargs):
            prime_timeouts.append(kwargs.get("timeout"))
            return _prime_info()

        def fake_agy(*args, **kwargs):
            agy_timeouts.append(kwargs.get("timeout"))
            return FIXTURE_AGY, None

        def fake_oc(*args, **kwargs):
            oc_timeouts.append(kwargs.get("timeout"))
            return FIXTURE_OPENCODE, None

        def fake_grok(*args, **kwargs):
            grok_timeouts.append(kwargs.get("timeout"))
            return FIXTURE_GROK, None

        with patch(
            "collector.providers.evaluate_smart_prime", side_effect=fake_prime
        ), patch.object(
            AgyProvider, "collect", side_effect=fake_agy
        ), patch.object(
            OpencodeGoProvider, "collect", side_effect=fake_oc
        ), patch.object(
            GrokProvider, "collect", side_effect=fake_grok
        ), patch.object(
            ClaudeProvider, "collect", return_value=(_fresh_claude_raw(), None)
        ):
            collect_all_quotas(manual_refresh=True)

        self.assertEqual(MANUAL_REFRESH_PROVIDER_TIMEOUT_SECONDS, 5.0)
        self.assertEqual(prime_timeouts, [5.0])
        self.assertEqual(agy_timeouts, [5.0])
        self.assertEqual(oc_timeouts, [5.0])
        self.assertEqual(len(grok_timeouts), 1)
        self.assertGreater(grok_timeouts[0], 0.0)
        self.assertLessEqual(grok_timeouts[0], 5.0)


class TestProviderTimeoutClassification(unittest.TestCase):
    def test_opencode_maps_timeout_and_urlerror_timeout(self):
        provider = OpencodeGoProvider(db_path=os.path.join(os.sep, "nonexistent", "opencode.db"))
        with patch.object(OpencodeGoProvider, "_get_api_key", return_value="synthetic-key"):
            with patch(
                "collector.providers.urllib.request.urlopen",
                side_effect=TimeoutError("timed out"),
            ):
                self.assertEqual(provider.collect(timeout=1), (None, "opencode timed out"))
            with patch(
                "collector.providers.urllib.request.urlopen",
                side_effect=urllib.error.URLError(TimeoutError("timed out")),
            ):
                self.assertEqual(provider.collect(timeout=1), (None, "opencode timed out"))
            with patch(
                "collector.providers.urllib.request.urlopen",
                side_effect=urllib.error.URLError(OSError("refused")),
            ):
                self.assertEqual(
                    provider.collect(timeout=1),
                    (None, "OpenCode request error: URLError"),
                )

    def test_agy_print_timeout_tracks_bounded_budget(self):
        provider = AgyProvider(bin_path=sys.executable)
        fake_proc = MagicMock(returncode=0, stdout="{}", stderr="")
        cases = [(0.2, "1s"), (5.0, "5s"), (20.0, "20s"), (60.0, "20s")]
        with patch("collector.providers.subprocess.run", return_value=fake_proc) as run:
            for timeout, expected in cases:
                provider.collect(timeout=timeout)
                cmd = run.call_args.args[0]
                self.assertEqual(cmd[-2:], ["--print-timeout", expected])
                self.assertEqual(run.call_args.kwargs.get("timeout"), timeout)

    def test_agy_internal_print_timeout_exit_maps_to_agy_timed_out_without_leaking_stderr(self):
        provider = AgyProvider(bin_path=sys.executable)
        timed_out_proc = MagicMock(
            returncode=1,
            stdout="",
            stderr="Error: print request timed out after 5s (SENSITIVE_DETAIL)",
        )
        with patch("collector.providers.subprocess.run", return_value=timed_out_proc):
            data, err = provider.collect(timeout=5.0)
        self.assertIsNone(data)
        self.assertEqual(err, "agy timed out")
        self.assertNotIn("SENSITIVE_DETAIL", err)

        other_err_proc = MagicMock(returncode=2, stdout="", stderr="invalid flag")
        with patch("collector.providers.subprocess.run", return_value=other_err_proc):
            data, err = provider.collect(timeout=5.0)
        self.assertIsNone(data)
        self.assertEqual(err, "agy returned exit code 2")

    def test_smart_prime_passes_timeout_to_subprocess_with_120_default(self):
        auth = {"expires_at": "2026-01-01T00:05:00Z"}
        now = datetime.datetime(2026, 1, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)
        with patch(
            "collector.smart_prime.subprocess.run",
            return_value=MagicMock(returncode=0),
        ) as run:
            evaluate_smart_prime(
                auth_data=auth,
                active_hours_start="00:00",
                active_hours_end="23:59",
                now=now,
                tz=datetime.timezone.utc,
                grok_bin=sys.executable,
                timeout=3.5,
            )
            self.assertEqual(run.call_args.kwargs.get("timeout"), 3.5)

            evaluate_smart_prime(
                auth_data=auth,
                active_hours_start="00:00",
                active_hours_end="23:59",
                now=now,
                tz=datetime.timezone.utc,
                grok_bin=sys.executable,
            )
            self.assertEqual(run.call_args.kwargs.get("timeout"), 120)


class TestStorageThreadSafety(unittest.TestCase):
    def _run_concurrent(self, db_path):
        storage = QuotaStorage(db_path=db_path)
        errors = []
        base = datetime.datetime(2026, 1, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)

        def worker(worker_id):
            try:
                for index in range(15):
                    moment = base + datetime.timedelta(seconds=worker_id * 100 + index)
                    captured = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
                    storage.record_readings(
                        [
                            {
                                "id": f"bucket-{worker_id}",
                                "remainingPercent": 80.0 - index * 0.5,
                                "usedPercent": 20.0 + index * 0.5,
                                "windowDurationHours": 5.0,
                                "resetsAt": "2026-01-01T05:00:00Z",
                            }
                        ],
                        captured_at=captured,
                    )
                    storage.get_burn_rate_and_projection(
                        bucket_id=f"bucket-{worker_id}",
                        current_used=20.0 + index * 0.5,
                        current_remaining=80.0 - index * 0.5,
                        captured_at_str=captured,
                        resets_at_str="2026-01-01T05:00:00Z",
                        window_hours=5.0,
                    )
                    storage.get_history(limit=5)
                    storage.get_activity_summary(now_iso=captured)
            except Exception as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=3.0)
        self.assertEqual(errors, [])
        for thread in threads:
            self.assertFalse(thread.is_alive())
        self.assertGreater(len(storage.get_history(limit=100)), 0)

    def test_concurrent_access_is_thread_safe_for_memory_and_file_sqlite(self):
        self._run_concurrent(":memory:")
        with tempfile.TemporaryDirectory() as tmpdir:
            self._run_concurrent(os.path.join(tmpdir, "history.db"))


class TestHTTPManualRefreshAsyncPublish(unittest.TestCase):
    def start_server(self, *, start_background_poll=False, config=None):
        server_config = {
            "bearerToken": TOKEN,
            "relayKeyHex": "cd" * 32,
            "gistId": "gist_test",
            "activeHoursStart": "00:00",
            "activeHoursEnd": "23:59",
            "pollIntervalSeconds": 300,
        }
        if config:
            server_config.update(config)
        server = QuotaHTTPServer(
            host="127.0.0.1",
            port=0,
            bearer_token=TOKEN,
            storage=QuotaStorage(db_path=":memory:"),
            config=server_config,
        )
        self.addCleanup(server.shutdown)
        target = server.serve_forever if start_background_poll else server.server.serve_forever
        threading.Thread(target=target, daemon=True).start()
        return server

    def post_refresh(self, server):
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/v1/quota/refresh",
            data=b"{}",
            headers={
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        started = time.monotonic()
        with urllib.request.urlopen(request, timeout=5) as response:
            status = response.status
            payload = json.loads(response.read().decode("utf-8"))
        return status, payload, time.monotonic() - started

    def test_slow_gist_publish_does_not_block_http_response(self):
        server = self.start_server()
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def slow_publish(envelope, gist_id=None):
            entered.set()
            release.wait(timeout=2.0)
            finished.set()
            return {"ok": True}

        try:
            with patch(
                "collector.server.collect_all_quotas", return_value=HTTP_SNAPSHOT
            ), patch(
                "collector.server.publish_to_gist", side_effect=slow_publish
            ) as publish:
                status, payload, elapsed = self.post_refresh(server)
                self.assertEqual(status, 200)
                self.assertEqual(payload, HTTP_SNAPSHOT)
                self.assertLess(elapsed, 0.5, f"refresh blocked for {elapsed:.3f}s")
                self.assertTrue(entered.wait(1.0), "publish_to_gist never started")
                self.assertFalse(finished.is_set(), "publish_to_gist should still be in flight")
        finally:
            release.set()
            finished.wait(timeout=1.0)

        publish.assert_called_once()

    def test_failing_gist_publish_logs_scrubbed_warning_and_returns_200(self):
        server = self.start_server()
        warnings = []
        warning_logged = threading.Event()

        def capture_warning(fmt, *args):
            warnings.append((fmt, args))
            warning_logged.set()

        with patch(
            "collector.server.collect_all_quotas", return_value=HTTP_SNAPSHOT
        ), patch(
            "collector.server.publish_to_gist",
            side_effect=RuntimeError("failure containing synthetic-token-leak"),
        ), patch.object(
            server_module.logger, "warning", side_effect=capture_warning
        ):
            status, payload, elapsed = self.post_refresh(server)
            self.assertEqual(status, 200)
            self.assertEqual(payload, HTTP_SNAPSHOT)
            self.assertLess(elapsed, 0.5)
            self.assertTrue(warning_logged.wait(1.0), "warning was not logged")

        self.assertIn(
            ("Failed to publish relay snapshot: %s", ("RuntimeError",)),
            warnings,
        )
        self.assertNotIn("synthetic-token-leak", repr(warnings))
        self.assertNotIn("synthetic-token-leak", json.dumps(payload))

    def test_in_flight_background_poll_does_not_block_manual_refresh(self):
        server = self.start_server(
            start_background_poll=True,
            config={"pollIntervalSeconds": 0.01},
        )
        background_entered = threading.Event()
        background_release = threading.Event()
        manual_snapshot = {
            "schemaVersion": 1,
            "capturedAt": "2026-01-01T00:00:05Z",
            "providers": [],
            "marker": "manual",
        }
        background_snapshot = {
            "schemaVersion": 1,
            "capturedAt": "2026-01-01T00:00:00Z",
            "providers": [],
            "marker": "background",
        }

        def fake_collect(**kwargs):
            if kwargs.get("manual_refresh"):
                return manual_snapshot
            background_entered.set()
            background_release.wait(timeout=2.0)
            return background_snapshot

        try:
            with patch(
                "collector.server.collect_all_quotas", side_effect=fake_collect
            ), patch("collector.server.publish_to_gist", return_value={"ok": True}):
                self.assertTrue(
                    background_entered.wait(1.0),
                    "background poll did not reach collect_all_quotas",
                )
                status, payload, elapsed = self.post_refresh(server)
                self.assertEqual(status, 200)
                self.assertEqual(payload, manual_snapshot)
                self.assertLess(
                    elapsed,
                    0.5,
                    f"manual refresh blocked behind background poll ({elapsed:.3f}s)",
                )
                background_release.set()
                # Let the older background poll return; it must not clobber the newer snapshot.
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    snapshot = server._state.cached_snapshot
                    if snapshot is not None and snapshot.get("marker") == "manual":
                        break
                    time.sleep(0.01)
                self.assertEqual(server._state.cached_snapshot, manual_snapshot)
        finally:
            background_release.set()

    def test_relay_publish_coalesces_and_enforces_monotonic_ordering(self):
        server = self.start_server()
        first_entered = threading.Event()
        release_first = threading.Event()
        second_done = threading.Event()
        published_timestamps = []

        def fake_publish(envelope, gist_id=None):
            captured_at = envelope.get("capturedAt")
            published_timestamps.append(captured_at)
            if captured_at == "2026-01-01T00:00:01Z":
                first_entered.set()
                release_first.wait(timeout=2.0)
            elif captured_at == "2026-01-01T00:00:03Z":
                second_done.set()
            return {"ok": True}

        snap1 = {"schemaVersion": 1, "capturedAt": "2026-01-01T00:00:01Z", "providers": []}
        snap2 = {"schemaVersion": 1, "capturedAt": "2026-01-01T00:00:02Z", "providers": []}
        snap3 = {"schemaVersion": 1, "capturedAt": "2026-01-01T00:00:03Z", "providers": []}
        stale_snap = {"schemaVersion": 1, "capturedAt": "2026-01-01T00:00:00Z", "providers": []}

        try:
            with patch("collector.server.publish_to_gist", side_effect=fake_publish):
                server._state.schedule_relay_publish(snap1, sequence=1)
                self.assertTrue(first_entered.wait(1.0), "first publish did not start")
                # While #1 is in flight, queue #2 then #3 (coalescing #2 away), then an older #2.
                server._state.schedule_relay_publish(snap2, sequence=2)
                server._state.schedule_relay_publish(snap3, sequence=3)
                server._state.schedule_relay_publish(stale_snap, sequence=2)
                release_first.set()
                self.assertTrue(second_done.wait(1.0), "newest coalesced snapshot did not publish")
                # Give worker a brief moment to settle; stale_snap must never publish after snap3.
                time.sleep(0.05)

            self.assertEqual(
                published_timestamps,
                ["2026-01-01T00:00:01Z", "2026-01-01T00:00:03Z"],
            )
        finally:
            release_first.set()


if __name__ == "__main__":
    unittest.main()
