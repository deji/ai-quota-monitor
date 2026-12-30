"""Behaviour tests for the deploy and collector-restart scripts (issue #33).

Both scripts must prove the new build is running rather than trusting that a
step "succeeded". They are driven here with stub binaries (adb, gradlew,
launchctl), throwaway git repositories and a local HTTP stub, so nothing touches
a real device, LaunchAgent or the owner's checkout.
"""
import http.server
import os
import plistlib
import stat
import subprocess
import tempfile
import threading
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEPLOY = os.path.join(REPO_ROOT, "scripts", "deploy-pixel8pro.sh")
RESTART = os.path.join(REPO_ROOT, "scripts", "restart-collector.sh")

GIT_ENV = {
    "GIT_AUTHOR_NAME": "t3-code",
    "GIT_AUTHOR_EMAIL": "t3-code@bots.invalid",
    "GIT_COMMITTER_NAME": "t3-code",
    "GIT_COMMITTER_EMAIL": "t3-code@bots.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}

ADB_STUB = """#!/usr/bin/env bash
# Stub adb: configurable attached devices (STUB_DEVICES, space-separated), installed
# version and app pid.
echo "$*" >> "$STUB_LOG"
if [[ "$1" == "-s" ]]; then shift 2; fi
case "$1" in
  devices)
    echo "List of devices attached"
    for dev in ${STUB_DEVICES-emulator-5554}; do printf '%s\\tdevice\\n' "$dev"; done
    if [[ -e "$STUB_LOG.connected" ]]; then
      printf '%s\\tdevice\\n' "${STUB_CONNECTED_SERIAL:-phone-fixture-serial}"
    fi ;;
  connect)
    if [[ -n "${AQM_ADB_LOG:-}" && "${STUB_TLS_EXPIRED_PREFIX:-}" != "" && "$2" == "${STUB_TLS_EXPIRED_PREFIX}"* ]]; then
      echo "adb: failed to connect to '$2': SSLV3_ALERT_CERTIFICATE_UNKNOWN" >> "$AQM_ADB_LOG"
    elif [[ -n "${AQM_ADB_LOG:-}" && ( "${STUB_NO_ROUTE_ALWAYS:-0}" == "1" || ( "${STUB_NO_ROUTE_UNTIL_RESTART:-0}" == "1" && ! -e "$STUB_LOG.restarted" ) ) ]]; then
      echo "adb: failed to connect: $2: No route to host" >> "$AQM_ADB_LOG"
    else
      if [[ "${STUB_CONNECT_ATTACHES_PHONE:-0}" == "1" || ( "${STUB_CONNECT_ATTACHES_PHONE_AFTER_RESTART:-0}" == "1" && -e "$STUB_LOG.restarted" ) ]]; then
        : > "$STUB_LOG.connected"
      fi
    fi
    if [[ -n "${AQM_ADB_LOG:-}" && "${STUB_TLS_EXPIRED:-0}" == "1" ]]; then
      echo "adb: failed to connect to '$2': SSLV3_ALERT_CERTIFICATE_UNKNOWN" >> "$AQM_ADB_LOG"
    fi ;;
  kill-server)
    touch "$STUB_LOG.restarted" ;;
  start-server) echo "adb server started" ;;
  pair)
    if [[ "${STUB_PAIR_NO_ROUTE:-0}" == "1" ]]; then
      if [[ -n "${AQM_ADB_LOG:-}" ]]; then
        echo "adb: failed to pair: $2: No route to host" >> "$AQM_ADB_LOG"
      fi
      exit 1
    fi
    echo "Successfully paired to $2" ;;
  install) echo Success ;;
  exec-out) printf 'PNGDATA' ;;
  shell)
    case "$2" in
      dumpsys) printf '    versionCode=1 minSdk=34\\r\\n    versionName=%s\\r\\n' "$STUB_VERSION" ;;
      am) echo "Starting: Intent" ;;
      # Like Android, pidof exits 1 when the process is not running.
      pidof) if [[ -n "${STUB_PID:-}" ]]; then printf '%s\\r\\n' "$STUB_PID"; else exit 1; fi ;;
    esac ;;
esac
exit 0
"""


def _write_exec(path: str, body: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _git(cwd: str, *args: str) -> str:
    env = {**os.environ, **GIT_ENV}
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        cwd=cwd, env=env, check=True, capture_output=True, text=True,
    ).stdout.strip()


class _DeployFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        tools = os.path.join(root, "sdk", "platform-tools")
        self.tools = tools
        os.makedirs(tools)
        _write_exec(os.path.join(tools, "adb"), ADB_STUB)
        # Keep wireless discovery hermetic on macOS: the script puts platform-tools first
        # on PATH, so this stub shadows /usr/bin/dns-sd and finds no phone.
        _write_exec(os.path.join(tools, "dns-sd"), "#!/usr/bin/env bash\nexit 1\n")
        self.gradle_log = os.path.join(root, "gradle.log")
        self.gradlew = os.path.join(root, "gradlew")
        _write_exec(self.gradlew, f'#!/usr/bin/env bash\necho "$*" >> "{self.gradle_log}"\n')
        self.adb_log = os.path.join(root, "adb.log")
        head = _git(REPO_ROOT, "rev-parse", "HEAD")[:4]  # same rule as app/build.gradle.kts
        self.expected_version = f"1.1.0-{head}"
        self.env = {
            **os.environ,
            "ANDROID_HOME": os.path.join(root, "sdk"),
            "AQM_GRADLEW": self.gradlew,
            "AQM_LAUNCH_WAIT_SECONDS": "1",
            "AQM_TAILSCALE_BIN": "",
            "STUB_LOG": self.adb_log,
            "STUB_VERSION": self.expected_version,
            "STUB_PID": "4242",
        }

    def _stub_dns_sd_endpoint(self, ip: str = "192.0.2.10", port: str = "41555") -> None:
        body = (
            "#!/usr/bin/env bash\n"
            "case \"$1\" in\n"
            "  -B) echo \"12:00:00.000  Add        2 10 local.  _adb-tls-connect._tcp.  fixture-instance\" ;;\n"
            f"  -L) echo \"fixture-instance  _adb-tls-connect._tcp local.  can be reached at fixture-phone.local.:{port}\" ;;\n"
            f"  -G) echo \"fixture-phone.local. {ip}\" ;;\n"
            "  *) exit 1 ;;\n"
            "esac\n"
        )
        _write_exec(os.path.join(self.tools, "dns-sd"), body)

    def tearDown(self):
        self.tmp.cleanup()

    def _deploy(self, *args, **overrides):
        env = {**self.env, **overrides}
        return subprocess.run(
            ["bash", DEPLOY, *(args or ("--device", "emulator-5554"))],
            env=env, capture_output=True, text=True, timeout=60,
        )

    def _adb_calls(self) -> str:
        if not os.path.exists(self.adb_log):
            return ""
        with open(self.adb_log, encoding="utf-8") as fh:
            return fh.read()

    def _gradle_ran(self) -> bool:
        return os.path.exists(self.gradle_log)


class DeployScriptTest(_DeployFixture):

    def test_matching_version_and_running_app_passes(self):
        result = self._deploy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"Verified installed version: {self.expected_version}", result.stdout)
        self.assertIn("pid 4242", result.stdout)

    def test_always_rebuilds_debug_apk_at_head(self):
        result = self._deploy()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with open(self.gradle_log, encoding="utf-8") as fh:
            self.assertIn("assembleDebug", fh.read())

    def test_stale_installed_version_fails(self):
        result = self._deploy(STUB_VERSION="1.1.0-0000")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("NOT installed", result.stderr)
        with open(self.adb_log, encoding="utf-8") as fh:
            self.assertNotIn("am start", fh.read(), "must not launch an unverified build")

    def test_app_not_running_after_launch_fails(self):
        result = self._deploy(STUB_PID="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not running", result.stderr)


