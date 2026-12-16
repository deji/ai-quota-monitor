# Agent workflow reference

This reference is managed by agent-workflow-kit — do not edit it, because
`agent-workflow-migrate upgrade` rewrites it — and orchestration (models, quota,
effort, review pairing, and the closeout guard) lives in the harness skills
(`t3-cheap-workers` in T3 Code, `orca-cheap-workers` in Orca), not here.

## Issue triage (stage 0)

Open issues may be triaged beforehand (on a schedule or manually) using the
global `issue-triage` skill and `scripts/gh-triage.py`. Triage is stage 0: it
comments and labels only, never edits code or deploys.

- `ready`: posts a `## [PLAN]` through `scripts/gh-issue-workflow.sh comment <n> plan`,
  which becomes the `[PLAN]` stage of the Issue-First loop below (the coordinator
  reviews it at the plan gate rather than re-planning from scratch).
- `needs-info` (plus `rfc` when a design choice is required), `duplicate`, or
  `wontfix`: posts an attributed `## [TRIAGE] <outcome>` comment scrubbed through
  `.githooks/commit-msg`, updates labels, and closes duplicates/wontfix issues as
  not planned. `[TRIAGE]` is not a lifecycle stage, so `verify` ignores it.
- Optional `.agent-workflow.conf` keys: `TRIAGE_LIMIT` (default `3`) and
  `TRIAGE_MIN_AGE_MINUTES` (default `15`).
- `parked`: the owner parks an issue with the `parked` label, and triage skips
  it. The parking comment says what would bring it back, on a line of its own:
  `Unpark when: <condition>`. The convention is not enforced.
  `./scripts/gh-triage.py parked` lists open parked issues read-only, with the
  days since the label was added and the newest `Unpark when:` line, or
  `no unpark condition`; `--repos-file <path>` runs it over a list of
  repositories (such as `agent-workflow-kit/rollout-repos`), and `--json` prints
  machine-readable rows. Unparking stays the owner's call: remove the label.

## The Issue-First loop

Every bug or feature follows the GitHub Issue-First Workflow enforced by
`scripts/gh-issue-workflow.sh` and `.githooks/commit-msg`:

```bash
# 0. Create the GitHub Issue FIRST (scrubbed for secret/PII hygiene automatically)
./scripts/gh-issue-workflow.sh create "<title>" "<problem-and-scope>" "enhancement"

# Before planning a shared skill, template, or any file another session may be
# editing, list the open PRs and issues that touch it.
./scripts/gh-issue-workflow.sh overlaps --exclude <issue-number> <path>...

# 1. Record the plan (Gate 1 — plan review BEFORE implementation).
./scripts/gh-issue-workflow.sh comment <issue-number> plan "<plan-and-gate1-review-markdown-or-@file>" \
  --agent <planner-agent> --model <planner-model> --effort high

# 2. Dispatch implement/review per your harness skill, then record
#    Implementation and Testing on the issue.
./scripts/gh-issue-workflow.sh comment <issue-number> implementation "<summary-of-changes>" \
  --agent <implementer-agent> --model <implementer-model> --effort high
./scripts/gh-issue-workflow.sh comment <issue-number> testing "<verify-output>" \
  --agent <implementer-agent> --model <implementer-model> --effort high

# 3. Record the verdict from the read-only, non-author reviewer.
./scripts/gh-issue-workflow.sh comment <issue-number> review "<verdict>" \
  --agent <reviewer-agent> --model <reviewer-model> --effort medium

# 4. Record the lessons stage: one encoded guard per lesson (script/test/lint/
#    hook/ci first, then skill, then docs/memory; memory alone is refused), or
#    "No new lessons: <reason>".
./scripts/gh-issue-workflow.sh comment <issue-number> lessons "<what the issue taught, and where each lesson is now encoded>" \
  --agent <coordinator-agent> --model <coordinator-model> --effort high

# 5. Verify all five stages exist in order (plan before the first Refs commit),
#    then close.
./scripts/gh-issue-workflow.sh verify <issue-number>
./scripts/gh-issue-workflow.sh close <issue-number>
```

The commands above are the shape, not a fixed assignment: your harness skill
picks the concrete model for each stage, and the repository's own
`docs/workers.md` names anything else that is specific to it.

`overlaps` prints one line per open pull request or issue that touches a path
(an exact file or a directory prefix), exits 2 when it found any, and exits 1
when a gh call fails rather than reporting no overlaps.

