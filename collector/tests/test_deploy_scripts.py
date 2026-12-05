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
# Stub adb: one emulator, a configurable installed version and app pid.
echo "$*" >> "$STUB_LOG"
if [[ "$1" == "-s" ]]; then shift 2; fi
case "$1" in
  devices) printf 'List of devices attached\\nemulator-5554\\tdevice\\n' ;;
  install) echo Success ;;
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


class DeployScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        tools = os.path.join(root, "sdk", "platform-tools")
        os.makedirs(tools)
        _write_exec(os.path.join(tools, "adb"), ADB_STUB)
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
            "STUB_LOG": self.adb_log,
            "STUB_VERSION": self.expected_version,
            "STUB_PID": "4242",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def _deploy(self, **overrides):
        env = {**self.env, **overrides}
        return subprocess.run(
            ["bash", DEPLOY, "--device", "emulator-5554"],
            env=env, capture_output=True, text=True, timeout=60,
        )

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
