# AGENTS.md — ai-quota-monitor

Read [`docs/plan.md`](docs/plan.md) first for architectural authority, then use the **Documentation map** below to load only the specs relevant to your task.
This repository is intended to be hosted publicly on GitHub: **never** put tokens, API keys, passwords, account IDs, device serials, personal emails, or local home paths (`/Users/...`) into any committed file, test fixture, commit message, or PR description.

## What this is

A native Android application (Kotlin + Jetpack Compose, Material 3 Expressive, zero WebViews) and companion quota-collection layer for monitoring AI model subscription quotas, reset windows, and burn-rate trends across multiple coding-agent and model subscriptions (`agy` / Antigravity, `opencode go`, `grok` Build, `claude` via T3 Code, and future providers) on a Pixel 8 Pro (Android 16/17).

## Layout

```text
.agents/skills/          Project-local agent skills (including orca-quota-engineering, Stitch, Android CLI, Compose, Kotlin)
.stitch/                 Stitch design system (DESIGN.md), screen metadata, and downloaded prototype assets
.githooks/               kit hooks (configured by .agent-workflow.conf) + pre-commit.d/ repo checks
.github/                 CI/CD pipelines (lint, test, APK build, secret hygiene, agent title gate) + PR template
app/                     Native Android application (Kotlin, Jetpack Compose, Material 3, Glance widgets)
collector/               Companion macOS quota collector, launchd template, & AES-256-GCM relay service
docs/                    Architecture, agent-workflow reference, wire specs, design docs, workers, lessons, status, bugs
scripts/                 Verification, issue workflow, triage (gh-triage.py), agent commits, title gate, workflows, deploy
skills-lock.json         Locked skill versions installed via npx skills
```

## Hard rules

- **100% Native Android UI (No WebViews)**: All screens, charts, gauges, and animations must be built with native Jetpack Compose and Material 3. Never wrap a web page in a `WebView`.
- **Public-repo secret & PII hygiene**:
  - Enable the pre-commit hook on every clone/worktree: `git config core.hooksPath .githooks`.
  - Never commit `.env`, `local.properties`, `*.jks`, `*.keystore`, `auth.json`, `*.db`, or unredacted captures.
  - Never include real tokens (`Bearer ...`, `eyJ...`, `xai-...`), user IDs, device serial numbers, or local user paths (`/Users/<username>`) in source code, tests, or docs. Use `$HOME` or `~` in documentation and synthetic fixtures (`00000000-0000-0000-0000-000000000000`, `t3-code@bots.invalid`, `user@example.com`) in tests.
- **Scrubbed logs and errors**: Neither the collector nor the Android app may ever log `Authorization` headers, session tokens, or cookies in Logcat, crash reports, or HTTP error messages.
- **Do not invent provider endpoints or wire shapes**: [`docs/providers.md`](docs/providers.md) records the verified quota commands and HTTP wire shapes. Two upstream endpoints (`opencode go` and `grok`) are undocumented and can change shape—always parse defensively and back parsers with fixture tests.
- **Update docs & codify learnings in the same change (unprompted)**: The implementer worker, before it finishes, updates [`docs/lessons.md`](docs/lessons.md), [`docs/bugs/index.md`](docs/bugs/index.md), [`docs/status.md`](docs/status.md), [`README.md`](README.md) (for any run/test/deploy workflow change), and [`.agents/skills/orca-quota-engineering/SKILL.md`](.agents/skills/orca-quota-engineering/SKILL.md), and runs targeted tests for what it touched. The coordinator checks the docs were updated (it does not do the edit itself) and owns the heavy `./scripts/verify-all.sh` and `./scripts/test-workflow.sh` gate.
- **Keep `AGENTS.md` a signpost, never a running log**: Record progress in [`docs/status.md`](docs/status.md), design details in [`docs/design/`](docs/design/README.md), and defects in [`docs/bugs/`](docs/bugs/README.md).

## Documentation map (progressive discovery)

| Topic | Where to read / update |
| :--- | :--- |
| Architecture, options analysis, & phased build plan | [`docs/plan.md`](docs/plan.md) |
| Provider quota wire specs (`agy`, `opencode go`, `grok`) & normalization schema | [`docs/providers.md`](docs/providers.md) |
| Stitch UI/UX workflow, `DESIGN.md`, screen inventory, & Compose mapping | [`docs/design/README.md`](docs/design/README.md) |
| Agent workflow reference, issue lifecycle, attribution, titles, & agent commits | [`docs/agent-workflow.md`](docs/agent-workflow.md), [`docs/workers.md`](docs/workers.md) |
| Architectural lessons, invariants, & historical bug post-mortems | [`docs/lessons.md`](docs/lessons.md), [`.agents/skills/orca-quota-engineering/SKILL.md`](.agents/skills/orca-quota-engineering/SKILL.md) |
| Current project state, installed skills, & open decision gates | [`docs/status.md`](docs/status.md) |
| Bug tracker lifecycle, filing template, & defect registry | [`docs/bugs/README.md`](docs/bugs/README.md), [`docs/bugs/index.md`](docs/bugs/index.md) |

