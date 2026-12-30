# AI Quota Monitor

A high-craft, **100% native Android application** (Kotlin + Jetpack Compose, Material You Dynamic Color + Material 3 Expressive, zero WebViews) and companion macOS quota-collection daemon for monitoring AI model subscription quotas, rolling/weekly/monthly reset windows, and burn-rate velocity across coding-agent subscriptions (`agy` / Antigravity, `opencode go`, `grok` Build CLI, and `claude` via T3 Code) on a **Pixel 8 Pro** (Android 14–16, `minSdk = 34`, `targetSdk = 36`).

---

## Features & Architecture

- **Hybrid Master Native Compose UI**:
  - **Bank 3 360° Segmented Quota Chronograph**: A native Compose `Canvas` dial with four provider halo arcs (`AGY` pink `#F472B6`, `OpenCode` violet `#A78BFA`, `Grok` green `#5CE196`, `Claude` sky blue `#5DC3F0`, all from `ui/theme/Color.kt`), 36 mechanical bezel ticks, and one permanent health-coloured wedge per pool in the exact `resolveWideProviderGroups` order used by the 4x3 Glance widget. Tap a wedge to isolate it (with local wall-clock reset time) or tap the centre to return to `All Providers`.
  - **Selected Pool Strip**: A single fixed-height contextual command card beneath the dial (never a duplicate grid) showing the tightest pools, a tapped AGY/OpenCode pool with `★ Pin`, Claude's 5h & 7d pools (with a `"stale · synced …"` hint when `status == "stale"`), or Grok's stacked product breakdown with `⚡ Grok` Smart Prime; tapping it opens `BucketDetailSheet`.
  - **Activity Board**: `5h | 24h | 7d | 30d` historical activity that defaults to LED columns for short horizons and the Quilt grid for multi-day horizons. Column height / cell brightness show how much was used (busiest bin is tallest / brightest); provider colours come from the single palette in `ui/theme/Color.kt`; coral (`10% or less left`) and amber (`Limit reset`) markers sit below columns and quilt squares; the shared legend explains colours, the brightness scale, both markers, and that points are `% of each limit used, added up. Not tokens.` It filters to the tapped wedge or provider (`AGY`, `OpenCode`, `Grok`, `Claude`) and synthesises honestly from `history` when the collector has not emitted `activity` yet.
  - **Two-Tab Navigation**: `Quotas` (the Chronograph + Activity Board dashboard) and `Widgets & Sync`; the retired Burn Velocity screen remains as a component but no longer occupies bottom navigation.
  - **Lifecycle-Aware Foreground Auto-Sync & Live Snapshot Age**: Polls every 60s while the app is `STARTED` (30s resume debounce, single-flight `syncMutex`, skipped while priming, unconfigured, or already syncing) and appends a non-blocking `· 3m old` age suffix driven by a local 30s clock in the fixed-width Dashboard status pill and Sync Hub card. The status pill swaps its leading dot for an in-place spinner so refresh never reflows the label.
  - **Interactive Detail & Sync Modal Sheets**: Tap a chronograph wedge's command strip, or a Grok shared-pool contributor (`Grok Bot`, `Grok Build`, `Cursor`) to open the factual `BucketDetailSheet` (remaining/used, reset countdown, exact local reset time, window type, and recorded history only), or tap the connection status badge to open `SyncHubSheet` (which displays the deployed semantic build version `v1.1.0-<4-char-git-sha>` at the bottom).
  - **Model Quota Filtering & Hero Spotlight Pinning (`ModelFilterSheet`)**: Filter out unwanted secondary model quotas (the AGY 3P Claude & GPT pools are hidden by default), apply one-tap presets (`Hide AGY 3P`, `Orca Core Only`, `Show All`), and pin any active model into the 2x2 widget spotlight. The typed `★ Pin` action on the Selected Pool Strip calls only `setPinnedBucket` (preserving the APP-UX2 atomic unhide under `settingsMutex`).
  - **Grok Lease Bar & Smart Prime Controls**: Live countdown for the `~/.grok/auth.json` OAuth token, manual **Prime Pulse** button, and configurable **Active-Hours Wake Slider (`08:00–22:00`)** synced to the Mac collector.
  - **Native Jetpack Glance Home-Screen Widgets**: `2x2` Critical Pools Bento (`QuotaCompactWidget`) — a Quad Micro-Bento grid of the four most critical pools (one per provider, plus the fastest-draining leftovers) with a reset countdown and polarity-aware health bar per cell — and `4x3` Provider Quota Deck (`QuotaWideWidget`) — one bento column per provider listing every visible bucket with `% · reset` and a Grok OAuth lease footer. Both tiles share `widgetHealthColor` (`NaN` guarded first, `USED` thresholds inverted) and one truncation-only countdown (never `0d`, `0m`, or `1d 0h`). The compact tile keeps a per-bucket or Orca-role spotlight from the **Widgets & Sync** tab (`Auto (Fastest Draining)` by default); the wide deck automatically shows every visible bucket and is scoped by the dashboard's Model Filter. Both previews are live in-app and repaint immediately via `updateAll()`.
