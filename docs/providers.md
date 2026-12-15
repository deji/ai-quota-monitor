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
2. **`grok` wraps monetary/credit caps in `{"val": <number>}` objects**:
   - `billing.config.onDemandCap` is `{"val": 0}`, `onDemandUsed` is `{"val": 0}`, and `prepaidBalance` is `{"val": 0}` (or bare numbers).
   - `billing.config.currentPeriod.type` is `"USAGE_PERIOD_TYPE_WEEKLY"`.
   - `billing.config.productUsage` is an array of every product contributing to the single weekly credit pool: `[{"product": "GrokBot", "usagePercent": 49.0}, {"product": "GrokImagine", "usagePercent": 3.0}, {"product": "GrokBuild", "usagePercent": 3.0}, {"product": "Cursor", "usagePercent": 2.0}]` (any future xAI product may appear; `product` is a non-empty string and `usagePercent` may be wrapped in `{"val": <number>}`).
   - **Fail-closed rule**: If an HTTP 200 response contains no numeric `creditUsagePercent`, no numeric `productUsage[].usagePercent`, and no legacy numeric Grok Bot usage field, mark the provider `status = "parse_error"` with an empty bucket list (never report a phantom `100% remaining`). Grok bills **one** unified weekly credit bucket `grok-weekly-credits` (`Grok Weekly Credits`, group `Grok Unified`) covering Grok Build, Grok Bot, Grok Imagine, Cursor, and any other product in `productUsage[]`; never emit a separate `grok-bot-weekly` bucket. Use `creditUsagePercent` as the pool total when numeric (clamped `[0,100]`), otherwise the clamped sum of the numeric product usages, otherwise the legacy `grokBotUsagePercent`/`botUsagePercent`. Preserve every contribution as a `productBreakdown` list sorted by `usagePercent` descending then `label` ascending.
3. **Polarity normalization & clamping**:
   - `agy` reports **`remaining_fraction` LEFT** (`0.0` to `1.0`, clamped to `[0.0, 1.0]`; buckets missing `remaining_fraction` are skipped).
   - `opencode go` (`percent`) and `grok` (`creditUsagePercent` / `usagePercent`) report **percentage USED** (`0.0` to `100.0`, clamped to `[0.0, 100.0]`).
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

### 2.3 `grok` (Grok Unified — Weekly Credit Pool) — Undocumented HTTP + Smart Prime

- **Request**: `GET https://cli-chat-proxy.grok.com/v1/billing?format=credits` (fallback to `GET https://cli-chat-proxy.grok.com/v1/billing` on HTTP error, `URLError`, timeout, or empty/unparseable JSON body)
- **Required Headers**:
  - `Authorization: Bearer <key>`
  - `X-XAI-Token-Auth: xai-grok-cli`
  - `x-userid: <user_id>`
  - `User-Agent: opencode/2.2.2`
  - `Accept: application/json`
- **Credential Source**: `~/.grok/auth.json`, entry matching key prefix `https://auth.x.ai` (`key`, `user_id`, `expires_at`).
- **Unified Weekly Credit Pool (`COL-P6`, Issue #17)**:
  - Verified body: `{"config": {"currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "end": "..."}, "creditUsagePercent": 55.0, "productUsage": [{"product": "GrokBot", "usagePercent": 49.0}, {"product": "GrokImagine", "usagePercent": 3.0}, {"product": "GrokBuild", "usagePercent": 3.0}], "isUnifiedBillingUser": true}}`.
  - `creditUsagePercent` is the total of the one shared pool; the per-product values sum into it (`49 + 3 + 3 = 55`). Cursor and any future xAI product appear in the same `productUsage[]` list and must not create a second bucket.
  - The parser emits exactly one bucket: `id = "grok-weekly-credits"`, `group = "Grok Unified"`, `label = "Grok Weekly Credits"`, `windowType = "weekly"`, `windowDurationHours = 168.0`, with `productBreakdown = [{"product": <raw wire key>, "label": <friendly label>, "usagePercent": <clamped>}]` sorted by `usagePercent` descending then `label` ascending. Friendly labels: `GrokBuild` → `Grok Build`, `GrokBot`/`GrokChat` → `Grok Bot`, `GrokImagine` → `Grok Imagine`, `Cursor` → `Cursor`, unknown keys humanized (`GrokCodeBeta` → `Grok Code Beta`).
  - Total fallback order: numeric `creditUsagePercent` → clamped sum of numeric `productUsage[].usagePercent` → legacy `grokBotUsagePercent`/`botUsagePercent`. No numeric value at all means `status = "parse_error"` and `buckets = []`.

- **Unified Smart Prime State Machine**:
  - Let `remaining_seconds = expires_at - now`.
  - **Expired or Near Expiry (`remaining_seconds < 900`)**:
    - **Background Poll**: Primes (`grok -p "reply with ok"`) if and only if current local time is within `[activeHoursStart, activeHoursEnd]` (`08:00–22:00` default), setting `primed = true`, `reason = "primed_successfully"`. Outside active hours, `primed = false` with `reason = "near_expiry_outside_active_hours"` (if `0 < remaining_seconds < 900`) or `reason = "token_expired_outside_active_hours"` (if `remaining_seconds <= 0`).
    - **Manual Pull-to-Refresh (`POST /v1/quota/refresh`, `manual_refresh=True`)**: Primes immediately regardless of active hours (`primed = true`, `reason = "primed_successfully"`).
  - **Healthy (`remaining_seconds >= 900`)**:
    - **Background Poll or Pull-to-Refresh**: Does not prime (`primed = false`, `reason = "token_healthy"`).
    - **Explicit Prime Pulse (`POST /v1/grok/prime`, `force=True`)**: Primes immediately (`primed = true`, `reason = "primed_successfully"`), reloads `~/.grok/auth.json`, re-collects all providers, and returns the full canonical `QuotaSnapshot`.
  - **Active-Hours Configuration Sync (`POST /v1/config/active-hours`)**:
    - Accepts `{"activeHoursStart": "HH:MM", "activeHoursEnd": "HH:MM"}`, validates both timestamps, atomically updates `config.json` (`0600`), and returns the updated `QuotaSnapshot`.
  - **Signed-Out State (`SYS-AUTH1`, Issue #41)**:
    - `smartPrime` always carries `signInRequired` (boolean, default `false`).
    - When no Grok auth is loaded (missing/unreadable `~/.grok/auth.json` or no usable entry), Smart Prime returns `primed = false`, `reason = "signed_out"`, `signInRequired = true` and does **not** spawn a subprocess. The `grok` provider reports `status = "sign_in_required"`.
    - When a priming subprocess (`grok -p "reply with ok"`) exits non-zero and its stderr contains `Not signed in` (case-insensitive), Smart Prime also returns `reason = "signed_out"`, `signInRequired = true`. Stderr/stdout are only pattern-matched and are never logged, returned, or embedded in the snapshot. Other non-zero exits keep `reason = "prime_subprocess_failed_exit_<n>"` with `signInRequired = false`.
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
          "productBreakdown": [
            { "product": "GrokBot", "label": "Grok Bot", "usagePercent": 49.0 },
            { "product": "GrokBuild", "label": "Grok Build", "usagePercent": 4.0 },
            { "product": "Cursor", "label": "Cursor", "usagePercent": 2.0 }
          ]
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
