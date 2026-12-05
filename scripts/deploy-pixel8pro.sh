#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -d "/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home" ]]; then
  export JAVA_HOME="/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home"
fi
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Library/Android/sdk}"
export PATH="${JAVA_HOME:+$JAVA_HOME/bin:}$HOME/.local/bin:$ANDROID_HOME/platform-tools:$PATH"

BUILD_VARIANT="debug"
WIRELESS_PAIR=0
TARGET_DEVICE=""
TARGET_MODE=""
SCREENSHOT_PATH=""

set_target_mode() {
  if [[ -n "$TARGET_MODE" ]]; then
    echo "ERROR: Pass exactly one target; got --$TARGET_MODE and --$1." >&2
    exit 2
  fi
  TARGET_MODE="$1"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --wireless)
      WIRELESS_PAIR=1
      shift
      ;;
    --release)
      BUILD_VARIANT="release"
      shift
      ;;
    --debug)
      BUILD_VARIANT="debug"
      shift
      ;;
    --device|-s)
      [[ $# -ge 2 && -n "$2" ]] || { echo "ERROR: $1 needs a serial." >&2; exit 2; }
      set_target_mode device
      TARGET_DEVICE="$2"
      shift 2
      ;;
    --emulator)
      set_target_mode emulator
      shift
      ;;
    --phone)
      set_target_mode phone
      shift
      ;;
    --screenshot)
      [[ $# -ge 2 && -n "$2" ]] || { echo "ERROR: --screenshot needs an output .png path." >&2; exit 2; }
      SCREENSHOT_PATH="$2"
      shift 2
      ;;
    --help|-h)
      echo "Usage: ./scripts/deploy-pixel8pro.sh (--phone | --emulator | --device <serial>) [--debug|--release] [--screenshot <png>] [--wireless]"
      echo ""
      echo "This script is the only sanctioned way to touch a device. It never guesses a target:"
      echo "exactly one of --phone, --emulator or --device is required."
      echo ""
      echo "Target (required, pick one):"
      echo "  --phone               The single attached physical device (never an emulator-* serial)"
      echo "  --emulator            The single running emulator (never a physical device)"
      echo "  --device, -s <serial> An explicit ADB serial"
      echo ""
      echo "Options:"
      echo "  --debug               Build and deploy debug APK (default)"
      echo "  --release             Build and deploy release APK"
      echo "  --screenshot <png>    Only capture the target's screen to <png>; no build or install"
      echo "  --wireless            Trigger interactive mDNS/Wi-Fi pairing for Pixel 8 Pro"
      echo "  --help, -h            Show this help message"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

if [[ -z "$TARGET_MODE" ]]; then
  echo "ERROR: No target given. Pass exactly one of --phone, --emulator or --device <serial>." >&2
  echo "The script never picks a device on its own: when the emulator exits, the owner's phone" >&2
  echo "may be the only attached device, and an implicit choice would deploy to it." >&2
  exit 2
fi

attached_devices() {
  adb devices | awk 'NR > 1 && $2 == "device" { print $1 }'
}

phone_attached() {
  attached_devices | grep -qvE '^emulator-[0-9]+$'
}

# Detect an expired Wireless ADB TLS pairing: the endpoint still accepts TCP (so it
# looks "reachable"), but the device no longer trusts this Mac's ADB key and adb
# logs SSLV3_ALERT_CERTIFICATE_UNKNOWN. Silently retrying `adb connect` never fixes it.
warn_if_wireless_tls_pairing_expired() {
  local ep="${1:-}"
  local adb_log="${TMPDIR%/}/adb.$(id -u).log"
  if [[ ! -f "$adb_log" ]]; then
    adb_log="/tmp/adb.$(id -u).log"
  fi
  if [[ ! -f "$adb_log" ]]; then
    return 0
  fi
  if tail -n 25 "$adb_log" 2>/dev/null | grep -q "SSLV3_ALERT_CERTIFICATE_UNKNOWN"; then
    echo "==> NOTE: Pixel 8 Pro is reachable at $ep, but Wireless ADB TLS certificate failed (SSLV3_ALERT_CERTIFICATE_UNKNOWN — pairing expired)."
    echo "==> Tap 'Pair device with pairing code' in Developer Options -> Wireless debugging and run: adb pair <ip>:<pairing-port> <6-digit-code>"
  fi
}

auto_connect_wireless_adb() {
  if ! command -v dns-sd >/dev/null 2>&1; then
    return 1
  fi
  echo "==> Discovering paired Wireless ADB service over mDNS (_adb-tls-connect._tcp)..."
  local endpoints
  endpoints="$(python3 - <<'PY'
import re
import subprocess
import sys

def run_cmd(args, timeout=2.0):
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
    return out

browse = run_cmd(["dns-sd", "-B", "_adb-tls-connect._tcp", "local."], timeout=2.0)
instances = []
for line in browse.splitlines():
    if "Add" in line and "_adb-tls-connect._tcp." in line:
        parts = line.split("_adb-tls-connect._tcp.")
        if len(parts) > 1:
            inst = parts[1].strip()
            if inst and inst not in instances:
                instances.append(inst)

ts_ip = None
for ts_bin in ("/Applications/Tailscale.app/Contents/MacOS/Tailscale", "tailscale"):
    try:
        ts_out = subprocess.check_output([ts_bin, "status"], text=True, stderr=subprocess.DEVNULL)
        for line in ts_out.splitlines():
            if "pixel-8-pro" in line.lower() or "android" in line.lower():
                m_ip = re.search(r"\b(100\.\d{1,3}\.\d{1,3}\.\d{1,3})\b", line)
                if m_ip:
                    ts_ip = m_ip.group(1)
                    break
        if ts_ip:
            break
    except Exception:
        pass

for inst in instances:
    lookup = run_cmd(["dns-sd", "-L", inst, "_adb-tls-connect._tcp", "local."], timeout=2.0)
    m = re.search(r"can be reached at\s+([^\s:]+):(\d+)", lookup)
    if not m:
        continue
    host, port = m.group(1), m.group(2)
    addr_out = run_cmd(["dns-sd", "-G", "v4", host], timeout=2.0)
    ip_match = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", addr_out)
    lan_ip = ip_match.group(1) if ip_match else host
    candidates = []
    if lan_ip:
        candidates.append(f"{lan_ip}:{port}")
    if ts_ip:
        candidates.append(f"{ts_ip}:{port}")
    print(" ".join(candidates))
    sys.exit(0)
PY
)"
  if [[ -n "$endpoints" ]]; then
    for ep in $endpoints; do
      echo "==> Connecting to discovered Wireless ADB endpoint ($ep)..."
      adb connect "$ep" >/dev/null 2>&1 || true
      if phone_attached; then
        break
      fi
    done
  fi
  if ! phone_attached; then
    warn_if_wireless_tls_pairing_expired "${ep:-}"
  fi
}

