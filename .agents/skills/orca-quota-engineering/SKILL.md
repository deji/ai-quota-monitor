---
name: orca-quota-engineering
description: Project-specific architecture, worker file ownership/acceptance gates/deploy (coordinated through the global t3-cheap-workers and orca-cheap-workers skills), the kit-managed Issue-First workflow (five stages incl. LESSONS, .agent-workflow.conf, gh-triage), agent attribution and title gates, cross-language AES-256-GCM relay invariants, provider wire parsing rules, and verification gates for ai-quota-monitor. Use whenever planning, implementing, testing, or reviewing changes in this repository.
---

# Orca Quota Engineering Skill (`ai-quota-monitor`)

Use this skill whenever planning, modifying, testing, or reviewing `collector/`, `app/`, `.stitch/`, or `docs/` in `ai-quota-monitor`. Detailed per-subsystem invariants (items 1–22) live in [`references/invariants.md`](./references/invariants.md) for progressive disclosure.

## 1. Mandatory Multi-Agent Orchestration Workflow (T3 Code & Orca)

Non-trivial work is coordinated through the harness's global skill — `t3-cheap-workers` in T3 Code, `orca-cheap-workers` in Orca. Those skills own model choice, quota, effort, review pairing, and the closeout guard; this repository adds only the specifics:

