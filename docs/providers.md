# Provider Quota Specifications, Envelope Schema & Verified Wire Shapes

Distilled from `~/exchange/scratch/ai-quota-monitor/` (`quota.py`, `README.md`, `wendy-model-quota.md`) and verified against live pre-flight gates on macOS.
All personal tokens and machine-specific usernames are omitted.

---

## 1. Live Gate Findings (Critical Parser Invariants)

Running `quota.py` and `python3 -m collector collect --json` on the live host confirmed four wire-level invariants that every parser in `collector/` and `app/` must enforce:

1. **`opencode go` double-nests `usage`**:
   - The HTTP response JSON from `GET https://opencode.ai/zen/go/v1/usage` is `{ "usage": { "rolling": {...}, "weekly": {...}, "monthly": {...} } }`.
   - When wrapped in `{"http": 200, "usage": body}`, the path is `opencode_go.usage.usage.{rolling,weekly,monthly}`. Parsers must accept both `usage.{rolling,weekly,monthly}` and `usage.usage.{rolling,weekly,monthly}`.
   - **Fail-closed rule**: If a window object is missing a numeric `percent` field (or has non-`"ok"` status without valid `percent`), omit that bucket rather than defaulting to `0% used`.
2. **`grok` uses the official `grok usage --json` command, not the retired billing endpoint**:
   - The undocumented `https://cli-chat-proxy.grok.com/v1/billing` endpoint no longer accepts Grok CLI 2.0's Cursor-session credential (Issue #42). Both collection and the Smart Prime pulse run the official, non-inference `grok usage --json` command.
   - Captured shape (exit 0): `{"status":"ok","plan":"Premium","period":"weekly","usedPercent":27.583965330444205,"resetsAt":"2026-12-20T20:40:39Z","payAsYouGo":{"mode":"unlimited","usedCents":0},"partialFailure":null}`. It reports only the total weekly pool, so `productBreakdown` is always `[]`.
   - **Fail-closed rule**: Require `status == "ok"` and a numeric (int/float, never bool) `usedPercent`; otherwise return an empty bucket list so `collect_all_quotas` marks the provider `status = "parse_error"` (never report a phantom `100% remaining`). Grok emits **one** unified weekly credit bucket `grok-weekly-credits` (`Grok Weekly Credits`, group `Grok Unified`) with `usedPercent` clamped `[0,100]`, `remainingPercent = 100 - usedPercent`, `windowDurationHours = 168.0`, `resetsAt` from the string field (nullable), and `productBreakdown = []`; never emit a separate `grok-bot-weekly` bucket.
3. **Polarity normalization & clamping**:
   - `agy` reports **`remaining_fraction` LEFT** (`0.0` to `1.0`, clamped to `[0.0, 1.0]`; buckets missing `remaining_fraction` are skipped).
   - `opencode go` (`percent`) and `grok` (`usedPercent`) report **percentage USED** (`0.0` to `100.0`, clamped to `[0.0, 100.0]`).
   - Every normalized bucket carries **both** `remainingPercent` (`0..100`) and `usedPercent` (`0..100`), and `resetsAt` is nullable (`String?`).
4. **Orca Role Readiness Aggregation**:
   - `PLANNER`: tracks `gemini-argon-wtu-weekly`.
   - `BUILDER`: tracks `min(gemini-5h, opencode-rolling)` (setting `primaryBucketId` to whichever of the two has lower `remainingPercent`) so an exhausted OpenCode Go rolling window or Gemini 5h window immediately reflects on the Builder pill.
   - `REVIEWER`: tracks `grok-weekly-credits` alongside the Smart Prime OAuth lease state.

---

## 2. Upstream Provider Specs

### 2.1 `agy` (Antigravity — Gemini & 3P Models) — Official CLI

- **Command**:
  ```bash
  AGY_CLI_DISABLE_AUTO_UPDATE=true /opt/homebrew/bin/agy -p "/usage" --output-format json --print-timeout 20s
  ```