if [[ "$WIRELESS_PAIR" -eq 1 ]]; then
  echo "=== Pixel 8 Pro Wireless ADB Setup ==="
  echo "1. On your Pixel 8 Pro: Settings -> System -> Developer options -> Wireless debugging (toggle ON & tap into it)."
  echo "2. If not yet paired with this Mac, tap 'Pair device with pairing code'."
  read -r -p "Enter Pairing IP:Port (or press Enter if already paired): " PAIR_ADDR
  if [[ -n "$PAIR_ADDR" ]]; then
    read -r -p "Enter 6-digit Wi-Fi pairing code: " PAIR_CODE
    adb pair "$PAIR_ADDR" "$PAIR_CODE"
  fi
  echo "3. Look at the main 'Wireless debugging' screen under 'IP address & Port' (note: this port differs from the pairing port)."
  read -r -p "Enter Connect IP:Port (or press Enter to auto-discover via Bonjour): " CONNECT_ADDR
  if [[ -n "$CONNECT_ADDR" ]]; then
    adb connect "$CONNECT_ADDR"
  else
    auto_connect_wireless_adb || true
  fi
fi

# collect <grep -E|-vE> : fill CANDIDATES with attached serials that match / do not match emulator-N.
collect() {
  CANDIDATES=()
  local dev
  while IFS= read -r dev; do
    [[ -n "$dev" ]] && CANDIDATES+=("$dev")
  done < <(attached_devices | grep "$1" '^emulator-[0-9]+$' || true)
}

