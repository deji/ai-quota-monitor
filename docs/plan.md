# Architectural Plan & Delivery Roadmap — AI Quota Monitor

## 1. Vision & Quality Bar

Build a **native Android application** (Kotlin + Jetpack Compose, **Material You Dynamic Color + Material 3 Expressive**, zero WebViews) tailored for the **Pixel 8 Pro** (120Hz LTPO OLED, edge-to-edge, Predictive Back) that gives instant, high-signal visibility into AI model quotas across the active coding-agent subscriptions (`agy` / Antigravity, `opencode go`, `grok` Build CLI, and `claude` via T3 Code's local provider cache).

Key pillars:
- **100% Native Android (Zero WebViews)**: Material You Dynamic Color adapting to the Pixel 8 Pro wallpaper palette, Material 3 Expressive shapes (`28dp` squircle hero cards) and spring physics, custom Compose `Canvas` progress arcs with linear pace markers (`QuotaRadialArcGauge`), bezier sparkline burn-rate charts, and native **Jetpack Glance Home-Screen Widgets (`2x2` & `4x2`)**.
- **Dual-Path Transport (Tailscale Live Refresh + AES-256-GCM Encrypted Cloud Relay)**:
  - **Primary Live Path (Tailscale)**: When the Mac host is reachable over Tailscale (`100.64.0.0/10` / `*.ts.net`, requiring the Tailscale Android app with VPN active on the Pixel 8 Pro), the app queries the Mac Collector daemon directly (`GET /v1/quota`, `POST /v1/quota/refresh`, `POST /v1/grok/prime`, `POST /v1/config/active-hours`, `GET /v1/history`).
  - **Always-Available Fallback (AES-256-GCM Encrypted Gist Relay)**: Every periodic or manual collection cycle on the Mac encrypts the normalized snapshot with **AES-256-GCM** (random 96-bit nonce + 128-bit authentication tag providing both confidentiality and authenticated integrity) and publishes `quota_snapshot.enc.json` to a GitHub Gist.
  - **GitHub Gist Access Model (Post-Sept 2025 API Rules)**: Because GitHub's REST API (`GET https://api.github.com/gists/{id}`) returns `401` for unauthenticated secret-gist reads since Sept 2025 and caps anonymous API calls at `60/hr`, the Android `GistRelayClient` supports:
    1. **Direct Raw Gist URL** (`https://gist.githubusercontent.com/<user>/<gist_id>/raw/quota_snapshot.enc.json`), which works without a GitHub token on the phone and avoids the `60/hr` REST API limit, OR
    2. **Gist ID + Optional GitHub Fine-Grained Read Token** (encrypted at rest in Android Keystore) for authenticated `GET https://api.github.com/gists/{id}`.
    Because unlisted gists are reachable by URL and scanned by GitHub, all secrecy rests on the 256-bit AES-GCM key (which never touches GitHub), and the collector scrubs `host` to `"collector"` rather than leaking `socket.gethostname()`.
- **Unified Smart Prime Lifecycle for Grok**:
  - When the Grok OAuth token (`~/.grok/auth.json`) is expired (`<= 0s`) or near expiry (`< 900s` / 15m), the collector executes the non-inference `grok usage --json` pulse (Issue #42; it replaced the billed `grok -p` prompt) during configured active working hours (`08:00–22:00`, synced from the Android app via `POST /v1/config/active-hours`) or on explicit pull-to-refresh / prime pulse, returning reason `'primed_successfully'`. Outside active hours, it declines priming with honest reason `'near_expiry_outside_active_hours'` or `'token_expired_outside_active_hours'`; healthy tokens report `'token_healthy'`.
- **Prototype-First via Google Stitch**: Visual language codified in [`.stitch/DESIGN.md`](../.stitch/DESIGN.md) and explored across 3 distinct aesthetic sets (`Conservative`, `Modern`, `Avant-Garde`) before converging on the **Hybrid Master Fusion**.
- **Public-Repo Safe from Commit #1**: Pre-commit hooks (`.githooks/pre-commit`), automated repo hygiene unit tests, and externalized credentials ensure zero secrets, tokens, personal emails, or `/Users/<username>` paths ever enter Git history.
- **Multi-Agent Orca Orchestration** (quota-aware routing per `orca-cheap-workers`):
  - **Planning & Architecture**: `agy` with `gemini-4-argon-medium` (Gemini 4 Argon Medium, `medium` effort). Fallback order: `gemini-4-argon-medium` → `grok-4.7` (`--effort medium`) → `gemini-3.8-flash-high` → `opencode2`.
  - **Implementation & Testing**: Primary `opencode2` (`opencode-go/deepseek-v4.1-flash`, passing neither `--model` nor `--effort`), with `agy` `gemini-3.8-flash-high` (`--effort high`) as the quota fallback when OpenCode Go quota is `>= 80%` used or unavailable.
  - **Code & Plan Review**: `grok` CLI with `grok-4.7` (`--effort medium`) for Gate 1 and Gate 2 in this repository.

---

## 2. Resolved Architectural Decisions (Owner Aligned)

| # | Decision Area | Locked-In Architecture |
| :--- | :--- | :--- |
| **1** | **Data Transport** | **Mac Collector + Encrypted Gist Relay + Tailscale Live Refresh**. Collector runs on macOS (per-user login agent `com.aiquotamonitor.collector.plist` + background poll loop inside `collector serve`). `serve --host tailscale` waits for a Tailscale IPv4 and does not fall back to loopback. It serves authenticated HTTP on that address with a single-flight lock, publishes AES-256-GCM encrypted snapshots to GitHub Gist for offline-Mac resilience, and can POST an optional Healthchecks.io heartbeat. |
| **2** | **Subscription Scope (v1+)** | **Active Quartet**: `agy` (Antigravity: Gemini 4 Argon, Gemini Pool (Neon/Hydrogen/3.8), Claude/GPT 3P), `opencode go` (DeepSeek 4.1 Flash — rolling/weekly/monthly), `grok` (Grok Build CLI — Grok 4.7 weekly credits + on-demand/prepaid metadata), and `claude` (Claude 5h & Weekly read-only from T3 Code's `~/.t3/caches/claudeAgent.json` cache — no setup required beyond running T3 Code). |
| **3** | **Grok Token Priming** | **Smart Prime**: Primes expired or `<15m` tokens during active hours (`08:00–22:00`) or on explicit manual refresh; `POST /v1/grok/prime` forces an immediate prime and returns the full canonical `QuotaSnapshot`. Active hours are configurable in-app and synced to the Mac collector via `POST /v1/config/active-hours`. |
| **4** | **Android Surfaces & Intelligence** | **Hybrid Master Dashboard** (`OrcaRoleReadinessStrip`, `HeroBottleneckCard` with `QuotaRadialArcGauge` & Target Pace Notch, `ProviderBentoRow`, `AntigravityBucketsCard`, persistent `TimeTravelScrubberDock` with `NOW → +1H → +4H → RESET`) + **`BucketDetailSheet` & `SyncHubSheet` Modal Bottom Sheets** + **Burn Velocity Tab** + **Native Jetpack Glance Home-Screen Widgets (`2x2` & `4x2`)**. |
| **5** | **Visual Design Direction** | **Material You Dynamic Color + Material 3 Expressive**: Adapts dynamically to the Pixel 8 Pro system wallpaper palette (`dynamicDarkColorScheme` / `dynamicLightColorScheme`) paired with semantic status tokens (`#5CE196` Healthy, `#FFB951` Warning, `#FFB4AB` Critical) and tabular numerals (`tnum`). |
| **6** | **Stitch MCP Integration** | **Stitch API Key (`X-Goog-Api-Key`)** configured in `~/.gemini/config/mcp_config.json` (outside the git repo). |

---

## 3. System & Android Architecture

### 3.1 End-to-End Data Flow

```mermaid
flowchart LR
    subgraph MacHost["macOS Agent Host (launchd + collector serve)"]
        AGY["agy CLI (/usage)"]
        OC["opencode.db + Zen Go API"]
        GROK["~/.grok/auth.json + Grok Billing API"]
        CLAUDE["~/.t3/caches/claudeAgent.json (read-only usageLimits)"]
        Collector["Quota Collector Daemon\n(Tailscale primary + optional LAN listener\nSingle-Flight Lock + SQLite History + Pace Engine)"]
        AGY --> Collector
        OC --> Collector
        GROK --> Collector
        CLAUDE --> Collector
    end

    subgraph Relay["GitHub Gist Cloud Relay"]
        Gist["AES-256-GCM Envelope (v1)\n(Raw Gist URL or Auth Gist API)"]
    end

    subgraph Pixel8Pro["Pixel 8 Pro (Native Android App, SDK 34-36)"]
        Client["QuotaRepositoryImpl\n(last-good -> Tailscale -> LAN (trusted) -> Gist fallback\n+ 2h Staleness Check)"]
        Store["PreferencesStore + KeystoreSecretStore\n(Fail-Closed AES-GCM Keystore + Snapshot Cache)"]
        UI["Jetpack Compose Hybrid Master UI\n(Dynamic Color + Canvas Gauges + Scrubber Dock)"]
        Widget["Jetpack Glance Widgets\n(2x2 Compact & 4x2 Wide)"]
        Client --> Store
        Store --> UI
        Store --> Widget
    end

    Collector -- "1. Push AES-256-GCM Envelope (nonce, ciphertext, tag)" --> Gist
    Pixel8Pro -- "2a. Live Refresh / Smart Prime / Active Hours (Tailscale HTTP + bearer)" --> Collector
    Pixel8Pro -- "2a-ii. Home LAN HTTP (HMAC-signed, no bearer)" --> Collector
    Pixel8Pro -- "2b. Fallback Fetch + Local AES-GCM Decrypt" --> Gist
```

**Optional home-LAN path.** The collector's primary listener (`host`, normally
the Tailscale IPv4) keeps accepting `Authorization: Bearer` and HMAC signatures.
When `lanHost` is set, a second listener binds the same port on an RFC1918
address (`10/8`, `172.16/12`, `192.168/16` only; `auto` follows the default
route) and accepts **only** `X-AQM-Signature: t=<unix>,n=<nonce>,s=<hex>` where
the HMAC-SHA256 key is the bearer token and the message is
`METHOD\npath\nt\nnonce` (path without the query string). Signatures are
fresh-window bounded (±120s) and nonce-single-use, so the bearer token never
travels over cleartext Wi-Fi. A watcher re-resolves the LAN address every 30
seconds and binds, rebinds, or closes just that listener; the primary listener
and its Tailscale wait/exit-75 behaviour are unchanged.

**Trusted-network gating (fail closed).** `lanHost` is not enough on its own.
The LAN address is bound only when the current network matches an entry in
`lanTrustedNetworks` (`{"name", "subnet", "gatewayMac"?}`): the default-route
interface's IPv4 must sit inside an RFC1918 subnet, and when that entry names a
gateway MAC it must match the ARP MAC of the default gateway (normalised,
because macOS prints ARP octets unpadded). An explicit `lanHost` IPv4 passes
through the same check and must also be inside the matched subnet. An empty or
absent trust list, a public/wildcard subnet, an unknown gateway, or a missing
default route all mean "not trusted", so the listener stays closed. Wi-Fi SSIDs
cannot be read from a launchd agent on current macOS (`ipconfig getsummary`
redacts them without Location Services); `python3 -m collector lan-trust
--write` fingerprints interface, prefix, gateway, and gateway MAC and appends
the entry (deduplicated by subnet plus MAC). Because the watcher re-evaluates
trust every tick, leaving home closes the listener and returning reopens it.

**Authenticated LAN responses.** Every LAN listener response carries
`X-AQM-Response-Signature: <64-char lowercase hex HMAC-SHA256>` computed as
`HMAC-SHA256(token.strip(), f"{nonce}\n{status_code}\n{sha256_hex(raw_body_bytes)}")`
over the exact JSON bytes sent on the wire, where `nonce` is the request's
`n=<nonce>` value when present and valid (`""` otherwise, so `401`/`404`/`400`
and `send_error` paths such as `501` unsupported methods are authenticated too).
The Android LAN client generates one nonce per request, reads the response bytes
once, and verifies the response signature in constant time **before** checking
HTTP status or parsing JSON; missing, malformed, replayed, tampered-body, or
status-mismatched signatures throw `IOException("LAN response signature
verification failed")` (scrubbed — never logging or embedding the token or
signature), so the repository treats LAN as unreachable and falls back to the
next collector path or Gist relay. The primary Tailscale listener
(`allow_bearer = True`) never emits `X-AQM-Response-Signature` and keeps its
existing bearer behavior. Shared fixed contract vector (asserted in both the
Python collector and Kotlin app suites): token `test-token-0000`, nonce
`00112233445566778899aabbccddeeff`, status `200`, body bytes `{"ok":true}`,
body SHA-256 `4062edaf750fb8074e7e83e0c9028c94e32468a8b6f1614774328ef045150f93`,
expected signature
`8fe8440ef9df5ec9f9f2ce31be6e506510e49a06a05494ee00c5ed367644294e`.

**Endpoint order.** Each refresh tries the last collector path that worked
first, then the other collector path: last-good → Tailscale bearer → LAN HMAC
signature. The Gist relay is fetched only after both collector paths fail
(`forceTailscale` means collector-only: it walks both collector paths but never
falls back to Gist). A successful LAN request reports `ConnectionState.LAN_LIVE`;
the Tailscale path reports its own live state, and cached/seed results report
offline/demo. Cleartext `http://` is allowed only for private or Tailscale
hosts, including local names (`.local`, `.home.arpa`, `.home`, `.lan`) — those
go through a private-address-only `Dns` on both the bearer and signed clients,
so a local name typed into either URL field cannot resolve to a public address,
while `*.ts.net` MagicDNS still resolves normally.

### 3.2 Native Android App Architecture (Clean Architecture + UDF)

```mermaid
flowchart TD
    subgraph UI["UI Layer (Jetpack Compose + Material 3 Expressive)"]
        Screens["DashboardScreen / BurnVelocityScreen / WidgetsAndSyncScreen"]
        Sheets["BucketDetailSheet / SyncHubSheet / TimeTravelScrubberDock"]
        Canvas["QuotaRadialArcGauge, BurnVelocityChart, MiniSparkline"]
        Glance["QuotaCompactWidget (2x2) & QuotaWideWidget (4x2)"]
        VM["QuotaViewModel (StateFlow + HorizonSimulator)"]
    end

    subgraph Domain["Domain Layer (Pure Kotlin)"]
        Models["QuotaSnapshot, ProviderQuota, QuotaBucket, OrcaRoleReadiness, SmartPrimeStatus"]
        Calc["QuotaPaceCalculator & HorizonSimulator"]
        Crypto["GistEnvelopeDecryptor (AES-256-GCM v1 Envelope)"]
    end

    subgraph Data["Data Layer (Offline-First + Keystore Encrypted Secrets)"]
        Repo["QuotaRepositoryImpl (Tailscale Primary + Gist Relay Fallback + Staleness Check)"]
        Prefs["PreferencesStore (Snapshot Cache + Sync Settings)"]
        Keystore["KeystoreSecretStore (AndroidKeyStore AES/GCM/NoPadding, Fail-Closed)"]
        TSClient["TailscaleApiClient (Private-Network HTTP Guard + Bearer Auth)"]
        GistClient["GistRelayClient (Raw Gist URL + Optional GitHub Token)"]
    end

    Screens --> VM
    Sheets --> VM
    Canvas --> Screens
    Glance --> Prefs
    VM --> Calc
    VM --> Repo
    Repo --> Crypto
    Repo --> Prefs
    Prefs --> Keystore
    Repo --> TSClient
    Repo --> GistClient
```

### 3.3 Key Technical Stack & Security Boundaries
- **Language & Build**: Kotlin 2.1, Gradle Version Catalog (`gradle/libs.versions.toml`), Android Gradle Plugin `8.8.2`, Compose Compiler plugin, Kotlinx Serialization.
- **SDK Targets**: `minSdk = 34` (Android 14 — Pixel 8 Pro baseline), `compileSdk = 36`, `targetSdk = 36` (Android 16), full **edge-to-edge** (`enableEdgeToEdge()`) and **back handling** (`BackHandler` for sheets and secondary tabs).
- **UI & Widgets**: Jetpack Compose + Material 3 (`dynamicDarkColorScheme` / `dynamicLightColorScheme`), spring physics (`Spring.DampingRatioMediumBouncy`), custom `Canvas` gauges, and `androidx.glance:glance-appwidget` (`2x2` and `4x2` responsive widgets updated via `updateAll` on every snapshot, polarity, hidden-bucket, and pin change, and the compact widget uses `heroBucket`).
- **Security, Network & Signing**:
  - **Fail-Closed Android Keystore (`KeystoreSecretStore`)**: Encrypts the Tailscale bearer token, AES-256-GCM relay key, and optional GitHub read token via `AndroidKeyStore` (`AES/GCM/NoPadding`). On Android devices, cipher/Keystore failures fail closed (never writing plaintext secrets to `SharedPreferences`); an ephemeral in-memory AES key is used strictly when `AndroidKeyStore` provider is absent in host JVM unit tests.
  - **Private-Network Cleartext Guard**: Android's `network_security_config.xml` enables cleartext HTTP for the base application while strictly enforcing HTTPS (`cleartextTrafficPermitted="false"`) for all GitHub domains (`github.com`, `api.github.com`, `gist.githubusercontent.com`). Because Android XML network security configs operate on domains and do not inspect IP CIDRs, client-level CIDR enforcement in `TailscaleApiClient` validates destination IPs, strictly restricting `http://` traffic to private/Tailscale/loopback ranges (`100.64.0.0/10`, `127.0.0.1`, `localhost`, `10.0.0.0/8`, `192.168.0.0/16`, `172.16.0.0/12`, `*.ts.net`) and requiring `https://` for any other host, preventing accidental bearer-token transmission over public cleartext HTTP.
  - **Snapshot Freshness Check**: Snapshots older than 2 hours (`7200s`) are flagged as stale in `ConnectionState` and the UI status pill so old relay snapshots are never mistaken for live readings.
  - **Signing Configuration**: `app/build.gradle.kts` supports release signing via environment variables (`SIGNING_STORE_FILE`, `SIGNING_STORE_PASSWORD`, `SIGNING_KEY_ALIAS`, `SIGNING_KEY_PASSWORD`) in `release.yml`, falling back cleanly to debug signing for local builds and PR checks.

---

## 4. Phased Delivery Status

- **Phase 0: Environment, Skills, Docs & Stitch Setup** — **Complete** (29 skills installed in `.agents/skills/`, OpenJDK 21 + Android SDK 35/36 + `android` CLI installed, `.githooks/pre-commit` active).
- **Phase 1: Google Stitch UI/UX Prototype & `.stitch/DESIGN.md`** — **Complete** (Generated 3 Conservative + 3 Modern + 3 Avant-Garde + 1 Hybrid Master screen in Stitch project `projects/8157070654946262217`).
- **Phase 2: Mac Companion Collector + Encrypted Cloud Relay** — **Complete** (`collector/` with SQLite `0600` history DB, single-flight lock, background poll + Gist publish loop, `launchd` plist template, fail-closed parsers, and cross-language AES-256-GCM envelope).
- **Phase 3: Native Android App & Glance Widgets** — **Complete** (`app/` with Hybrid Master UI, `TimeTravelScrubberDock` `NOW → +1H → +4H → RESET`, `BucketDetailSheet`, `SyncHubSheet`, `KeystoreSecretStore`, `QuotaCompactWidget` `2x2` & `QuotaWideWidget` `4x2`).
- **Phase 4 & 5: Cross-System Review, CI/CD & Device Readiness** — **Complete** (Reviewed by `grok-4.7 --effort medium`, backed by `.github/workflows/ci.yml` running collector unit tests + `./gradlew lintDebug testDebugUnitTest assembleDebug` and `.github/workflows/release.yml`).