A repository whose history was rewritten can set `FORBID_COMMIT_HASHES="true"`
in `.agent-workflow.conf`: `comment` then refuses a body that cites a commit
hash which resolves locally, because the hash will go stale. Describe the change
in prose instead.

A coordinator model plans, delegates and reviews; it does not implement its own
issue. `COORDINATOR_MODELS` in `.agent-workflow.conf` lists those models as
space-separated shell globs. `comment` refuses an `[IMPLEMENTATION]` stage from
one of them, and `verify` refuses the same on the issue by reading the
`_Contributor:_` line, unless the body carries a line giving the reason:

```text
Coordinator-implemented: trivial, 12 lines
```

`--human` is exempt, and an empty `COORDINATOR_MODELS` disables the guard.

### UI evidence

UI screenshots are opt-in per repository. When `.agent-workflow.conf` sets
`UI_EVIDENCE_ENABLED="true"` and a `UI_PATH_REGEX`, each plan comment must also
contain exactly one line, either `UI evidence: before-and-after` or
`UI evidence: none`. A before-and-after plan captures the pre-change screenshot
before any UI file is edited:

```bash
./scripts/gh-issue-workflow.sh before-shot <issue-number> --attach "$TMPDIR/before.png#Before: previous screen"
```

`.githooks/commit-msg` refuses a UI commit until that receipt is registered, and
the testing comment must attach the same Before shot plus the After shot. A
testing comment for work that never opened a UI includes the exact sentence
`No emulator UI was exercised.`

While UI evidence is disabled (the default), none of this is required and
`before-shot` refuses to run with instructions to enable it.

### Attribution, agent commits, and titles

Every stage comment opens with an attributed contributor line:

```markdown
## [IMPLEMENTATION]

_Contributor: `<agent>` (`<model>`, effort: `<effort>`)_

...body...
```

Agents commit through `scripts/agent-commit.sh`:

```bash
./scripts/agent-commit.sh --author-name "T3 Code" --author-email "t3-code@bots.invalid" \
  -m "feat: ..." -m "Refs #<number>"
```

It requires a `.invalid` bot identity (never a GitHub noreply address), appends
`Co-authored-by: <owner> <id+login@users.noreply.github.com>` (resolved through
`gh api user`, or `AWK_CO_AUTHOR_EMAIL`), allowlists only safe `git commit` flags
(`-a`, `--all`, `--allow-empty`, `-q`, `--quiet`, `--dry-run`, `-v`, `--verbose`,
plus a `-- pathspec` tail), unsets both skip variables, validates the composed
message with `.githooks/commit-msg`, and commits with
`git -c core.hooksPath=<repo>/.githooks commit`.

`.githooks/commit-msg` enforces the rest: no secrets, PII, or local home paths; a
`Refs #<n>` line once `origin` exists (or with `AWK_REQUIRE_ISSUE_REF=1`); no
GitHub auto-closing keywords (even on merges, and even with
`AWK_SKIP_ISSUE_REF=1`); a non-bot `Co-authored-by:` trailer whenever the author
or committer is bot-shaped; and the UI before-shot receipt when UI evidence is
enabled.

The repository's own `.githooks/commit-msg.d/` checks run inside `commit-msg`
after the kit's, with the message path as `$1`, so they also see every issue
title, body, label and comment the workflow scripts post, and every message
`pre-push` audits. An entry that can't run, or exits non-zero, refuses the text.
The kit never writes there.

The repository's own `.githooks/pre-push.d/` checks run on `git push` after the
kit's range audit and `pre-commit`, receiving git's remote name/URL as arguments
and the pushed ref lines on stdin, so a commit made with `--no-verify` is still
gated. The kit never writes there.

Titles and pull requests:

- `scripts/check-title.sh` runs locally and in CI
  (`.github/workflows/title-check.yml`). An agent PR title reads
  `[<agent> <model> <effort>] <summary>`; an agent issue title reads
  `[<agent>] <summary>` or `[<agent> <model> <effort>] <summary>`. On PRs it also
  rejects GitHub auto-closing keywords in the PR body and in `base..head`
  commits (even on human PRs) while leaving human titles untouched.
- PRs use `.github/pull_request_template.md`: a `Refs #N` plan line, a
  `Models: plan: … · build: … · review: …` line, the verification output block,
  and the `Opened by <Agent>, <owner>'s build agent.` footer the title check
  detects.
- `./scripts/test-workflow.sh` is the offline gate for all of the above (stub
  `gh`, no network) and belongs in the repository's own verification command.