class DeployTargetingTest(_DeployFixture):
    """Issue #38: the script is the only device entry point and never guesses a target.

    The incident: the headless emulator exited, the owner's phone (wireless adb) became
    the only attached device, and an untargeted install landed on it.
    """

    PHONE = "phone-fixture-serial"

    def _installed_on(self) -> list:
        return [line.split()[1] for line in self._adb_calls().splitlines()
                if line.startswith("-s ") and " install " in f" {line} "]

    def test_no_target_flag_is_refused_even_with_one_device(self):
        result = self._deploy("--debug", STUB_DEVICES=self.PHONE)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("No target given", result.stderr)
        self.assertEqual(self._installed_on(), [])
        self.assertFalse(self._gradle_ran(), "must fail before building")

    def test_emulator_flag_never_falls_back_to_the_phone(self):
        result = self._deploy("--emulator", STUB_DEVICES=self.PHONE)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no matching device", result.stderr)
        self.assertEqual(self._installed_on(), [])

    def test_emulator_flag_picks_the_emulator_when_both_attached(self):
        result = self._deploy("--emulator", STUB_DEVICES=f"{self.PHONE} emulator-5554")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self._installed_on(), ["emulator-5554"])

    def test_phone_flag_never_picks_an_emulator(self):
        result = self._deploy("--phone", STUB_DEVICES="emulator-5554")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._installed_on(), [])

    def test_phone_flag_picks_the_phone_when_both_attached(self):
        result = self._deploy("--phone", STUB_DEVICES=f"emulator-5554 {self.PHONE}")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self._installed_on(), [self.PHONE])

    def test_two_target_flags_are_refused(self):
        result = self._deploy("--emulator", "--phone", STUB_DEVICES="emulator-5554")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("exactly one target", result.stderr)
        self.assertEqual(self._installed_on(), [])

    def test_wireless_without_target_fails_before_prompting(self):
        result = subprocess.run(
            ["bash", DEPLOY, "--wireless"], env={**self.env, "STUB_DEVICES": ""},
            input="", capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Wireless ADB Setup", result.stdout)

    def test_phone_discovery_is_not_satisfied_by_an_attached_emulator(self):
        # A running emulator must not count as "the phone connected": the expired-pairing
        # diagnostic still has to fire when only the emulator answers and the probe's
        # newly appended adb log lines report the TLS alert.
        self._stub_dns_sd_endpoint()
        adb_log = os.path.join(self.tmp.name, f"adb.{os.getuid()}.log")
        result = self._deploy(
            "--phone", STUB_DEVICES="emulator-5554", AQM_ADB_LOG=adb_log,
            STUB_TLS_EXPIRED="1",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Connecting to discovered Wireless ADB endpoint (192.0.2.10:41555)", result.stdout)
        self.assertIn("pairing expired", result.stdout)
        self.assertEqual(self._installed_on(), [])

    def test_two_emulators_are_ambiguous(self):
        result = self._deploy("--emulator", STUB_DEVICES="emulator-5554 emulator-5556")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("several devices", result.stderr)
        self.assertEqual(self._installed_on(), [])

    def test_explicit_device_must_be_attached(self):
        result = self._deploy("--device", "emulator-5554", STUB_DEVICES=self.PHONE)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not attached", result.stderr)
        self.assertEqual(self._installed_on(), [])

    def test_screenshot_targets_the_emulator_without_building(self):
        out = os.path.join(self.tmp.name, "shot.png")
        result = self._deploy("--emulator", "--screenshot", out, STUB_DEVICES=f"{self.PHONE} emulator-5554")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with open(out, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "PNGDATA")
        self.assertIn("-s emulator-5554 exec-out screencap -p", self._adb_calls())
        self.assertEqual(self._installed_on(), [])
        self.assertFalse(self._gradle_ran(), "a screenshot must not rebuild")

    def test_screenshot_with_only_the_phone_is_refused(self):
        out = os.path.join(self.tmp.name, "shot.png")
        result = self._deploy("--emulator", "--screenshot", out, STUB_DEVICES=self.PHONE)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("screencap", self._adb_calls())


class WirelessPairingTest(_DeployFixture):
    """Issue #46: a stale adb server without macOS Local Network access logs
    `No route to host` and makes `adb pair` burn single-use pairing codes with a
    protocol fault. The script restarts it once when a plain socket still answers.
    """

    PAIR_ADDR = "192.0.2.10:37001"
    CODE = "123456"

    def setUp(self):
        super().setUp()
        root = self.tmp.name
        self.server_log = os.path.join(root, "adb-server.log")
        self.probe_reachable = os.path.join(root, "tcp-probe-reachable")
        self.probe_unreachable = os.path.join(root, "tcp-probe-unreachable")
        self.probe_ehostunreach = os.path.join(root, "tcp-probe-ehostunreach")
        self.arp_resolves = os.path.join(root, "arp-resolves")
        _write_exec(self.probe_reachable, "#!/usr/bin/env bash\nexit 0\n")
        _write_exec(self.probe_unreachable, "#!/usr/bin/env bash\nexit 1\n")
        _write_exec(self.probe_ehostunreach, "#!/usr/bin/env bash\nexit 3\n")
        _write_exec(self.arp_resolves, "#!/usr/bin/env bash\nexit 0\n")

    def _wireless(self, **overrides):
        env = {
            **self.env,
            "AQM_ADB_LOG": self.server_log,
            "AQM_TCP_PROBE": self.probe_reachable,
            **overrides,
        }
        stdin = f"{self.PAIR_ADDR}\n{self.CODE}\n\n"
        return subprocess.run(
            ["bash", DEPLOY, "--wireless", "--device", "emulator-5554"],
            env=env, input=stdin, capture_output=True, text=True, timeout=60,
        )

    def _calls(self):
        return [line.strip() for line in self._adb_calls().splitlines()]

    def test_no_route_with_reachable_probe_restarts_adb_once_and_pairs_afterward(self):
        result = self._wireless(STUB_NO_ROUTE_UNTIL_RESTART="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self._calls()
        self.assertEqual(calls.count("kill-server"), 1, calls)
        self.assertEqual(calls.count("start-server"), 1, calls)
        pair_calls = [c for c in calls if c.startswith(f"pair {self.PAIR_ADDR} {self.CODE}")]
        self.assertEqual(len(pair_calls), 1, calls)
        self.assertLess(calls.index("start-server"), calls.index(pair_calls[0]), calls)
        self.assertIn("Restarting adb server once", result.stdout)

    def test_present_route_does_not_restart_adb_and_pairs(self):
        result = self._wireless()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self._calls()
        self.assertNotIn("kill-server", calls)
        self.assertIn(f"pair {self.PAIR_ADDR} {self.CODE}", calls)

    def test_pairing_port_is_never_probed_with_adb_connect(self):
        # Issue #67: adb retries a connect to the pairing port until the phone closes
        # the pairing dialog, so the single-use code is wasted.
        result = self._wireless()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(f"connect {self.PAIR_ADDR}", self._calls())

    def test_persistent_no_route_fails_before_prompting_for_code_or_pairing(self):
        result = self._wireless(STUB_NO_ROUTE_ALWAYS="1")
        self.assertNotEqual(result.returncode, 0)
        calls = self._calls()
        self.assertEqual(calls.count("kill-server"), 1, calls)
        self.assertFalse(any(c.startswith("pair ") for c in calls), calls)
        self.assertIn("Local Network", result.stderr)
        self.assertNotIn("6-digit", result.stdout)

    def test_stale_no_route_line_from_before_the_probe_is_ignored(self):
        # Only lines the probe itself appends count: an old block already fixed must not
        # trigger a restart.
        with open(self.server_log, "w", encoding="utf-8") as fh:
            fh.write("connect failed: No route to host\n")
        result = self._wireless()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self._calls()
        self.assertNotIn("kill-server", calls)
        self.assertIn(f"pair {self.PAIR_ADDR} {self.CODE}", calls)

    def test_no_route_with_unreachable_probe_does_not_restart(self):
        result = self._wireless(
            STUB_NO_ROUTE_UNTIL_RESTART="1", AQM_TCP_PROBE=self.probe_unreachable,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self._calls()
        self.assertNotIn("kill-server", calls)
        self.assertIn(f"pair {self.PAIR_ADDR} {self.CODE}", calls)

    def test_no_route_with_ehostunreach_probe_and_arp_resolved_fails_without_pairing(self):
        result = self._wireless(
            STUB_NO_ROUTE_ALWAYS="1",
            AQM_TCP_PROBE=self.probe_ehostunreach,
            AQM_ARP_PROBE=self.arp_resolves,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("System Settings -> Privacy & Security -> Local Network", result.stderr)
        self.assertIn("No pairing code was used", result.stderr)
        calls = self._calls()
        self.assertNotIn("kill-server", calls)
        self.assertNotIn("start-server", calls)
        self.assertFalse(any(c.startswith("pair ") for c in calls), calls)
        combined = result.stdout + result.stderr
        self.assertNotIn("6-digit", combined)
        self.assertNotIn("pairing expired", combined)

    def test_pair_failure_with_new_no_route_log_prints_local_network_hint(self):
        result = self._wireless(STUB_PAIR_NO_ROUTE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("System Settings -> Privacy & Security -> Local Network", result.stderr)
        calls = self._calls()
        self.assertEqual(calls.count(f"pair {self.PAIR_ADDR} {self.CODE}"), 1, calls)

    def test_pairing_prompt_mentions_pairing_dialog(self):
        with open(DEPLOY, encoding="utf-8") as fh:
            script = fh.read()
        self.assertIn("pairing dialog", script)
        self.assertNotIn("Enter Pairing IP:Port", script)


class AutoConnectLocalNetworkTest(_DeployFixture):
    """Issue #30: --phone auto-connect distinguishes macOS Local Network blocks
    (shell-blocked EHOSTUNREACH or a stale adb server) from an expired TLS pairing,
    inspecting only log lines appended by the current connect attempt.
    """

    ENDPOINT = "192.0.2.10:41555"

    def setUp(self):
        super().setUp()
        root = self.tmp.name
        self.server_log = os.path.join(root, "adb-server.log")
        self.probe_reachable = os.path.join(root, "tcp-probe-reachable")
        self.probe_ehostunreach = os.path.join(root, "tcp-probe-ehostunreach")
        self.arp_resolves = os.path.join(root, "arp-resolves")
        _write_exec(self.probe_reachable, "#!/usr/bin/env bash\nexit 0\n")
        _write_exec(self.probe_ehostunreach, "#!/usr/bin/env bash\nexit 3\n")
        _write_exec(self.arp_resolves, "#!/usr/bin/env bash\nexit 0\n")
        self._stub_dns_sd_endpoint()

    def _calls(self):
        return [line.strip() for line in self._adb_calls().splitlines()]

    def _phone(self, **overrides):
        env = {
            "AQM_ADB_LOG": self.server_log,
            "STUB_DEVICES": "",
            **overrides,
        }
        return self._deploy("--phone", **env)

    def test_auto_connect_shell_blocked_ehostunreach_reports_local_network_not_expired_pairing(self):
        with open(self.server_log, "w", encoding="utf-8") as fh:
            fh.write("SSLV3_ALERT_CERTIFICATE_UNKNOWN\n")
        result = self._phone(
            STUB_NO_ROUTE_ALWAYS="1",
            AQM_TCP_PROBE=self.probe_ehostunreach,
            AQM_ARP_PROBE=self.arp_resolves,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"Connecting to discovered Wireless ADB endpoint ({self.ENDPOINT})", result.stdout)
        self.assertIn("System Settings -> Privacy & Security -> Local Network", result.stderr)
        self.assertIn("even though ARP resolves it", result.stderr)
        combined = result.stdout + result.stderr
        self.assertNotIn("pairing expired", combined)
        calls = self._calls()
        self.assertNotIn("kill-server", calls)
        self.assertNotIn("start-server", calls)
        self.assertNotIn(" install ", f" {self._adb_calls()} ")
        self.assertFalse(self._gradle_ran())

    def test_auto_connect_restarts_adb_once_and_connects_after_stale_server(self):
        result = self._phone(
            STUB_NO_ROUTE_UNTIL_RESTART="1",
            STUB_CONNECT_ATTACHES_PHONE_AFTER_RESTART="1",
            AQM_TCP_PROBE=self.probe_reachable,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self._calls()
        self.assertEqual(calls.count("kill-server"), 1, calls)
        self.assertEqual(calls.count("start-server"), 1, calls)
        self.assertIn("Restarting adb server once", result.stdout)
        self.assertIn("-s phone-fixture-serial install", self._adb_calls())
        self.assertNotIn("pairing expired", result.stdout + result.stderr)

    def test_auto_connect_persistent_no_route_after_restart_fails_with_local_network_hint(self):
        result = self._phone(
            STUB_NO_ROUTE_ALWAYS="1",
            AQM_TCP_PROBE=self.probe_reachable,
        )
        self.assertNotEqual(result.returncode, 0)
        calls = self._calls()
        self.assertEqual(calls.count("kill-server"), 1, calls)
        self.assertEqual(calls.count("start-server"), 1, calls)
        self.assertIn("System Settings -> Privacy & Security -> Local Network", result.stderr)
        combined = result.stdout + result.stderr
        self.assertNotIn("pairing expired", combined)
        self.assertNotIn(" install ", f" {self._adb_calls()} ")
        self.assertFalse(self._gradle_ran())

    def test_auto_connect_stale_tls_log_without_new_alert_does_not_report_expired_pairing(self):
        with open(self.server_log, "w", encoding="utf-8") as fh:
            fh.write("SSLV3_ALERT_CERTIFICATE_UNKNOWN\n")
        result = self._phone(AQM_TCP_PROBE=self.probe_reachable)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"Connecting to discovered Wireless ADB endpoint ({self.ENDPOINT})", result.stdout)
        combined = result.stdout + result.stderr
        self.assertNotIn("pairing expired", combined)
        self.assertIn("Pair or connect the phone first", result.stderr)
        self.assertNotIn(" install ", f" {self._adb_calls()} ")
        self.assertFalse(self._gradle_ran())

    def test_auto_connect_real_arp_parses_macos_unpadded_mac_and_rejects_incomplete(self):
        # Exercise real arp_has_host parsing via a stub arp on PATH (no AQM_ARP_PROBE).
        arp_stub = os.path.join(self.tools, "arp")
        _write_exec(arp_stub, "#!/usr/bin/env bash\necho '? (192.0.2.10) at a:b:c:d:e:f on en0 ifscope [ethernet]'\n")
        resolved = self._phone(
            STUB_NO_ROUTE_ALWAYS="1",
            AQM_TCP_PROBE=self.probe_ehostunreach,
        )
        self.assertNotEqual(resolved.returncode, 0)
        self.assertIn("even though ARP resolves it", resolved.stderr)
        self.assertIn("System Settings -> Privacy & Security -> Local Network", resolved.stderr)

        _write_exec(arp_stub, "#!/usr/bin/env bash\necho '? (192.0.2.10) at (incomplete) on en0 ifscope [ethernet]'\n")
        unresolved = self._phone(
            STUB_NO_ROUTE_ALWAYS="1",
            AQM_TCP_PROBE=self.probe_ehostunreach,
        )
        self.assertNotEqual(unresolved.returncode, 0)
        self.assertIn("ARP did not resolve it", unresolved.stderr)
        self.assertIn("System Settings -> Privacy & Security -> Local Network", unresolved.stderr)

    def test_auto_connect_tailscale_tls_alert_is_not_masked_by_lan_no_route(self):
        ts_stub = os.path.join(self.tmp.name, "tailscale")
        _write_exec(ts_stub, "#!/usr/bin/env bash\necho '100.64.0.10  pixel-8-pro  user  android  -'\n")
        result = self._phone(
            STUB_NO_ROUTE_ALWAYS="1",
            STUB_TLS_EXPIRED_PREFIX="100.64.0.10:",
            AQM_TAILSCALE_BIN=ts_stub,
            AQM_TCP_PROBE=self.probe_ehostunreach,
            AQM_ARP_PROBE=self.arp_resolves,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pairing expired", result.stdout)
        self.assertIn("100.64.0.10:41555", result.stdout)
        self.assertNotIn("blocking this shell", result.stderr)


class _HealthHandler(http.server.BaseHTTPRequestHandler):
    status = 200

    def do_GET(self):  # noqa: N802 (http.server API)
        self.send_response(type(self).status)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *_args):
        pass


class RestartCollectorScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        origin = os.path.join(root, "origin.git")
        seed = os.path.join(root, "seed")
        self.checkout = os.path.join(root, "checkout")
        _git(root, "init", "--quiet", "--bare", "-b", "main", origin)
        _git(root, "clone", "--quiet", origin, seed)
        _git(seed, "checkout", "--quiet", "-b", "main")
        with open(os.path.join(seed, "app.txt"), "w", encoding="utf-8") as fh:
            fh.write("v1\n")
        _git(seed, "add", "app.txt")
        _git(seed, "commit", "--quiet", "-m", "v1")
        _git(seed, "push", "--quiet", "origin", "main")
        _git(root, "clone", "--quiet", origin, self.checkout)
        # A newer merge lands on origin/main after the collector checkout was cloned.
        with open(os.path.join(seed, "app.txt"), "w", encoding="utf-8") as fh:
            fh.write("v2\n")
        _git(seed, "commit", "--quiet", "-am", "v2")
        _git(seed, "push", "--quiet", "origin", "main")
        self.origin_head = _git(seed, "rev-parse", "HEAD")

        self.plist = os.path.join(root, "agent.plist")
        with open(self.plist, "wb") as fh:
            plistlib.dump({"Label": "com.aiquotamonitor.collector", "WorkingDirectory": self.checkout}, fh)
        self.launchctl_log = os.path.join(root, "launchctl.log")
        self.launchctl = os.path.join(root, "launchctl")
        _write_exec(self.launchctl, f'#!/usr/bin/env bash\necho "$*" >> "{self.launchctl_log}"\n')

        _HealthHandler.status = 200
        self.server = http.server.HTTPServer(("127.0.0.1", 0), _HealthHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.env = {
            **os.environ,
            **GIT_ENV,
            "AQM_LAUNCH_AGENT_PLIST": self.plist,
            "AQM_LAUNCHCTL": self.launchctl,
            "AQM_HEALTH_URL": f"http://127.0.0.1:{self.server.server_port}/v1/health",
            "AQM_HEALTH_WAIT_SECONDS": "2",
        }

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _restart(self):
        return subprocess.run(["bash", RESTART], env=self.env, capture_output=True, text=True, timeout=60)

    def _kickstarted(self) -> bool:
        if not os.path.exists(self.launchctl_log):
            return False
        with open(self.launchctl_log, encoding="utf-8") as fh:
            return "kickstart -k" in fh.read()

    def test_fast_forwards_checkout_then_restarts_and_checks_health(self):
        result = self._restart()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(_git(self.checkout, "rev-parse", "HEAD"), self.origin_head)
        self.assertTrue(self._kickstarted())
        self.assertIn("collector healthy", result.stdout)

    def test_dirty_checkout_is_refused(self):
        with open(os.path.join(self.checkout, "app.txt"), "w", encoding="utf-8") as fh:
            fh.write("local edit\n")
        result = self._restart()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted tracked changes", result.stderr)
        self.assertFalse(self._kickstarted())

    def test_non_main_branch_is_refused(self):
        _git(self.checkout, "checkout", "--quiet", "-b", "feature")
        result = self._restart()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not main", result.stderr)
        self.assertFalse(self._kickstarted())

    def test_unhealthy_collector_fails(self):
        _HealthHandler.status = 500
        result = self._restart()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not report healthy", result.stderr)


if __name__ == "__main__":
    unittest.main()