pick_one() {
  # pick_one <label> <serial>... : exactly one candidate or a hard error.
  local label="$1"
  shift
  if [[ $# -eq 1 ]]; then
    printf '%s\n' "$1"
    return 0
  fi
  if [[ $# -eq 0 ]]; then
    echo "ERROR: --$label requested but no matching device is attached." >&2
  else
    echo "ERROR: --$label matches several devices ($*); pass --device <serial>." >&2
  fi
  return 1
}

case "$TARGET_MODE" in
  emulator)
    collect -E
    if ! TARGET_DEVICE="$(pick_one emulator ${CANDIDATES[@]+"${CANDIDATES[@]}"})"; then
      echo "Start one first (headless: \"\$ANDROID_HOME/emulator/emulator\" -avd Pixel_8_Pro_Virtual -no-window)." >&2
      exit 1
    fi
    ;;
  phone)
    collect -vE
    if [[ ${#CANDIDATES[@]} -eq 0 ]]; then
      auto_connect_wireless_adb || true
      collect -vE
    fi
    if ! TARGET_DEVICE="$(pick_one phone ${CANDIDATES[@]+"${CANDIDATES[@]}"})"; then
      echo "Pair or connect the phone first: ./scripts/deploy-pixel8pro.sh --phone --wireless" >&2
      exit 1
    fi
    ;;
  device)
    if ! attached_devices | grep -qxF -- "$TARGET_DEVICE"; then
      echo "ERROR: --device $TARGET_DEVICE is not attached in state 'device'." >&2
      adb devices >&2 || true
      exit 1
    fi
    ;;
esac

ADB_TARGET=(-s "$TARGET_DEVICE")

if [[ -n "$SCREENSHOT_PATH" ]]; then
  echo "==> Capturing $TARGET_DEVICE screen to $SCREENSHOT_PATH..."
  adb "${ADB_TARGET[@]}" exec-out screencap -p > "$SCREENSHOT_PATH"
  if [[ ! -s "$SCREENSHOT_PATH" ]]; then
    echo "ERROR: screencap from $TARGET_DEVICE produced an empty file." >&2
    exit 1
  fi
  echo "Done: screenshot of $TARGET_DEVICE saved."
  exit 0
fi

if [[ "$BUILD_VARIANT" == "release" ]]; then
  APK_PATH="app/build/outputs/apk/release/app-release.apk"
  echo "==> Building verified Release APK ($APK_PATH)..."
  ./gradlew assembleRelease
else
  APK_PATH="app/build/outputs/apk/debug/app-debug.apk"
  # Always rebuild at HEAD: reusing an existing APK can silently ship an old build.
  echo "==> Building Debug APK at HEAD ($APK_PATH)..."
  "${AQM_GRADLEW:-./gradlew}" --no-daemon assembleDebug
fi

APP_ID="com.aiquotamonitor"
# Match app/build.gradle.kts exactly: it takes the first 4 hex chars. `--short=4` is only a
# minimum and grows on a prefix collision, so it must not be used here.
EXPECTED_VERSION_NAME="1.1.0-$(git rev-parse HEAD | cut -c1-4)"

echo "==> Deploying to target device: $TARGET_DEVICE"

echo "==> Installing $APK_PATH onto $TARGET_DEVICE..."
adb "${ADB_TARGET[@]}" install -r "$APK_PATH"

# Prove the install took: the installed versionName must embed HEAD's short SHA.
INSTALLED_VERSION_NAME="$(adb "${ADB_TARGET[@]}" shell dumpsys package "$APP_ID" \
  | tr -d '\r' | sed -n 's/^[[:space:]]*versionName=//p' | head -n 1)"
if [[ "$INSTALLED_VERSION_NAME" != "$EXPECTED_VERSION_NAME" ]]; then
  echo "ERROR: $TARGET_DEVICE has versionName '${INSTALLED_VERSION_NAME:-<none>}', expected '$EXPECTED_VERSION_NAME' (HEAD). The new build is NOT installed." >&2
  exit 1
fi
echo "==> Verified installed version: $INSTALLED_VERSION_NAME"

echo "==> Launching AI Quota Monitor (MainActivity)..."
adb "${ADB_TARGET[@]}" shell am start -n "$APP_ID/.ui.MainActivity"

APP_PID=""
for _ in $(seq 1 "${AQM_LAUNCH_WAIT_SECONDS:-10}"); do
  APP_PID="$(adb "${ADB_TARGET[@]}" shell pidof "$APP_ID" 2>/dev/null | tr -d '\r' || true)"
  [[ -n "$APP_PID" ]] && break
  sleep 1
done
if [[ -z "$APP_PID" ]]; then
  echo "ERROR: $APP_ID is not running on $TARGET_DEVICE after launch (crashed on start?). Check: adb -s $TARGET_DEVICE logcat -b crash -d" >&2
  exit 1
fi
echo "Done: $INSTALLED_VERSION_NAME running on $TARGET_DEVICE (pid $APP_PID)."