- **Dual-Path Transport (Tailscale Live Daemon + AES-256-GCM Encrypted Gist Relay)**:
  - **Primary Live Path (Tailscale)**: Direct authenticated HTTP over Tailscale (`100.64.0.0/10` / `*.ts.net`) to the Mac collector (`GET /v1/quota`, `POST /v1/quota/refresh`, `POST /v1/grok/prime`, `POST /v1/config/active-hours`, `GET /v1/history`).
  - **Offline-Mac Fallback (AES-256-GCM Gist Relay)**: Every collection cycle encrypts the normalized v1 snapshot with a 256-bit key (`AES-256-GCM`, 12-byte random nonce, 16-byte authentication tag) and publishes `quota_snapshot.enc.json` to GitHub Gist, readable via a **Direct Raw Gist URL** (`gist.githubusercontent.com/...`) or authenticated GitHub API (`api.github.com/gists/{id}`).
- **Bounded Manual Refresh & Async Relay Publish (`COL-H9`)**: `POST /v1/quota/refresh` collects `agy`, `opencode go`, `grok` (Smart Prime + usage), and `claude` concurrently under a 5s per-provider/outer budget (well inside the app's 10s read timeout). A timed-out provider returns its cached buckets with provider status `stale` (never re-recorded into SQLite history); with no cache it returns empty buckets and the timeout status. Gist publishing runs off the request path on a serialized daemon thread, and the server state lock is held only for quick config/snapshot reads and generation-ordered cache writes.
- **Hardened Security & Public-Repo Hygiene**:
  - Android secrets (`tailscale_token`, `gist_key`, `github_token`) are encrypted at rest via `AndroidKeyStore` (`KeystoreSecretStore`, fail-closed) with `android:allowBackup="false"`.
  - Agent-workflow-kit Git hooks ([`.githooks/pre-commit`](.githooks/pre-commit), [`.githooks/commit-msg`](.githooks/commit-msg), [`.githooks/pre-push`](.githooks/pre-push), configured by [`.agent-workflow.conf`](.agent-workflow.conf)), repo checks in [`.githooks/pre-commit.d/`](.githooks/pre-commit.d/) and [`.githooks/pre-push.d/`](.githooks/pre-push.d/) (shared [forbidden-name checker](scripts/check-repo-forbidden-names.sh)), and automated repo hygiene tests ([`collector/tests/test_repo_hygiene.py`](collector/tests/test_repo_hygiene.py)) block tokens, PEM private keys, nested config/secret files, APK/keystore binaries, oversized files (`> 5 MB`), unresolved merge conflict markers, non-synthetic emails, and `/Users/<username>` or `/home/<username>` paths from ever entering commits, commit messages, or pushes — including commits made with `--no-verify`.

---

## Quick Start: Testing, Running & Deploying

### 1. Enable Repository Secret Guard

Immediately after cloning (or creating a worktree), enable the pre-commit hook:

```bash
git config core.hooksPath .githooks
```

### 2. Run the Full Verification Suite (`scripts/verify-all.sh`)

Runs the pre-commit secret guard plus `agent-workflow-migrate check .` (skipped with a note when the kit is not on `PATH`), all Python collector + repo-hygiene unit tests, the offline agent/workflow suite (`./scripts/test-workflow.sh`), Android Lint (`lintDebug`), Android JUnit unit tests (`testDebugUnitTest`), and builds `app/build/outputs/apk/debug/app-debug.apk`:

```bash
./scripts/verify-all.sh
```

Gate 3 runs `./gradlew --no-daemon lintDebug testDebugUnitTest assembleDebug` under a 5-minute wall-clock timeout (override via `AQM_GRADLE_TIMEOUT_SECONDS`, default `300`, automatically capturing `jstack` for any stuck Gradle test worker and terminating the process group with exit `124` on timeout) plus a 3-minute per-task JUnit timeout in `app/build.gradle.kts`, so piping the script's output (`./scripts/verify-all.sh 2>&1 | tail -60`) returns cleanly instead of hanging on a `GradleDaemon` or deadlocked test.

Or run individual test suites directly:

```bash
# Python collector & secret-hygiene tests
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s collector/tests -v

# Android Lint, unit tests, and debug APK build
./gradlew lintDebug testDebugUnitTest assembleDebug
```

---

### 3. Run & Install the Mac Companion Collector (`collector/`)

1. **Initialize Configuration (`~/.config/ai-quota-monitor/config.json`, mode `0600`)**:
   ```bash
   python3 -m collector init-config
   ```
   This generates a 256-bit `bearerToken` and a 256-bit `gistKeyHex` (32 bytes / 64 hex chars) and prints the configuration summary.

2. **Test a Single Live Collection Cycle on macOS**:
   ```bash
   python3 -m collector collect --json
   ```
   *(Claude subscription quotas are read automatically and read-only from T3 Code's `~/.t3/caches/claudeAgent.json` cache — no extra setup or Claude Code hook is needed beyond running T3 Code.)*

3. **Run the Collector Daemon Interactively (Bound to Tailscale IP or Loopback)**:
   ```bash
   # Auto-detect Tailscale IPv4 (100.x.y.z) or bind to 127.0.0.1:8741
   python3 -m collector serve --host tailscale --port 8741
   ```

   **Optional home-LAN listener (same port, trusted networks only).** The
   primary listener keeps the bearer-token behaviour. Add `--lan-host auto` (or
   an explicit RFC1918 IPv4) **and** at least one trusted network to also answer
   on the home Wi-Fi:

   ```bash
   python3 -m collector lan-trust --write   # once on each home network
   python3 -m collector serve --host tailscale --lan-host auto
   ```

   `lanHost` in `~/.config/ai-quota-monitor/config.json` accepts `""` (default,
   LAN listener off), `auto` (the IPv4 on the default-route interface, via
   `/sbin/route -n get default` and `/usr/sbin/ipconfig getifaddr`), or an
   explicit IPv4. `AQM_LAN_HOST` and `serve --lan-host` override the config
   file. Only RFC1918 addresses (`10.0.0.0/8`, `172.16.0.0/12`,
   `192.168.0.0/16`) are ever bound; a public, loopback, or CGNAT result is
   refused with a warning and never bound.

   `lanTrustedNetworks` gates that listener **fail-closed**. Each entry is
   `{"name": "<label>", "subnet": "<RFC1918 CIDR>"}` with a `gatewayMac` key
   (`aa:bb:cc:dd:ee:ff`) when the router should be pinned.
   `python3 -m collector lan-trust --write` fingerprints
   the current network (interface IPv4 and prefix, default gateway, gateway MAC)
   and appends it, deduplicated by subnet plus gateway MAC, so run it once on
   every home network you trust. Without `--write` the command only prints the
   entry; `--no-gateway-mac` matches on subnet alone. Wi-Fi SSIDs are not
   readable from a launchd agent on current macOS (`ipconfig getsummary` redacts
   them without Location Services), so the gateway fingerprint is what tells two
   networks with the same subnet apart. With `lanHost` set but
   `lanTrustedNetworks` empty or absent, the listener never binds and logs how to
   add a network. The 30-second watcher re-evaluates trust, so leaving a trusted
   network closes the listener and returning reopens it.

   The LAN listener **never accepts a bearer token**. Every LAN request carries
   `X-AQM-Signature: t=<unix-seconds>,n=<16-64 hex nonce>,s=<hex HMAC-SHA256>`
   over `METHOD\npath\nt\nnonce` (path without the query string), keyed by the
   bearer token. Signatures are valid for 120 seconds and each nonce is
   single-use (in-memory replay cache). Quota responses stay readable on the
   home network; the token itself never travels there.

   **App: LAN URL.** The app can store an optional LAN URL such as
   `http://192.168.1.20:8741`. It is tried after Tailscale, signs every request
   with HMAC instead of sending the bearer token in cleartext, and only uses the
   LAN path when the address resolves privately. An IP address with a DHCP
   reservation on the router is recommended. `.local` relies on mDNS/Bonjour and
   may be blocked by mesh or guest Wi-Fi; `.home.arpa`, `.home`, and `.lan`
   rely on the router's DNS and fail when Android Private DNS is set to a
   provider hostname. Every local name is resolved through a
   private-address-only DNS on both the Tailscale and LAN clients, so a local
   name typed into either URL field can never reach a public address. The
   "Collector Token" field is the HMAC shared secret: the Tailscale path sends
   it as a bearer token, while the LAN path only ever signs with it and never
   transmits it.

4. **Install as a login `launchd` agent** (comes back after a restart once you are logged in):
   ```bash
   python3 -m collector install-launchd
   ```
   This writes `~/Library/LaunchAgents/com.aiquotamonitor.collector.plist` and bootstraps `com.aiquotamonitor.collector` for the current login session. The agent runs `collector serve --host tailscale` at every login (`RunAtLoad` + `KeepAlive`). It waits up to 120 seconds for a Tailscale IPv4, then exits so launchd can retry. It does not bind `127.0.0.1` in place of Tailscale.

   For a manual `python3 -m collector serve` with no `--host` flag, set `"host": "tailscale"` in `~/.config/ai-quota-monitor/config.json`. Re-run `install-launchd` after moving the checkout so the agent's working directory stays on that checkout.

   Logs (kept across reboots): `~/Library/Logs/ai-quota-monitor/collector.log` and `collector.err`.

5. **Optional Healthchecks.io ping**:
   Create a check with a period of 1 minute and a grace of 5 minutes. Put the base ping URL in the mode-`0600` config file:

   ```json
   "healthchecksPingUrl": "https://hc-ping.com/<uuid>"
   ```

   An empty value disables pings. The URL is a secret: keep it in that file or in `AQM_HEALTHCHECKS_PING_URL`, and do not commit it. The collector POSTs `/start` when it binds and a success ping every `healthchecksIntervalSeconds` (default 60, clamped to 30–3600). A dead process is the missed ping. Collector unit tests refuse to write this file, and a save merges onto the existing JSON so it never blanks `bearerToken`, `relayKeyHex`, `gistId`, or `healthchecksPingUrl`. The login config has been restored and the collector is working; restart the agent after you change this value so the ping thread picks it up.

---

### 4. Deploy to Your Pixel 8 Pro (`scripts/deploy-pixel8pro.sh`)

#### Option A: Connect Your Pixel 8 Pro Wirelessly via ADB (No USB Cable Needed)

1. **Enable Developer Options on the Pixel 8 Pro** (if not already enabled):
   - Open **Settings → About phone**, scroll to the bottom, and tap **Build number** 7 times until you see *"You are now a developer!"* (enter your PIN when prompted).
2. **Turn on Wireless Debugging**:
   - Ensure your Pixel 8 Pro and this Mac are on the **same Wi-Fi network** (or connected to the same **Tailscale** tailnet).
   - Open **Settings → System → Developer options**, scroll down to the **Debugging** section, and toggle **Wireless debugging** ON (tap into the **Wireless debugging** text to open its sub-screen, and choose **Always allow on this network**).
3. **One-Time Device Pairing (`adb pair`)**:
   - Inside the **Wireless debugging** screen on your phone, tap **Pair device with pairing code**.
   - A popup will show a **Wi-Fi pairing code** (6 digits) and an **IP address & Port** (e.g., `192.168.1.50:37123` — note that the pairing port is *different* from the main connection port!).
   - Keep that popup open on your phone and run on this Mac:
     ```bash
     adb pair <phone-ip>:<pairing-port> <6-digit-code>
     # Example: adb pair 192.168.1.50:37123 482910
     ```
   - You will see: `Successfully paired to <phone-ip>:<pairing-port>`.
4. **Connect ADB (`adb connect`)**:
   - After the popup closes on your phone, look at the main **Wireless debugging** screen under **IP address & Port** (this port is different from the pairing port, e.g., `192.168.1.50:41555`).
   - Run on this Mac:
     ```bash
     adb connect <phone-ip>:<connect-port>
     # Example: adb connect 192.168.1.50:41555
     ```
   - Verify it shows `device` in:
     ```bash
     adb devices -l
     ```
   *(Tip: You can also run `./scripts/deploy-pixel8pro.sh --phone --wireless` for an interactive prompt that pairs, connects, installs, and launches the app in one go. Enter the **IP:port from the pairing dialog** when asked, not the main Wireless Debugging connect port.)*
   *If `adb pair` fails with a protocol fault or `adb devices` stays empty while the phone is reachable, `./scripts/deploy-pixel8pro.sh` inspects only the adb server log lines appended by its current probe (`$AQM_ADB_LOG`, otherwise `getconf DARWIN_USER_TEMP_DIR`, `$TMPDIR`, then `/tmp`). A `No route to host` line alongside a reachable plain TCP socket means the long-running adb server lacks macOS Local Network access: the script restarts the adb server once, and if the fault persists tells you to grant Local Network permission in **System Settings → Privacy & Security → Local Network** before reusing a pairing code. If the shell itself gets `EHOSTUNREACH` (`No route to host`) even though ARP resolves the phone's IP, the script fails immediately with the same Local Network hint (no adb restart and no pairing code spent), including on the `--phone` Bonjour auto-connect path; it also restarts adb once there when only the server is blocked, and never lets a stale `SSLV3_ALERT_CERTIFICATE_UNKNOWN` line mask a Local Network block. A newly logged `SSLV3_ALERT_CERTIFICATE_UNKNOWN` still means the pairing expired — redo the 6-digit `adb pair` step above.*

#### Option B: Connect via USB-C Cable

1. Plug your Pixel 8 Pro into this Mac via USB-C.
2. Open **Settings → System → Developer options** and toggle **USB debugging** ON.
3. Tap **Allow** on the *"Allow USB debugging?"* prompt on your phone screen.

#### Install & Launch the App

Once your Pixel 8 Pro has Wireless Debugging enabled (and is paired with this Mac) or is connected via USB-C, run:

```bash
# A target is always required; the script never picks a device on its own.
# Deploy to the phone: rebuilds the debug APK at HEAD, auto-discovers paired Wireless ADB over
# Bonjour (_adb-tls-connect._tcp) if not yet connected, installs, launches, and fails unless the
# installed versionName matches HEAD and the app is running. Emulators are never chosen:
./scripts/deploy-pixel8pro.sh --phone

# Or the single running local emulator (e.g. Pixel_8_Pro_Virtual / emulator-5554); never the phone:
./scripts/deploy-pixel8pro.sh --emulator

# Or an explicit ADB serial:
./scripts/deploy-pixel8pro.sh --device <serial>

# Capture the target's screen without building or installing:
./scripts/deploy-pixel8pro.sh --emulator --screenshot /tmp/aqm-shot.png

# Or build and install the signed Release APK:
./scripts/deploy-pixel8pro.sh --phone --release
```

Use this script for every install, launch and screenshot rather than raw `adb`: an untargeted `adb install` lands on whatever happens to be attached (issue #38).

To verify the adaptive launcher icon in both modes on a local emulator, swipe up to the app drawer for the standard icon, then enable **Wallpaper & style → Themed icons** and drag the app onto the home screen for the Material You monochrome rendering (the app drawer can keep a stale full-color cache).

3. **Configure Sync in the App**:
   - Ensure the **Tailscale** app is active on your Pixel 8 Pro.
   - Tap the **Sync Status Pill** in the top app bar (or switch to the **Widgets & Sync** tab) to open the **Sync Hub**:
     - **Tailscale Collector URL**: `http://<your-mac-tailscale-ip>:8741` (e.g., `http://100.x.y.z:8741`)
     - **Bearer Token**: Copy `bearerToken` from `~/.config/ai-quota-monitor/config.json`
     - **Cloud Relay (Optional Offline Fallback)**:
       - Paste either the **Raw Gist URL** (`https://gist.githubusercontent.com/<owner>/<gist_id>/raw/quota_snapshot.enc.json`, no GitHub token required) **or** the **Gist ID** + a **GitHub Fine-Grained Read Token**
       - **AES-256-GCM Key**: Copy `gistKeyHex` from `~/.config/ai-quota-monitor/config.json`
     - Tap **Save & Test Sync**.

---


#### Restart the Mac collector after a collector change

```bash
# Fast-forwards the LaunchAgent's own checkout to origin/main, restarts it, and waits for /v1/health:
./scripts/restart-collector.sh
```

### 5. GitHub Issue-First Workflow, Agent Attribution & 3-Gate `grok-4.7` Reviews (`scripts/gh-issue-workflow.sh` & `scripts/review-plan-and-code.sh`)

All bugs and features follow the mandatory **GitHub Issue-First Workflow** (agent-workflow-kit 1.15.0, configured by `.agent-workflow.conf`; reference: [`docs/agent-workflow.md`](docs/agent-workflow.md)) where the issue is created first and all five stages (`[PLAN]`, `[IMPLEMENTATION]`, `[TESTING]`, `[REVIEW]`, `[LESSONS]`) are recorded as attributed comments on the issue. Stage 0 triage uses the global `issue-triage` skill with [`scripts/gh-triage.py`](scripts/gh-triage.py):

```bash
# 1. Create a GitHub Issue first (scrubbed for secret/PII hygiene)
./scripts/gh-issue-workflow.sh create "<title>" "<description>" "enhancement"

# 2. Post attributed Plan, Implementation, and Testing comments on the Issue
./scripts/gh-issue-workflow.sh comment <issue-number> plan "<plan-details>" \
  --agent t3-code --model gemini-4-neon --effort high
# Plan includes one line: UI evidence: before-and-after  or  UI evidence: none
# Capture the before shot before editing UI files:
./scripts/gh-issue-workflow.sh before-shot <issue-number> --attach "$TMPDIR/before.png#Before: previous screen"
./scripts/gh-issue-workflow.sh comment <issue-number> implementation "<commit-and-diff-summary>" \
  --agent opencode2 --model deepseek-v4.1-flash --effort high
./scripts/gh-issue-workflow.sh comment <issue-number> testing "<verify-all-results>" \
  --agent opencode2 --model deepseek-v4.1-flash --effort high \
  --attach "$TMPDIR/before.png#Before: previous screen" \
  --attach "$TMPDIR/after.png#After: screen after the change"

# 3. Run the 3-Gate Grok 4.7 review and automatically post ## [REVIEW] to the Issue
./scripts/review-plan-and-code.sh plan --issue <issue-number>
./scripts/review-plan-and-code.sh worktree /path/to/worktree --issue <issue-number>
./scripts/review-plan-and-code.sh cross-system --issue <issue-number>

# 4. Post the [LESSONS] stage (one encoded guard per lesson, or "No new lessons: <reason>")
./scripts/gh-issue-workflow.sh comment <issue-number> lessons "<what the issue taught and where it is encoded>" \
  --agent t3-code --model gemini-4-neon --effort high

# 5. Verify all five attributed lifecycle comments exist and close the Issue
./scripts/gh-issue-workflow.sh close <issue-number>
```

`--agent`/`--model`/`--effort` fall back to `AWK_AGENT`/`AWK_MODEL`/`AWK_EFFORT` (the legacy `AQM_*` names are also accepted); `--human` records the owner's own note. Commits use `Refs #<n>` and **never** a GitHub auto-closing keyword (`Closes`, `Fixes`, `Resolves`, …) — `.githooks/commit-msg` and `scripts/check-title.sh` both reject those, and the issue closes only after `verify`. Agents commit through `./scripts/agent-commit.sh`:

```bash
./scripts/agent-commit.sh --author-name "T3 Code" --author-email "t3-code@bots.invalid" \
  -m "feat: ..." -m "Refs #6"
```

`./scripts/check-title.sh` enforces `[<agent> <model> <effort>] <summary>` PR titles and `[<agent>]` / `[<agent> <model> <effort>]` issue titles in CI (`.github/workflows/title-check.yml`), and PRs use [`.github/pull_request_template.md`](.github/pull_request_template.md). `./scripts/test-workflow.sh` exercises all of it offline with a stub `gh` (no network) and runs inside `./scripts/verify-all.sh` and CI.

---

## Documentation & Skills Index

| Document / Skill | Purpose |
| :--- | :--- |
| [`AGENTS.md`](AGENTS.md) | Agent instructions, hard rules, repo layout, and progressive-discovery map |
| [`docs/plan.md`](docs/plan.md) | Authoritative system & Android architecture, security boundaries, and delivery roadmap |
| [`docs/providers.md`](docs/providers.md) | Upstream wire specs (`agy`, `opencode go`, `grok`, `claude`), v1 snapshot schema, and v1 AES-256-GCM envelope spec |
| [`docs/lessons.md`](docs/lessons.md) | Engineering lessons, cross-boundary invariants, and historical bug post-mortems (`COL-*`, `APP-*`, `SYS-*`) |
| [`docs/design/README.md`](docs/design/README.md) | Google Stitch 3-set + Hybrid Master prototype workflow, [`DESIGN.md`](.stitch/DESIGN.md), and Compose mapping |
| [`docs/workers.md`](docs/workers.md) | T3 Code & Orca multi-agent orchestration playbook (`agy` Argon Medium planner + quota-aware `opencode2`/Flash 3.8 implementer + `grok` 4.7 Medium reviewer), issue attribution, agent commits, and the title gate |
| [`.agents/skills/orca-quota-engineering/SKILL.md`](.agents/skills/orca-quota-engineering/SKILL.md) | Project-local skill codifying the 3-gate review workflow, golden test vector rules, and verification gates |
| [`docs/status.md`](docs/status.md) | Project status, toolchain audit, and milestone tracker |
| [`docs/bugs/index.md`](docs/bugs/index.md) | Defect registry and remediation verification log |
