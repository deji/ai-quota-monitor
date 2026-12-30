# Worker notes

This file holds only what is specific to this repository. Orchestration lives in
the global `t3-cheap-workers` (T3 Code) and `orca-cheap-workers` (Orca) skills,
and the workflow reference is `docs/agent-workflow.md`; nothing from those
belongs here. `agent-workflow-migrate upgrade` keeps this file unless
`--refresh-workers-doc` is passed, so fill in the placeholders and keep them
current.

## File ownership

- Workers may edit: the files named in the issue's brief, plus the docs they must
  sync (`docs/lessons.md`, `docs/bugs/index.md`, `docs/status.md`, `README.md`,
  `.agents/skills/orca-quota-engineering/SKILL.md`).
- Workers must not edit: another issue's worktree or branch; build/generated
  output (`app/build/`, `build/`, `__pycache__/`); `.agent-ui-evidence/`; and the
  kit-managed files (`.githooks/commit-msg`, `.githooks/pre-commit`,
  `.githooks/pre-push`, `scripts/agent-commit.sh`,
  `scripts/check-title.sh`, `scripts/gh-issue-workflow.sh`,
  `scripts/gh-triage.py`, `scripts/test-workflow.sh`, `docs/agent-workflow.md`,
  `.github/workflows/title-check.yml`, `.github/pull_request_template.md`, and
  the `agent-workflow-kit` block in `AGENTS.md`). Change those only through
  `agent-workflow-migrate`; `.agent-workflow.conf` is data.
  `.githooks/pre-commit.d/` and `.githooks/pre-push.d/` are repo-owned and the
  migrator never rewrites them. Both extensions pipe into the shared
  `scripts/check-repo-forbidden-names.sh`, which is also repo-owned.
- Dependency changes (`gradle/libs.versions.toml`, `build.gradle.kts` deps) need
  explicit authorization in the brief. Zero WebViews: UI is 100% native Compose.
- One writer per branch/worktree; a dispatched worker does its own task and
  starts no further workers.

## Acceptance gates

```bash
./scripts/verify-all.sh
./scripts/test-workflow.sh
agent-workflow-migrate check .
```

`verify-all.sh` runs five gates: the pre-commit hygiene guard, the collector
unittest suite (including `test_learnings_and_docs_sync_gate`) plus
`test-workflow.sh`, Android lint/JUnit/`assembleDebug`, APK artifact presence, and
the learnings/doc/skill sync check. App-level evidence before review:

- UI change: before/after captures from the emulator (see Local traps) attached to
  `[TESTING]`, or `No emulator UI was exercised.` for collector-only work.
- Collector change: `python3 -m collector collect --json` and the relevant
  `collector/tests` fixtures; collector tests never write live user config.
- Both `app/` and `collector/`: verify the AES-256-GCM relay contract on both
  sides before review.

Workers run only fast, targeted tests; the coordinator owns the single heavy
`verify-all.sh` pass.

## Commits

Workers do not commit unless the brief says so. Implementers commit on the issue
branch through `./scripts/agent-commit.sh` with `Refs #<issue>`; the coordinator
authors the stage comments and closes the issue. Never use `Closes`/`Fixes`/
`Resolves`, and never commit captures or local paths.

## Deploy

