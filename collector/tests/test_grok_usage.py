"""Tests for Grok official `grok usage --json` collection and Smart Prime pulse (Issue #42)."""
import datetime
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from collector.providers import GrokProvider
from collector.smart_prime import evaluate_smart_prime

CAPTURED_USAGE_JSON = (
    '{"status":"ok","plan":"Premium","period":"weekly",'
    '"usedPercent":27.583965330444205,"resetsAt":"2026-12-20T20:40:39Z",'
    '"payAsYouGo":{"mode":"unlimited","usedCents":0},"partialFailure":null}'
)

CAPTURED_USAGE_FIXTURE = json.loads(CAPTURED_USAGE_JSON)


def _write_stub(tmpdir, name, body):
    path = os.path.join(tmpdir, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, 0o755)
    return path


class TestGrokUsageParser(unittest.TestCase):
    """GrokProvider.parse handles the official `grok usage --json` object."""

    def test_parse_captured_fixture_emits_one_weekly_bucket(self):
        buckets = GrokProvider.parse(CAPTURED_USAGE_FIXTURE)
        self.assertEqual(len(buckets), 1)
        grok = buckets[0]
        self.assertEqual(grok["id"], "grok-weekly-credits")
        self.assertEqual(grok["group"], "Grok Unified")
        self.assertEqual(grok["label"], "Grok Weekly Credits")
        self.assertEqual(grok["windowType"], "weekly")
        self.assertEqual(grok["windowDurationHours"], 168.0)
        self.assertAlmostEqual(grok["usedPercent"], 27.583965330444205, delta=0.1)
        self.assertAlmostEqual(grok["remainingPercent"], 72.4, places=1)
        self.assertEqual(grok["resetsAt"], "2026-12-20T20:40:39Z")
        self.assertEqual(grok["productBreakdown"], [])

    def test_parse_clamps_used_percent_to_0_100(self):
        high = dict(CAPTURED_USAGE_FIXTURE, usedPercent=150.0)
        buckets = GrokProvider.parse(high)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(buckets[0]["usedPercent"], 100.0)
        self.assertEqual(buckets[0]["remainingPercent"], 0.0)

        low = dict(CAPTURED_USAGE_FIXTURE, usedPercent=-5.0)
        buckets = GrokProvider.parse(low)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(buckets[0]["usedPercent"], 0.0)
        self.assertEqual(buckets[0]["remainingPercent"], 100.0)

    def test_parse_rejects_missing_non_numeric_and_bool_used_percent(self):
        self.assertEqual(len(GrokProvider.parse(CAPTURED_USAGE_FIXTURE)), 1)
        for bad in (None, "12.5", True, False, [], {}, float("nan"), float("inf"), float("-inf")):
            with self.subTest(usedPercent=bad):
                fixture = dict(CAPTURED_USAGE_FIXTURE, usedPercent=bad)
                self.assertEqual(GrokProvider.parse(fixture), [])
        missing = {k: v for k, v in CAPTURED_USAGE_FIXTURE.items() if k != "usedPercent"}
        self.assertEqual(GrokProvider.parse(missing), [])

    def test_parse_requires_status_ok(self):
        self.assertEqual(len(GrokProvider.parse(CAPTURED_USAGE_FIXTURE)), 1)
        for status in ("error", "signed_out", "ok_but_partial", None, False):
            with self.subTest(status=status):
                fixture = dict(CAPTURED_USAGE_FIXTURE, status=status)
                self.assertEqual(GrokProvider.parse(fixture), [])

    def test_parse_non_weekly_period_keeps_168h_and_null_resets(self):
        fixture = dict(CAPTURED_USAGE_FIXTURE, period="daily", resetsAt=None)
        buckets = GrokProvider.parse(fixture)
        self.assertEqual(len(buckets), 1)
        self.assertEqual(buckets[0]["windowDurationHours"], 168.0)
        self.assertIsNone(buckets[0]["resetsAt"])

    def test_parse_rejects_non_dict_input(self):
        self.assertEqual(len(GrokProvider.parse(CAPTURED_USAGE_FIXTURE)), 1)
        for raw in (None, [], "json", 3):
            self.assertEqual(GrokProvider.parse(raw), [])

    def test_resolve_grok_bin_prefers_explicit_path(self):
        from collector.smart_prime import resolve_grok_bin

        self.assertEqual(resolve_grok_bin("/synthetic/grok"), "/synthetic/grok")
        with patch("collector.smart_prime.shutil.which", return_value=None), patch(
            "collector.smart_prime.os.path.exists", return_value=False
        ):
            self.assertIsNone(resolve_grok_bin())