- **One branch/worktree per issue, one writer at a time.** A dispatched child does its own task and starts no further workers. File ownership, acceptance gates, and deploy steps live in [`docs/workers.md`](../../../docs/workers.md); the workflow reference is [`docs/agent-workflow.md`](../../../docs/agent-workflow.md).
- **Security choices go to the owner at the plan gate.** Any decision that touches auth, secrets, trust boundaries or network exposure is listed in `[PLAN]` with options and a recommendation, and the owner picks before workers are dispatched, even when the issue delegates the choice (#25). Landing, merging and deploying still need no question.
- **Shared knowledge lives in the repo, not private memory.** Several agents and harnesses work here; a harness's own memory is invisible to the others. Anything another agent would need (owner preferences, device and deploy traps, rules) goes into this skill, `docs/workers.md` or `docs/lessons.md` in the same change.
- **Fast Worker Verification & Watchdog Budget (`APP-TEST1`):**
  - Delegated implementers run **fast compile + targeted unit tests** for the files they touched (e.g. `python3 -m unittest`, `./gradlew --no-daemon compileDebugKotlin testDebugUnitTest --tests "*NewTest*"`), **never** full `lintDebug`, unfiltered `testDebugUnitTest`, `assembleDebug`, or full `./scripts/verify-all.sh`. Workers must never bisect `main`, spawn extra worktrees, or thrash on an unrelated pre-existing test failure/hang — report it immediately to the coordinator.
  - The coordinator owns the single heavyweight `./scripts/verify-all.sh` pass, always attaches a `120s` `schedule` watchdog (`TimerCondition: "<taskId>"`) whenever a coordinator `run_command` backgrounds and the turn yields, and captures `jstack <pid>` before killing/retrying any hang.

### GitHub Issue-First Lifecycle (`scripts/gh-issue-workflow.sh`) & Review Gates

The kit (1.19.0) owns the loop; settings are data in `.agent-workflow.conf`, and stage 0 triage is `scripts/gh-triage.py`. Coordinator models (`COORDINATOR_MODELS`, default `claude-opus-* gemini-4-neon*`) cannot post `[IMPLEMENTATION]` without a `Coordinator-implemented: <reason>` line, and a `[LESSONS]` line encoded only in `memory` is refused: put shared facts in the repo. After a kit upgrade, run the whole `verify-all.sh`, because the repo's own hygiene allowlist in `collector/tests/test_repo_hygiene.py` must accept any address the kit's templates embed (for example `noreply@anthropic.com`). Kit overrides are `AWK_*` only (the `AQM_*` kit aliases are gone since 1.17.0). Stub `[PLAN]` bodies in tests must come from `kit_plan_body()`, which reads the required headings from the installed `scripts/gh-issue-workflow.sh`; never hand-copy the heading list.
1. **Gate 0 — Issue + `## [PLAN]` (before code):**
   ```bash
   ./scripts/gh-issue-workflow.sh create "[t3-code] <title>" "<description>" "enhancement"
   ./scripts/gh-issue-workflow.sh comment <issue> plan "<plan>" --agent t3-code --model gemini-4-neon --effort high
   # UI evidence is on for this repo: the plan says exactly one of
   # "UI evidence: before-and-after" or "UI evidence: none".
   ```
2. **Gate 1 — Plan Review:** Required before implementation on major architectural/UX features (or owner-approved design rounds recorded in `## [PLAN]`).
3. **Gate 2 — Implementation, Testing & Review:**
   - For `UI evidence: before-and-after`, capture & register `before-shot <issue> --attach "$TMPDIR/before.png#Before: ..."` **before** editing UI files (receipt under `.agent-ui-evidence/`).
   - Commit via `./scripts/agent-commit.sh` (`<agent>@bots.invalid` + owner `Co-authored-by:` trailer, `Refs #<issue>`, **never** auto-closing keywords like `Closes`/`Fixes`/`Resolves`).
   - Post attributed `## [IMPLEMENTATION]`, `## [TESTING]` (with Before + After attachments when UI changed, or `No emulator UI was exercised.` for non-UI changes), and non-author `## [REVIEW]`.
4. **Gate 3 — Lessons, Cross-System Review & Close:** Verify the cross-system contract whenever touching both `collector/` and `app/`, post `## [LESSONS]` (each lesson encoded as far left as possible, or `No new lessons: <reason>`), then run `./scripts/gh-issue-workflow.sh close <issue>` (runs `verify` first).

---

## 2. Core Invariants Quick Reference

Read [`references/invariants.md`](./references/invariants.md) for the complete specification of items 1–21 before modifying a subsystem:

| Area | IDs / Reference | Must-Hold Summary |
| :--- | :--- | :--- |
| **Native UI & Hygiene** | `SEC-G1/G2/G3`, `AQM-LINT-001..014` ([invariants.md §1–2, §9–10, §17](./references/invariants.md)) | 100% native Compose/Glance (zero WebViews); provider hues live only in `ui/theme/Color.kt` (`AQM-LINT-014`); `git config core.hooksPath .githooks`; zero tokens, emails, serials, or local home paths; attributed commits/comments & no auto-closing keywords. |
| **Crypto & Wire Parsers** | `SYS-C1/C2`, `SYS-AUTH1`, `COL-P6`, `COL-USAGE1`, `COL-H7/H8`, `COL-LAN1/LAN2/LAN3` ([invariants.md §3–5, §14, §23](./references/invariants.md)) | Cross-language AES-256-GCM golden vector (`nonce`/`iv`, `capturedAt`); fail-closed parsers; Grok collection and Smart Prime use the official non-inference `grok usage --json` CLI command (shared `resolve_grok_bin`, `stdin=DEVNULL`, 60s collect timeout, never the retired billing HTTP endpoint or `-p`), with sanitized status mapping (`grok_binary_not_found`, `sign_in_required`, `team_managed`, `usage_command_timeout`, `usage_command_failed_exit_<n>`, `parse_error`; stdout/stderr pattern-matched only and never logged/embedded) and one `grok-weekly-credits` bucket (`productBreakdown = []`, `status == "ok"` + numeric non-bool `usedPercent` required); each `productBreakdown` UI checks `isNotEmpty()` for empty/legacy snapshots; `claude` reads only `usageLimits.{checkedAt, windows}` from `~/.t3/caches/claudeAgent.json` (never `auth` or raw file errors; `> 30m` = `stale` with buckets kept & SQLite recording skipped); Grok signed-out is explicit and actionable — missing auth or priming stderr containing `Not signed in` yields `reason = "signed_out"`, `signInRequired = true` (always present, default `false`), provider status `sign_in_required`, and app lease `SIGN IN`; stderr is pattern-matched only, missing auth spawns no subprocess, and recovery is owner-only `grok login` / `grok login --device-code` (never automate login); login LaunchAgent binds Tailscale (never silently loopback); the LAN listener never accepts a bearer token — LAN requests are HMAC-signed (`X-AQM-Signature`, ±120s, single-use nonce) and LAN responses carry `X-AQM-Response-Signature` verified over exact wire bytes before status/JSON handling, failing closed to Tailscale/Gist fallback (primary bearer listener emits no response signature); only RFC1918 addresses are bound; the LAN binds only on a `lanTrustedNetworks` fingerprint match (interface subnet + optional gateway MAC) and fails closed when the list is empty; local names (`.local`, `.home.arpa`, `.home`, `.lan`) resolve through a private-only DNS on both clients; tests never write live user config. |
| **Dashboard & Activity** | `APP-UX8`, `APP-UX9`, `APP-UX10`, `APP-UX1/2/3`, `APP-SYNC1` ([invariants.md §6, §8, §11, §13, §20](./references/invariants.md)) | Bank 3 `QuotaChronographCard` (`resolveWideProviderGroups` order, `inner * 0.72` centre reset), fixed `116dp` `SelectedPoolStrip`, `ActivityBoardCard` (proportional LED dots, row-major Quilt `5h` 5×4 / `24h` 4×6 / `7d` 7×4 / `30d` 5×7, markers below data, one shared callout/legend, `APP-UX10`), `Gemini Pool` naming, `SheetScrollGuard` (`AQM-LINT-011`), `syncMutex` disjoint from `settingsMutex`; ring taps go through `resolveChronographTap` with one callback per tap (`APP-UX9`); AGY 3P pools never say `Claude`. |
| **Widgets & Icons** | `APP-UX6/7`, `APP-SYNC2`, `APP-ICO1/2`, `APP-VER1` ([invariants.md §7, §12, §15–16, §18–19](./references/invariants.md)) | `2x2` Quad Micro-Bento (`fillMaxHeight()`) & `4x3` Provider Deck (`<= 10` Glance children, `AQM-LINT-013`), WorkManager 15m periodic sync (never `OneTimeWorkRequest` in `onUpdate`), full-bleed `#0B0F12` adaptive icon + `<monochrome>`, `1.1.0-<4-char-sha>` version. |
| **Tests & Timeouts** | `APP-TEST1` ([invariants.md §21](./references/invariants.md)) | Never mix `runTest` virtual-time `withTimeout` with `Dispatchers.IO` + `runBlocking { gate.await() }`; 3m Gradle JUnit timeout (`app/build.gradle.kts`) + 5m `verify-all.sh` wall-clock timeout with auto-`jstack`. |
| **Collector Runtime** | `COL-H9` ([invariants.md §22](./references/invariants.md)) | `POST /v1/quota/refresh` runs providers concurrently under a 5s budget; timed-out providers with cached buckets return `stale` preserving pre-normalized burn/projection/status and are not re-recorded; `QuotaStorage` is `RLock`-guarded; server locks never span collection/Gist I/O; Gist publish runs on a single coalescing monotonic worker. |
| **Wireless Pairing** | `OPS-D3` (Issue #46), `OPS-D4` (Issue #30) | `deploy-pixel8pro.sh` inspects only adb log lines appended by its current probe. `--wireless` / `--phone` detect the calling shell's macOS Local Network block (`No route to host`/`EHOSTUNREACH` from `probe_tcp_status` exit `3`, ARP-resolved via `arp_has_host` / `AQM_ARP_PROBE`) and fail fast with `System Settings -> Privacy & Security -> Local Network` guidance without restarting adb or spending a pairing code; a reachable socket (`0`) restarts adb once when only the server is blocked, `adb pair` failures log the same hint, and `warn_if_wireless_tls_pairing_expired` only reads newly appended `SSLV3_ALERT_CERTIFICATE_UNKNOWN`. `--phone` auto-connect applies the same append-only Local Network vs expired-TLS logic. Tests use `AQM_ADB_LOG`, `AQM_TCP_PROBE`, `AQM_ARP_PROBE`, and `AQM_TAILSCALE_BIN=""`. |

---

## 3. Standard Verification Gate (`scripts/verify-all.sh`)

The coordinator runs this before merging any branch (implementers run targeted tests only):

```bash
./scripts/verify-all.sh
```

This executes 5 automated gates:
1. `.githooks/pre-commit` + repo-wide secret & PII scan (`test_repo_hygiene.py`); the same hygiene gate and `.githooks/pre-push.d/` extension run at push time (shared `scripts/check-repo-forbidden-names.sh`)
2. Python collector unit test suite (`python3 -m unittest discover -s collector/tests -v`) plus the offline agent/workflow suite (`./scripts/test-workflow.sh`)
3. Android lint, JUnit unit tests, and debug APK build (`./gradlew --no-daemon lintDebug testDebugUnitTest assembleDebug`) under a 5-minute wall-clock timeout (`AQM_GRADLE_TIMEOUT_SECONDS`, default `300`, auto-dumping `jstack` on timeout) plus a 3-minute per-task Gradle `Test` timeout in `app/build.gradle.kts`.
   - Never run `./gradlew` or `./scripts/verify-all.sh` concurrently across parallel worktrees against the same `~/.gradle` home; wait for sibling runs or isolate `GRADLE_USER_HOME`.
4. APK artifact verification (`app/build/outputs/apk/debug/app-debug.apk`)
5. **Learnings, Bug Ledger & Skill Sync Check**: Verifies living docs (`docs/lessons.md`, `docs/bugs/index.md`, `docs/status.md`, `README.md`, `SKILL.md`), workflow scripts, and that every defect ID in `docs/bugs/index.md` is cross-referenced in `docs/lessons.md`.

---

## 4. Mandatory Unprompted End-of-Task Closeout Protocol

**Never wait for the user to ask you to update docs, record lessons, or update skills/scripts.** The implementer worker updates docs before finishing; the coordinator verifies it happened.

1. **Capture Learnings (`docs/lessons.md`)**: Record non-obvious root causes and review findings in [`docs/lessons.md`](../../../docs/lessons.md) (thematic section + §5 Historical Bug Ledger).
2. **Sync Defect & Status Trackers (`docs/bugs/index.md`, `docs/status.md`)**: Ensure every defect ID is logged in [`docs/bugs/index.md`](../../../docs/bugs/index.md) and cross-referenced in `docs/lessons.md`.
3. **Update `README.md`**: Update immediately if any CLI flag, port, UI path, or deploy step changed.
4. **Codify Reusable Rules (`SKILL.md`, `references/invariants.md`, `scripts/`)**: Keep `SKILL.md` concise (append detailed subsystem specs to `references/invariants.md`) and automate invariants in `scripts/verify-all.sh` or tests.
5. **Proactive Merge, Push & Deploy (coordinator, no nudge)**: Once Gate 2 review is `APPROVED` and `./scripts/verify-all.sh` plus any required emulator evidence pass with high confidence, close the GitHub Issue, merge the pull request into `main` (agents can't push to it directly), run `./scripts/restart-collector.sh` whenever `collector/` changed (it fast-forwards the LaunchAgent's own `main` checkout, restarts it and checks `/v1/health`; never a bare `launchctl kickstart`), and run `./scripts/deploy-pixel8pro.sh --phone` (when `app/` changed; a target flag is mandatory and `--phone` never picks an emulator) in the same turn; it rebuilds at `HEAD` and fails unless the installed `versionName` matches `HEAD` and the app is running. Ask the owner for a 6-digit Wireless Debugging pairing code via `request_secret` only if `SSLV3_ALERT_CERTIFICATE_UNKNOWN` occurs.