`~/code/ai-quota-monitor` is the production checkout: the collector LaunchAgent
runs from it, and `restart-collector.sh` refuses to deploy unless it is on `main`
with no tracked changes. Never develop there; do feature work in a worktree.
Every linked worktree keeps its git data in that checkout's `.git`, so never delete
or move it while `git worktree list` shows others: relink them first (issue #61).

After review is approved and the gates are green, the coordinator lands the
change and deploys in the same turn:

- `collector/` changed: `./scripts/restart-collector.sh`. It fast-forwards the
  LaunchAgent's own checkout (its plist `WorkingDirectory`, not your worktree)
  to `origin/main`, restarts the agent and waits for `/v1/health`. Never use a
  bare `launchctl kickstart`: it restarts whatever that checkout last had.
- `app/` changed: run `./scripts/deploy-pixel8pro.sh --phone` from a checkout at
  the merged `HEAD`. It rebuilds `assembleDebug`, and fails unless the installed
  `versionName` is `1.1.0-<HEAD short SHA>` and the app has a pid after launch.
  `--phone` never resolves to an `emulator-*` serial, so a running emulator can
  stay up.
- If it fails with `SSLV3_ALERT_CERTIFICATE_UNKNOWN`, ask the owner for the
  6-digit Wireless Debugging pairing code. If the phone does not answer at all
  (`arp -n` shows `(incomplete)`), ask the owner to wake it. Never substitute
  the emulator for the real device.
- When asking for pairing details, ask for the phone's Wi-Fi IP and the port
  shown inside the "Pair device with pairing code" dialog. That is not the
  Tailscale `100.x` IP and not the main Wireless debugging connect port. Codes
  are single-use: try `adb pair` once per code and ask for a fresh one after
  any failure.
- Android forgets a paired computer that has not connected for 7 days, which
  probably caused the 2026-12-30 expiry. The owner can turn that off under
  Developer options → Disable adb authorization timeout.
- `No route to host` in the adb log while `arp -n` resolves the phone means a
  macOS Local Network block, not an expired pairing. `--wireless` restarts the
  adb server once for this (#46). If it still fails, the T3 server must be
  running as its launchd service (a separately started `t3 serve` lacks the
  permission), and the owner enables the entries under System Settings →
  Privacy & Security → Local Network.

## Local traps

- Never run `./gradlew` or `./scripts/verify-all.sh` concurrently across
  worktrees sharing `~/.gradle`; wait for the sibling run or isolate
  `GRADLE_USER_HOME`. The Gradle gate has a 300s wall clock
  (`AQM_GRADLE_TIMEOUT_SECONDS`) and dumps `jstack` before killing a stuck
  worker; the per-task JUnit timeout lives in `app/build.gradle.kts`.
- In a fresh worktree there is no `local.properties`, so a raw `./gradlew` fails
  with "SDK location not found". Export
  `ANDROID_HOME="$HOME/Library/Android/sdk"` first; the repo scripts already
  default it.
- Emulator evidence uses the headless local ARM64 AVD `Pixel_8_Pro_Virtual`
  (`emulator-5554`, created with `avdmanager create avd -n Pixel_8_Pro_Virtual
  -d pixel_8_pro`): `orca emulator attach Pixel_8_Pro_Virtual`,
  `orca emulator ax --device emulator-5554`. Install and launch with
  `./scripts/deploy-pixel8pro.sh --emulator` (it starts `MainActivity`
  explicitly; `adb shell monkey` may leave the launcher in front) and capture
  with `./scripts/deploy-pixel8pro.sh --emulator --screenshot <png>`, saved
  outside the repo. Don't type raw `adb install`/`screencap`: the script refuses
  to run without `--phone`, `--emulator` or `--device`, and `--emulator` fails
  rather than fall back to the owner's wireless-attached Pixel
  (`collector/tests/test_deploy_scripts.py`, issue #38).
- `git config core.hooksPath .githooks` must be set in every worktree. The
  pre-commit hook reads `.agent-workflow.conf` and runs every executable in
  `.githooks/pre-commit.d/`; the pre-push hook additionally runs every
  executable in `.githooks/pre-push.d/` with the pushed ref lines on stdin, so
  `--no-verify` commits are still checked. Both `10-repo-hygiene` extensions
  pipe into `scripts/check-repo-forbidden-names.sh`.
  `PRE_COMMIT_EXTRA_EXCLUDES` keeps the secret-regex fixtures in
  `collector/tests/test_repo_hygiene.py` out of the staged-diff secret scan.
- Run Python with `PYTHONDONTWRITEBYTECODE=1` when a check compares trees;
  `__pycache__` is ignored but stale bytecode confuses test discovery.

## Triage notes

`scripts/gh-triage.py` (stage 0, global `issue-triage` skill) may plan or ask for
info but never edits code. Ready issues post `## [PLAN]`, which the coordinator
reviews at the plan gate. When `gh-issue-workflow.sh overlaps` lists a design
issue (for example #26 for Claude), read its owner decisions and open questions
into the plan before posting it, and ask the owner about any that are still open. Split collector-only work (`collector/`) from UI work
(`app/`), and call out shared files that another open issue may be touching.