<!-- agent-workflow-kit:start -->
## Agent workflow (GitHub Issue-First)

This repository uses the GitHub Issue-First Workflow, enforced by `.githooks/` and
`scripts/`. Settings live in `.agent-workflow.conf`, which is data only and is
never sourced by any script.

**Hard rules**

- Every bug or feature is filed as a GitHub Issue **before** implementation:
  `./scripts/gh-issue-workflow.sh create "<title>" "<body>"`.
- Every stage is an attributed comment on that issue:
  `./scripts/gh-issue-workflow.sh comment <n> <plan|implementation|testing|review|lessons> "<body-or-@file>" --agent <slug> --model <model> [--effort <level>]`
  (or `--human`). `verify` refuses any stage without a `_Contributor:_` line, and
  `comment` never posts the same stage body twice.
- The fifth stage, `[LESSONS]`, records what the issue taught and where each
  lesson is now encoded. Push every lesson as far left as it will go — script or
  test → lint/hook/ci → skill → docs/memory — and prove each new guard fails on
  the original bug:
  `- Strict Mode calls updaters twice. Encoded: lint — viewer/eslint.config.js no-restricted-syntax`
  Kinds are `script`, `test`, `lint`, `hook`, `ci`, `skill`, `docs`, `memory`, or
  `issue #<n>`, optionally comma-separated. A lesson encoded only in docs or
  memory must add `why not further left: <reason>`; work that taught nothing says
  `No new lessons: <reason>`. `LESSONS_REQUIRED="false"` opts a repository out.
- A harness's private memory (Claude memory, Antigravity knowledge, …) is invisible to the other agents working here. Anything another agent would need — owner preferences, traps, rules — goes into the repository in the same change; `memory` alone never satisfies `[LESSONS]`.
- Commits use `Refs #<n>`, never a GitHub auto-closing keyword (`Closes`,
  `Fixes`, `Resolves`, …). The issue closes only through
  `./scripts/gh-issue-workflow.sh close <n>` after all five stages exist, in
  order. Post the `[PLAN]` **before** the first `Refs #<n>` commit: `verify`
  refuses a commit authored before the plan, or a stage posted before the
  one it follows.
- Agents commit through `./scripts/agent-commit.sh` with an
  `<agent>@bots.invalid` identity; it appends the owner's `Co-authored-by:`
  trailer. Bot identities outside the reserved `.invalid` TLD are refused.
- Never commit tokens, keys, passwords, device serials, real email addresses,
  non-synthetic UUIDs, or local home paths (`/Users/...`, `/home/...`). Use
  `$HOME`, `~`, and `user@example.test` / `*@bots.invalid` fixtures.
- Agent-opened PR and issue titles carry their identity:
  PRs `[<agent> <model> <effort>] <summary>`, issues `[<agent>] <summary>` or
  `[<agent> <model> <effort>] <summary>`. `scripts/check-title.sh` enforces it in
  CI.

**Verification**

```bash
./scripts/test-workflow.sh   # offline workflow suite (stub gh, no network)
./scripts/verify-all.sh               # the repository's own verification command
```

## Coordinators and workers

Non-trivial work runs through a coordinator that follows the global skill for its
harness — `t3-cheap-workers` in T3 Code, `orca-cheap-workers` in Orca. Those
skills own model choice, quota, effort, review pairing, and the closeout guard;
nothing in this repository restates them. Keep one writer per branch or worktree,
and a dispatched worker does its own task without starting further workers. The
coordinator posts the mandatory `[LESSONS]` stage after review and before `close`.
Repository-specific file ownership, acceptance gates, and deploy steps live in
`docs/workers.md`; the full workflow reference is `docs/agent-workflow.md`.

## Autonomy

**Autonomy by default.** The owner wants every agent, in every harness, to finish work end to end without check-ins:

- **Land it yourself** when a non-author review approves, the gate is green, and one `git revert` would undo the change. Merge to the default branch, then close the issue, tag, and deploy where the repository's own docs say to. Don't ask first.
- **Detect, then roll back.** After merging, rerun the repository's verification on the updated default branch, and after a deploy, check its health yourself. If either is red, **revert the merge yourself** (or run the repository's rollback command), push, note it on the issue, and fix forward through a new issue. Tell the owner afterwards; there's nothing to ask.
- **Decide yourself:** whether to orchestrate or work directly, which fallback to use, how to land. When a safe, reversible default exists, pick it and say which in your report.
- **Replace, don't add.** When a change supersedes an old mechanism (a script, skill, doc or automation), remove the old one in the same change. Never leave both side by side.
- **Escalate only** for an irreversible or destructive action (data loss, history rewrite, deleting repositories or releases); a change to secrets, credentials, payments, auth or permissions; a secret or pairing code only the owner has; a product decision only the owner can make; blockers or low-confidence verification that remain after 2 review cycles; or every provider exhausted with no way to finish directly. Escalate once and concisely, with your recommendation, and keep working on everything else.
<!-- agent-workflow-kit:end -->