- **Raw CLI Output Path**: `command.data.groups[].buckets[]`
- **Verified Buckets**:
  | Group (`name`) | Bucket (`id`) | Window Duration | Orca Stage Role |
  | :--- | :--- | :--- | :--- |
  | `Gemini 4 Argon` | `gemini-argon-wtu-weekly` | `168h` (7 days) | **PLANNER** (`gemini-4-argon-medium`) |
  | `Gemini Models` | `gemini-5h` | `5h` (rolling) | **BUILDER** (`gemini-3.8-flash-high`) |
  | `Gemini Models` | `gemini-weekly` | `168h` (7 days) | **BUILDER** (`gemini-3.8-flash-high`) |
  | `Claude and GPT models` | `3p-5h` | `5h` (rolling) | Standby / 3P |
  | `Claude and GPT models` | `3p-weekly` | `168h` (7 days) | Standby / 3P |

> **AGY 3P naming (Issue #26)**: the wire group stays `Claude and GPT models`, but the collector
> normalizes `3p-5h` / `3p-weekly` to group `AGY 3P` with labels `AGY 3P 5-Hour` / `AGY 3P Weekly`,
> and the app shows `AGY 3P 5h` / `AGY 3P 7d`. No UI string may call these pools "Claude": that name
> belongs to the first-class `claude` provider (§2.4 / Issue #31).

> **Gemini Pool naming (`APP-UX8`)**: `gemini-5h` and `gemini-weekly` are the single unified
> **Gemini Pool** covering Neon, Hydrogen, and 3.8. UI copy must say `Gemini Pool 5h`,
> `Gemini Pool 7d`, and `AGY GEMINI` (never `Flash 3.8` / `AGY FLASH`); CLI model IDs such as
> `gemini-3.8-flash-high` stay untouched in orchestration docs.

---

### 2.2 `opencode go` (OpenCode Go Plan — DeepSeek 4.1 Flash) — Undocumented HTTP

- **Request**: `GET https://opencode.ai/zen/go/v1/usage`
- **Required Headers**:
  - `Authorization: Bearer <token>`
  - `User-Agent: opencode/2.2.2` (configurable via `OPENCODE_USER_AGENT`)
  - `Accept: application/json`
- **Credential Source**: `~/.local/share/opencode/opencode.db` (`mode=ro`), table `credential`, column `value` where `integration_id IN ('opencode-go', 'opencode') AND coalesce(active, 1) = 1`. JSON value contains `key`, `apiKey`, or `access` (fallback: `$OPENCODE_API_KEY`).
- **Verified Upstream Response**:
  ```json
  {
    "usage": {
      "rolling": { "status": "ok", "percent": 0, "resetsAt": "2026-11-01T21:27:47.468Z" },
      "weekly":  { "status": "ok", "percent": 2, "resetsAt": "2026-11-02T00:00:00.000Z" },
      "monthly": { "status": "ok", "percent": 1, "resetsAt": "2026-11-29T08:26:02.000Z" }
    }
  }
  ```

---

### 2.3 `grok` (Grok Unified — Weekly Credit Pool) — Official CLI + Smart Prime

- **Request**: subprocess `grok usage --json` (`stdin=subprocess.DEVNULL`, captured output, 60s timeout). The undocumented billing HTTP endpoint is no longer used (Issue #42). The binary resolves as an injectable `grok_bin`, else `shutil.which("grok")`, else `/opt/homebrew/bin/grok` when present (shared `resolve_grok_bin` helper with Smart Prime).
- **Captured stdout (exit 0, synthetic example)**:
  ```json
  {"status":"ok","plan":"Premium","period":"weekly","usedPercent":27.583965330444205,"resetsAt":"2026-12-20T20:40:39Z","payAsYouGo":{"mode":"unlimited","usedCents":0},"partialFailure":null}
  ```
- **Failure-mode → provider status**:

  | Condition | Output / exit | Provider status |
  | :--- | :--- | :--- |
  | Binary missing | — | `grok_binary_not_found` |
  | Not signed in | stderr starts `Error: Not signed in.`, exit 1, empty stdout | `sign_in_required` |
  | Team-metered deployment | stdout `Usage limits are managed by your team.`, exit 0 | `team_managed` |
  | Command timeout | exceeds 60s | `usage_command_timeout` |
  | Other non-zero exit | exit `n` | `usage_command_failed_exit_<n>` |
  | Unparseable / non-object stdout | exit 0, invalid JSON | `parse_error` |
  | `status != "ok"` or non-numeric/bool/missing `usedPercent` | exit 0 JSON object | `parse_error` (empty bucket list) |

- **Sanitization**: Stdout/stderr are only pattern-matched, never logged, returned, or embedded in error strings or the snapshot.
- **Credential Source**: The collector no longer reads the Grok auth key or `user_id` and sends no HTTP request for usage; the `grok` CLI owns its credentials. Smart Prime still reads only `expires_at` from `~/.grok/auth.json` (entry matching key prefix `https://auth.x.ai`) for the OAuth lease TTL.
- **Unified Weekly Credit Pool (`COL-P6`, Issue #17; `COL-USAGE1`, Issue #42)**:
  - The parser requires `status == "ok"` and a numeric (not bool) `usedPercent`, and emits exactly one bucket: `id = "grok-weekly-credits"`, `group = "Grok Unified"`, `label = "Grok Weekly Credits"`, `windowType = "weekly"`, `windowDurationHours = 168.0`, clamped `usedPercent` (`[0,100]`), complementary `remainingPercent`, nullable `resetsAt` from the string field, and `productBreakdown = []`. `normalize_bucket` preserves the list (including empty).
  - The official command reports only the total pool, so `productBreakdown` is always empty; Cursor and any other product share the same single weekly pool and never create a second bucket. Any missing/non-numeric/boolean `usedPercent` or non-`ok` status yields no buckets, which `collect_all_quotas` records as `status = "parse_error"`.
  - Android keeps `ProductUsageBreakdown` (`@Serializable`, default `emptyList()`) so legacy cached snapshots still decode and all product-breakdown UI hides gracefully when the list is empty.

- **Unified Smart Prime State Machine**:
  - Let `remaining_seconds = expires_at - now`.
  - **Expired or Near Expiry (`remaining_seconds < 900`)**:
    - **Background Poll**: Primes (`grok usage --json`, non-inference) if and only if current local time is within `[activeHoursStart, activeHoursEnd]` (`08:00–22:00` default), setting `primed = true`, `reason = "primed_successfully"`. Outside active hours, `primed = false` with `reason = "near_expiry_outside_active_hours"` (if `0 < remaining_seconds < 900`) or `reason = "token_expired_outside_active_hours"` (if `remaining_seconds <= 0`).
    - **Manual Pull-to-Refresh (`POST /v1/quota/refresh`, `manual_refresh=True`)**: Primes immediately regardless of active hours (`primed = true`, `reason = "primed_successfully"`).
  - **Healthy (`remaining_seconds >= 900`)**:
    - **Background Poll or Pull-to-Refresh**: Does not prime (`primed = false`, `reason = "token_healthy"`).
    - **Explicit Prime Pulse (`POST /v1/grok/prime`, `force=True`)**: Primes immediately (`primed = true`, `reason = "primed_successfully"`), reloads `~/.grok/auth.json`, re-collects all providers, and returns the full canonical `QuotaSnapshot`.
  - **Active-Hours Configuration Sync (`POST /v1/config/active-hours`)**:
    - Accepts `{"activeHoursStart": "HH:MM", "activeHoursEnd": "HH:MM"}`, validates both timestamps, atomically updates `config.json` (`0600`), and returns the updated `QuotaSnapshot`.
  - **Signed-Out State (`SYS-AUTH1`, Issue #41)**:
    - `smartPrime` always carries `signInRequired` (boolean, default `false`).
    - When no Grok auth is loaded (missing/unreadable `~/.grok/auth.json` or no usable entry), Smart Prime returns `primed = false`, `reason = "signed_out"`, `signInRequired = true` and does **not** spawn a subprocess. The `grok` provider reports `status = "sign_in_required"`.
    - When a priming subprocess (`grok usage --json`) exits non-zero and its stderr contains `Not signed in` (case-insensitive), Smart Prime also returns `reason = "signed_out"`, `signInRequired = true`. Stderr/stdout are only pattern-matched and are never logged, returned, or embedded in the snapshot. Other non-zero exits keep `reason = "prime_subprocess_failed_exit_<n>"` with `signInRequired = false`.
    - Recovery is owner-only: the owner runs `grok login` (or `grok login --device-code` for headless/SSH) on the collector Mac. The collector never automates interactive sign-in.
    - **Grok Build CLI 2.0.x note**: the Cursor-unified 2.0.x build resolves auth under a `cursor::session` scope; the legacy 1.x token (`https://auth.x.ai` entry) stopped refreshing after the 2.0.15 upgrade (2026-12-12). A previously primed session can therefore silently become signed out after a CLI upgrade.
    - On Android, `signInRequired = true` maps the Grok lease chip to `SIGN IN` (taking precedence over `PRIMED`, `EXPIRED`, and `<n>m TTL`), and a failed prime pulse surfaces `Grok CLI signed out — run grok login on the collector Mac`.

---

### 2.4 `claude` (Claude subscription) — T3 Code provider cache

- **Cache Source**: `~/.t3/caches/claudeAgent.json` (read-only; overridable via constructor `cache_path` or env `AQM_CLAUDE_T3_CACHE`).
- **Secret Isolation**: The cache file contains other top-level keys (including `auth`) that may hold OAuth tokens or account metadata. `ClaudeProvider.collect()` extracts **only** `usageLimits.checkedAt` and known fields from `usageLimits.windows` (`id`, `kind`, `label`, `windowDurationMins`, `usedPercent`, `resetsAt`), and never copies, logs, returns, or embeds raw file contents in error messages.
- **Synthetic Wire Shape**:
  ```json
  {
    "usageLimits": {
      "checkedAt": "2026-01-01T00:00:00.000Z",
      "windows": [
        {
          "id": "five_hour",
          "kind": "session",
          "label": "Session",
          "windowDurationMins": 300,
          "usedPercent": 22,
          "resetsAt": "2026-01-01T03:00:00.000Z"
        },
        {
          "id": "seven_day",
          "kind": "weekly",
          "label": "Weekly",
          "windowDurationMins": 10080,
          "usedPercent": 24,
          "resetsAt": "2026-01-03T00:00:00.000Z"
        }
      ]
    }
  }
  ```
- **Upstream Origin & Headless Finding**:
  - Upstream data comes from Claude Code's documented status-line `rate_limits` schema ([Claude Code status line docs](https://code.claude.com/docs/en/statusline)) and the headless stream-json `rate_limit_event` (`unifiedWindows.five_hour` / `seven_day`).
  - **Verified headless finding**: `statusLine` configured via `--settings` does **not** run in headless `claude -p` or `--output-format stream-json` sessions (such as sessions launched by T3 Code). T3 Code consumes the stream-json `rate_limit_event` directly and writes `usageLimits` into `~/.t3/caches/claudeAgent.json`, so reading that cache captures updates whenever T3 Code runs Claude with zero changes to `~/.claude`.
- **Conditions & Fail-Closed Rules**:
  - `usageLimits` appears only for `claude.ai` Pro/Max/Ultra subscribers after the first API response; either window (`five_hour`, `seven_day`) may be independently absent, and unknown window IDs are ignored.
  - The cache refreshes only while T3 Code runs Claude.
  - `collect()` fails closed with explicit status reasons: `cache_missing` (file absent), `not_subscribed` (`usageLimits` absent or null), or `format_changed` (invalid JSON or `windows` not a list).
  - Non-numeric `usedPercent` values (including booleans) are skipped; valid values are clamped to `[0, 100]` with `remainingPercent = 100 - usedPercent`.
- **Reset Rule**: Any window whose `resetsAt` is at or before `now` is emitted as reset (`usedPercent = 0.0`, `remainingPercent = 100.0`, `resetsAt = null`).
- **Staleness Rule**: When `checkedAt` is missing, unparseable, or older than 30 minutes (`CLAUDE_CACHE_STALE_SECONDS = 1800`), the provider emits `status = "stale"` (carrying `sourceCheckedAt` when valid), **keeps** its parsed buckets for display, and skips recording readings to SQLite so frozen values do not flatten burn rates or emit false activity deltas.

---

## 3. Normalized Quota Snapshot Schema (`v1`)

All collector endpoints (`GET /v1/quota`, `POST /v1/quota/refresh`, `POST /v1/grok/prime`, `POST /v1/config/active-hours`) and the decrypted Gist Relay payload emit this canonical JSON document (with `host` scrubbed to `"collector"`):

```json
{
  "schemaVersion": 1,
  "capturedAt": "2026-11-01T16:27:47Z",
  "host": "collector",
  "smartPrime": {
    "policy": "active_hours_or_manual",
    "activeHoursStart": "08:00",
    "activeHoursEnd": "22:00",
    "grokTokenExpiresAt": "2026-11-01T22:18:41Z",
    "grokTokenRemainingSeconds": 21054,
    "lastPrimedAt": null,
    "primed": false,
    "reason": "token_healthy",
    "signInRequired": false
  },
  "orcaRoles": [
    {
      "role": "PLANNER",
      "label": "Gemini 4 Argon",
      "primaryBucketId": "gemini-argon-wtu-weekly",
      "remainingPercent": 35.0,
      "status": "healthy"
    },
    {
      "role": "BUILDER",
      "label": "Gemini Pool / OpenCode",
      "primaryBucketId": "gemini-5h",
      "remainingPercent": 99.0,
      "status": "healthy"
    },
    {
      "role": "REVIEWER",
      "label": "Grok Unified",
      "primaryBucketId": "grok-weekly-credits",
      "remainingPercent": 45.0,
      "status": "healthy"
    }
  ],
  "providers": [
    {
      "id": "agy",
      "displayName": "Antigravity (CLI)",
      "subtitle": "Gemini 4 Argon, Gemini Pool & 3P",
      "status": "ok",
      "buckets": [
        {
          "id": "gemini-argon-wtu-weekly",
          "group": "Gemini 4 Argon",
          "label": "Gemini 4 Argon Weekly",
          "windowType": "weekly",
          "windowDurationHours": 168,
          "remainingPercent": 35.0,
          "usedPercent": 65.0,
          "resetsAt": "2026-11-01T19:39:25Z",
          "elapsedPercent": 98.1,
          "paceDeltaPercent": -33.1,
          "burnRatePerHour": 0.39,
          "projectedRemainingAtReset": 33.8,
          "status": "healthy"
        }
      ]
    },
    {
      "id": "grok",
      "displayName": "Grok",
      "subtitle": "Build, Bot & Cursor Weekly",
      "status": "ok",
      "buckets": [
        {
          "id": "grok-weekly-credits",
          "group": "Grok Unified",
          "label": "Grok Weekly Credits",
          "windowType": "weekly",
          "windowDurationHours": 168,
          "remainingPercent": 45.0,
          "usedPercent": 55.0,
          "resetsAt": "2026-11-05T16:45:10Z",
          "elapsedPercent": 42.0,
          "paceDeltaPercent": 13.0,
          "burnRatePerHour": 0.12,
          "projectedRemainingAtReset": 10.0,
          "status": "warning",
          "productBreakdown": []
        }
      ]
    },
    {
      "id": "claude",
      "displayName": "Claude",
      "subtitle": "5h & Weekly (via T3 Code)",
      "status": "ok",
      "sourceCheckedAt": "2026-11-01T16:25:00Z",
      "buckets": [
        {
          "id": "claude-5h",
          "group": "Claude",
          "label": "Claude 5h",
          "windowType": "rolling",
          "windowDurationHours": 5,
          "remainingPercent": 78.0,
          "usedPercent": 22.0,
          "resetsAt": "2026-11-01T19:00:00Z",
          "elapsedPercent": 45.0,
          "paceDeltaPercent": -23.0,
          "burnRatePerHour": 9.8,
          "projectedRemainingAtReset": 53.5,
          "status": "healthy"
        },
        {
          "id": "claude-weekly",
          "group": "Claude",
          "label": "Claude 7d",
          "windowType": "weekly",
          "windowDurationHours": 168,
          "remainingPercent": 76.0,
          "usedPercent": 24.0,
          "resetsAt": "2026-11-05T00:00:00Z",
          "elapsedPercent": 52.4,
          "paceDeltaPercent": -28.4,
          "burnRatePerHour": 0.27,
          "projectedRemainingAtReset": 54.6,
          "status": "healthy"
        }
      ]
    }
  ],
  "history": []
}
```

---

## 4. Encrypted Cloud Relay Envelope Schema (`v1`) & Shared Test Vector

To guarantee 100% interoperability between `collector/crypto_relay.py` (Python) and `GistEnvelopeDecryptor.kt` (Android/Kotlin):

### 4.1 Canonical Envelope Format (`quota_snapshot.enc.json`)

```json
{
  "v": 1,
  "alg": "AES-256-GCM",
  "nonce": "<Base64-encoded 12-byte (96-bit) random IV>",
  "ciphertext": "<Base64-encoded AES-256-GCM ciphertext>",
  "tag": "<Base64-encoded 16-byte (128-bit) GCM authentication tag>",
  "capturedAt": "2026-11-01T16:27:47Z"
}
```

Rules enforced by both producer and consumer:
1. **`nonce` / `iv` compatibility**: The producer always writes `"nonce"` (Base64, 12 bytes). The Android decryptor accepts `"nonce"` as primary and `"iv"` as a legacy alias, requiring the decoded IV to be exactly 12 bytes (`96 bits`).
2. **`tag` verification**: 16-byte (`128-bit`) GCM authentication tag verified in constant time (`hmac.compare_digest` in pure-Python fallback, `javax.crypto.Cipher` `AES/GCM/NoPadding` on Android/JVM).
3. **Timestamp binding & freshness**: If the outer envelope includes a non-empty `capturedAt` and the decrypted JSON object also includes `capturedAt`, they must match (preventing an attacker or stale cache from re-labeling an old ciphertext with a newer outer timestamp). Snapshots whose `capturedAt` is more than `7200` seconds (2 hours) old are marked stale (`isStale = true`).
4. **Cross-Language Golden Test Vector**:
   - **Key (32 bytes hex)**: `000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f`
   - **Nonce (12 bytes hex)**: `a0a1a2a3a4a5a6a7a8a9aaab` (`oKGio6Slpqeoqaqr` in Base64)
   - Both `collector/tests/test_collector.py` and `app/src/test/java/com/aiquotamonitor/domain/GistEnvelopeDecryptorTest.kt` must verify encryption/decryption of the exact same golden envelope!

---

## 5. Security & Network Isolation

- **OS-level `network_security_config.xml`**: Android's network security configuration permits cleartext HTTP in its `<base-config>` to enable communication with the local/Tailscale companion daemon, while strictly prohibiting cleartext (`cleartextTrafficPermitted="false"`) for GitHub domains (`github.com`, `api.github.com`, `githubusercontent.com`, `gist.githubusercontent.com`).
- **Client-level CIDR Enforcement**: Because Android's XML network security configuration operates on domain names and does not evaluate IP CIDR blocks, `TailscaleApiClient` enforces strict client-level IP validation. Cleartext `http://` requests are permitted only for private, Tailscale CGNAT, and loopback ranges:
  - `100.64.0.0/10` (Tailscale CGNAT)
  - `127.0.0.1` / `localhost` (Loopback)
  - `10.0.0.0/8` (RFC 1918 Private)
  - `172.16.0.0/12` (RFC 1918 Private)
  - `192.168.0.0/16` (RFC 1918 Private)
  - `*.ts.net` (Tailscale MagicDNS)
  Any attempt to send cleartext `http://` traffic to a public IP or unapproved host is rejected with `IllegalArgumentException` on the client before socket transmission, safeguarding bearer tokens.
