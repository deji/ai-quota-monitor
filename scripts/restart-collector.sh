#!/usr/bin/env bash
# Restart the Mac collector LaunchAgent on the latest origin/main and prove it is healthy.
#
# The LaunchAgent runs from its own checkout (the plist's WorkingDirectory), not
# from whichever worktree merged the change. A bare `launchctl kickstart` therefore
# restarts whatever code that checkout last had. This script fast-forwards that
# checkout first, then restarts the agent and checks /v1/health.
#
# Test overrides: AQM_LAUNCH_AGENT_PLIST, AQM_LAUNCHCTL, AQM_HEALTH_URL,
# AQM_HEALTH_WAIT_SECONDS.
set -euo pipefail

LABEL="com.aiquotamonitor.collector"
PLIST="${AQM_LAUNCH_AGENT_PLIST:-$HOME/Library/LaunchAgents/$LABEL.plist}"
LAUNCHCTL="${AQM_LAUNCHCTL:-launchctl}"
WAIT_SECONDS="${AQM_HEALTH_WAIT_SECONDS:-20}"

die() { echo "ERROR: $*" >&2; exit 1; }

[[ -f "$PLIST" ]] || die "LaunchAgent plist not found ($PLIST). Install it with: python3 -m collector install-launchd"

# plistlib, not plutil: plutil exists only on macOS, and the tests run on Linux CI too.
CHECKOUT="$(python3 -c 'import plistlib, sys; print(plistlib.load(open(sys.argv[1], "rb")).get("WorkingDirectory", ""))' "$PLIST" 2>/dev/null || true)"
if [[ -z "$CHECKOUT" ]] || ! git -C "$CHECKOUT" rev-parse --git-dir >/dev/null 2>&1; then
  die "LaunchAgent WorkingDirectory is not a git checkout."
fi

BRANCH="$(git -C "$CHECKOUT" branch --show-current)"
[[ "$BRANCH" == "main" ]] || die "collector checkout is on '${BRANCH:-detached HEAD}', not main; refusing to restart it on unmerged code."
git -C "$CHECKOUT" diff --quiet HEAD -- \
  || die "collector checkout has uncommitted tracked changes; refusing to fast-forward over them."

echo "==> Fast-forwarding collector checkout to origin/main..."
git -C "$CHECKOUT" fetch --quiet origin main
git -C "$CHECKOUT" merge --quiet --ff-only origin/main \
  || die "collector checkout cannot fast-forward to origin/main (local commits?)."
SHA="$(git -C "$CHECKOUT" rev-parse --short HEAD)"

echo "==> Restarting $LABEL at $SHA..."
"$LAUNCHCTL" kickstart -k "gui/$(id -u)/$LABEL"

health_urls() {
  if [[ -n "${AQM_HEALTH_URL:-}" ]]; then
    echo "$AQM_HEALTH_URL"
    return
  fi
  local pid
  pid="$("$LAUNCHCTL" print "gui/$(id -u)/$LABEL" 2>/dev/null | awk '/^[[:space:]]*pid = /{print $3; exit}')"
  [[ -n "$pid" ]] || return 0
  lsof -nP -a -p "$pid" -iTCP -sTCP:LISTEN 2>/dev/null \
    | awk 'NR>1{addr=$9; sub(/^\*:/, "127.0.0.1:", addr); sub(/^\[::\]:/, "[::1]:", addr); print "http://" addr "/v1/health"}'
}

for _ in $(seq 1 "$WAIT_SECONDS"); do
  while IFS= read -r url; do
    [[ -n "$url" ]] || continue
    if [[ "$(curl -s -o /dev/null -m 3 -w '%{http_code}' "$url" || true)" == "200" ]]; then
      echo "Done: collector healthy at $SHA ($url)."
      exit 0
    fi
  done < <(health_urls)
  sleep 1
done
die "collector did not report healthy on /v1/health within ${WAIT_SECONDS}s after restart (check ~/Library/Logs/ai-quota-monitor/)."