class TestGrokUsageCollect(unittest.TestCase):
    """GrokProvider.collect runs `grok usage --json` with sanitized status mapping."""

    def test_collect_success_json_invokes_usage_command(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            argv_file = os.path.join(tmpdir, "argv.txt")
            stub = _write_stub(
                tmpdir,
                "grok-ok",
                "printf '%s\\n' \"$@\" > " + shlex.quote(argv_file) + "\n"
                "cat <<'JSON'\n" + CAPTURED_USAGE_JSON + "\nJSON",
            )
            data, err = GrokProvider(grok_bin=stub).collect()
            with open(argv_file, "r", encoding="utf-8") as handle:
                argv = handle.read().splitlines()
        self.assertIsNone(err)
        self.assertEqual(data["status"], "ok")
        self.assertAlmostEqual(data["usedPercent"], 27.583965330444205, delta=0.1)
        self.assertEqual(argv, ["usage", "--json"])
        self.assertNotIn("-p", argv)

    def test_collect_passes_devnull_stdin_and_60s_timeout(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stub = _write_stub(tmpdir, "grok-stub", "exit 0")
            fake = SimpleNamespace(returncode=0, stdout=CAPTURED_USAGE_JSON, stderr="")
            with patch("collector.providers.subprocess.run", return_value=fake) as run:
                data, err = GrokProvider(grok_bin=stub).collect()
        self.assertIsNone(err)
        self.assertIsInstance(data, dict)
        args, kwargs = run.call_args
        self.assertEqual(args[0], [stub, "usage", "--json"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["timeout"], 60)
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])

    def test_collect_not_signed_in_maps_sign_in_required_without_leaking_stderr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stub = _write_stub(
                tmpdir,
                "grok-signed-out",
                "printf '%s' " + shlex.quote("Error: Not signed in. SENSITIVE_STDERR_MARKER") + " >&2\n"
                "exit 1",
            )
            data, err = GrokProvider(grok_bin=stub).collect()
        self.assertIsNone(data)
        self.assertEqual(err, "sign_in_required")
        self.assertNotIn("SENSITIVE_STDERR_MARKER", err)
        self.assertNotIn("Not signed in", err)

    def test_collect_team_managed_maps_team_managed_without_leaking_stdout(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stub = _write_stub(
                tmpdir,
                "grok-team",
                "printf '%s' " + shlex.quote("Usage limits are managed by your team.\nSENSITIVE_STDOUT_MARKER") + "\n"
                "exit 0",
            )
            data, err = GrokProvider(grok_bin=stub).collect()
        self.assertIsNone(data)
        self.assertEqual(err, "team_managed")
        self.assertNotIn("SENSITIVE_STDOUT_MARKER", err)
        self.assertNotIn("managed by your team", err)

    def test_collect_nonzero_exit_maps_failed_exit_without_leaking_stderr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stub = _write_stub(
                tmpdir,
                "grok-fail",
                "printf '%s' 'SENSITIVE_STDERR_MARKER' >&2\nexit 3",
            )
            data, err = GrokProvider(grok_bin=stub).collect()
        self.assertIsNone(data)
        self.assertEqual(err, "usage_command_failed_exit_3")
        self.assertNotIn("SENSITIVE_STDERR_MARKER", err)

    def test_collect_garbage_stdout_maps_parse_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stub = _write_stub(
                tmpdir,
                "grok-garbage",
                "printf '%s' 'SENSITIVE_STDOUT_MARKER not-json'\nexit 0",
            )
            data, err = GrokProvider(grok_bin=stub).collect()
        self.assertIsNone(data)
        self.assertEqual(err, "parse_error")
        self.assertNotIn("SENSITIVE_STDOUT_MARKER", err)

    def test_collect_non_object_json_stdout_maps_parse_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stub = _write_stub(tmpdir, "grok-array", "printf '%s' '[\"a\"]'\nexit 0")
            data, err = GrokProvider(grok_bin=stub).collect()
        self.assertIsNone(data)
        self.assertEqual(err, "parse_error")

    def test_collect_missing_binary_maps_grok_binary_not_found(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = os.path.join(tmpdir, "missing-grok-binary")
            data, err = GrokProvider(grok_bin=missing).collect()
        self.assertIsNone(data)
        self.assertEqual(err, "grok_binary_not_found")

    def test_collect_timeout_maps_usage_command_timeout(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            stub = _write_stub(tmpdir, "grok-slow", "exit 0")
            with patch(
                "collector.providers.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="grok usage --json", timeout=60),
            ):
                data, err = GrokProvider(grok_bin=stub).collect(timeout=60)
        self.assertIsNone(data)
        self.assertEqual(err, "usage_command_timeout")


class TestGrokSmartPrimeCommand(unittest.TestCase):
    """Smart Prime pulse uses the non-inference `usage --json` command, never `-p`."""

    def test_smart_prime_invokes_usage_json_and_never_prompt(self):
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 14, 0, 0, tzinfo=tz_utc)
        auth = {"expires_at": "2026-11-01T14:10:00Z"}
        with tempfile.TemporaryDirectory() as tmpdir:
            argv_file = os.path.join(tmpdir, "argv.txt")
            stub = _write_stub(
                tmpdir,
                "grok-prime",
                "printf '%s\\n' \"$@\" > " + shlex.quote(argv_file) + "\n"
                "cat <<'JSON'\n" + CAPTURED_USAGE_JSON + "\nJSON",
            )
            res = evaluate_smart_prime(
                auth_data=auth,
                force=True,
                now=now_dt,
                tz=tz_utc,
                grok_bin=stub,
            )
            with open(argv_file, "r", encoding="utf-8") as handle:
                argv = handle.read().splitlines()
        self.assertTrue(res["primed"])
        self.assertEqual(res["reason"], "primed_successfully")
        self.assertFalse(res["signInRequired"])
        self.assertEqual(argv, ["usage", "--json"])
        self.assertNotIn("-p", argv)
        self.assertNotIn("reply with ok", " ".join(argv))

    def test_smart_prime_passes_devnull_stdin(self):
        tz_utc = datetime.timezone.utc
        now_dt = datetime.datetime(2026, 11, 1, 14, 0, 0, tzinfo=tz_utc)
        auth = {"expires_at": "2026-11-01T14:10:00Z"}
        with tempfile.TemporaryDirectory() as tmpdir:
            stub = _write_stub(tmpdir, "grok-prime-stub", "exit 0")
            fake = SimpleNamespace(returncode=0, stdout=CAPTURED_USAGE_JSON, stderr="")
            with patch("collector.smart_prime.subprocess.run", return_value=fake) as run:
                res = evaluate_smart_prime(
                    auth_data=auth,
                    force=True,
                    now=now_dt,
                    tz=tz_utc,
                    grok_bin=stub,
                )
        self.assertTrue(res["primed"])
        args, kwargs = run.call_args
        self.assertEqual(args[0], [stub, "usage", "--json"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
