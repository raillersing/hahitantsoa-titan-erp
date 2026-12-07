# Agent Command Runbook

Repo-scoped Codex skills under [`.agents/skills/`](../../.agents/skills) may accelerate
repetitive Codex tasks, but this runbook remains the canonical command source of truth.
Cross-agent bridges live in [tooling/antigravity-workflow.md](tooling/antigravity-workflow.md),
[tooling/opencode-workflow.md](tooling/opencode-workflow.md), and
[cross-agent-compatibility.md](cross-agent-compatibility.md).

## Purpose

This runbook defines the standard command patterns for ERP agent tasks.

These commands assume a native WSL/bash execution context unless a task explicitly
documents an approved Windows-to-WSL bridge mode.

The assigned execution profile must come from
[`agent-profiles.md`](agent-profiles.md), not from agent self-inference.

Task-start baseline is part of the task itself. No separate human pre-baseline command
should be required before every prompt.

Always run important terminal work through:

```sh
scripts/dev/erp-logged-run task-name <<'EOF'
commands
EOF
```

Do not replace this heredoc workflow with inline `bash -c`.

If the agent is already inside WSL, do not wrap commands with `wsl`, `wsl.exe`,
`wsl -d`, PowerShell, `cmd.exe`, or Windows path indirection.

If the agent is Windows-hosted and no approved bridge mode is explicitly authorized,
remain plan-only and propose the WSL heredoc commands for the human supervisor instead of
executing them.

Before trusting static queue or state docs, run a live, local read-only baseline using
the relevant subset of:

- `git log --oneline --decorate -8`
- `git status --short`
- `gh pr list`
- `bash scripts/dev/erp-orchestrator-state-check`
- `bash scripts/dev/erp-task-queue-validate`
- `bash scripts/dev/erp-worktree-list-validated`

If static docs disagree with the live baseline, report the mismatch and follow the live
baseline.

Remote synchronization is a separate, explicitly authorized operation from a clean,
expected worktree. The task-start baseline must never fetch, pull, switch branches,
reset, stash, or otherwise mutate Git state.

Root dirty-state preflight rule:

- Before starting a new task branch or worktree, verify the root repository on `main`
  is clean enough to serve as the canonical baseline.
- If root `main` contains unrelated dirty or untracked files, stop and report the exact
  paths before creating or resyncing a task worktree.
- Do not treat root dirtiness as harmless background noise; it is a workflow hard stop

### Worktree debt prevention

Before creating a task or review worktree, enumerate existing ERP worktrees and
classify each as `active`, `preserve`, or `obsolete`. Do not create a new copy
for a retry: reuse the existing lot worktree unless the orchestrator records a
blocking filesystem or ownership reason. Review agents are non-mutating by
default, so a review should not create commits or a `review2` branch.

At lot finalization, record the verdict and owner, then, after the merged PR's
exact-SHA `main` CI is green, automatically remove its clean task worktree and
local branch. Preserve dirty worktrees, R7B, and unmerged
security or data-integrity changes. Temporary reports and captures are deleted
after their evidence is transferred to the durable roadmap or PR record.
  until the operator confirms the intended baseline.

Root `main` hygiene rules:

- **No implementation work in root `main`.** All product-code changes must go through
  dedicated task worktrees. Root `main` is for merging PRs, syncing, and cleanup only.
- **Root `main` must be clean before and after every task.** Before starting a new task,
  verify `git status --short` produces no output in the root worktree. After finishing
  a task (merge + cleanup), verify again that root main is restored to a clean state.
- **If root `main` is dirty after finalization, it is a hard stop.** The agent must
  inspect and classify each dirty path, preserve any useful content, and restore from
  `origin/main` before proceeding to the next task.

Docker/worktree/branch hygiene rules:

- **Targeted Docker cleanup:** Always run `docker compose -p <PROJECT> down --remove-orphans`
  before deleting a worktree. Never pass `-v`. Never run global Docker prune.
- **Git worktree remove:** Always use `git worktree remove <path>` instead of manual
  `rm -rf`. Always run `git worktree prune` after worktree deletion.
- **Delete merged branches:** After a PR is merged and main CI is green, the protected
  root finalizer deletes the clean local branch automatically. Delete the remote branch
  only as a separate, explicitly authorized action, then prune stale tracking refs with
  `git remote prune origin`.
- **Final verification must include:**
  1. `git status --short` — root main must be clean
  2. `git worktree list` — no orphaned worktrees
  3. `docker compose ls -a` — no stale Compose projects
  4. `docker ps -a --filter "label=com.docker.compose.project"` — no stale containers

## Recurring Error Matrix

When a repeated workflow error appears, use
[`docs/audits/F151D_RECURRING_ERRORS_TO_SKILLS_MATRIX.md`](../audits/F151D_RECURRING_ERRORS_TO_SKILLS_MATRIX.md)
as the first routing aid.

- Match the symptom to the error pattern.
- Load the listed skill(s) before improvising a workaround.
- Run the listed validation command(s) before trusting the recovery.
- Stop if the matrix says the issue is a hard stop or would require forbidden scope.

## Integrated Task-Start Baseline

Executable agent tasks must begin by running the project-approved task-start baseline as
their first command.

Use:

```sh
scripts/dev/erp-logged-run task-start <<'EOF'
set -euo pipefail

bash scripts/dev/erp-agent-task-start
EOF
```

Plan-only agents must propose the same baseline to the human supervisor and wait. They do
not execute it themselves.

## Knowledge Graph Consultation

Before any implementation task, consult sources in this order:

1. Read `docs/architecture/application-map/README.md` and select only the normative
   map relevant to the approved scope.
2. Compare the build SHA in `graphify-out/GRAPH_REPORT.md` with current `main`, then
   inspect only relevant Graphify entities, communities, or dependency paths.
3. Use `rg` and targeted file reads only for details not answered by those sources.
4. Apply the ERP Ponytail ladder before writing code.

Agents report Graphify freshness but do not update it from task worktrees. The
orchestrator performs one update from clean `main` before structural work when stale,
or after structural code, route, model, API-contract, or dependency changes merge.
Documentation-only changes do not require graph regeneration.

The consultation order is defined in AGENTS.md "Knowledge consultation and durable memory".
The ERP Ponytail ladder is defined in AGENTS.md "Anti-overengineering ladder (ERP Ponytail)".

## Standard Task Start

Run the integrated task-start baseline before any edit:

```sh
scripts/dev/erp-logged-run task-start <<'EOF'
set -euo pipefail

bash scripts/dev/erp-agent-task-start
EOF
```

When available after merge of F138B/F138C, also run:

```sh
scripts/dev/erp-logged-run task-preflight <<'EOF'
set -euo pipefail

scripts/dev/erp-worktree-preflight
EOF
```

For profile-specific work, the post-F138B/F138C standard becomes:

```sh
scripts/dev/erp-logged-run task-preflight-profile <<'EOF'
set -euo pipefail

scripts/dev/erp-worktree-preflight backend
scripts/dev/erp-worktree-preflight frontend
scripts/dev/erp-worktree-preflight agent-tools
scripts/dev/erp-worktree-preflight agent-ci
EOF
```

Run only the profile that matches the active task.

## Standard Backend Commands

Fast local backend static validation:

```sh
scripts/dev/erp-logged-run backend-static <<'EOF'
set -euo pipefail

scripts/dev/erp-quality-check backend-static
EOF
```

When F138B/F138C is merged, backend local DB-backed orchestration must use:

```sh
scripts/dev/erp-logged-run backend-compose-config <<'EOF'
set -euo pipefail

scripts/dev/erp-backend-compose-ci config --quiet
scripts/dev/erp-backend-compose-ci config --services
EOF
```

```sh
scripts/dev/erp-logged-run backend-compose-up <<'EOF'
set -euo pipefail

scripts/dev/erp-backend-compose-ci up -d db redis backend
EOF
```

```sh
scripts/dev/erp-logged-run backend-compose-exec <<'EOF'
set -euo pipefail

scripts/dev/erp-backend-compose-ci exec -T backend python backend/manage.py check
scripts/dev/erp-backend-compose-ci exec -T backend python -m pytest tests/backend -q
EOF
```

```sh
scripts/dev/erp-logged-run backend-compose-run <<'EOF'
set -euo pipefail

scripts/dev/erp-backend-compose-ci run --rm backend python -m ruff check backend tests
EOF
```

When `backend/` or `tests/backend/` changes, select the level in the proportional matrix
in `pr-quality-gates.md`. Focused pytest plus touched-scope Ruff is sufficient for an
`L1` local loop; widen for subsystem impact or a mandatory risk override:

```sh
scripts/dev/erp-logged-run backend-focused-quality <<'EOF'
set -euo pipefail

scripts/dev/erp-backend-compose-ci run --rm backend python -m ruff check backend/apps/changed_app tests/backend/changed_test.py
scripts/dev/erp-backend-compose-ci run --rm backend python -m pytest tests/backend/path_or_module.py -q
EOF
```

Do not deliberately defer predictable touched-scope Ruff failures to PR CI.

```sh
scripts/dev/erp-logged-run backend-compose-down <<'EOF'
set -euo pipefail

scripts/dev/erp-backend-compose-ci down
EOF
```

If F138B/F138C is not merged yet, these wrapper commands are target-state commands and
must be treated as pending repository capability.

## Standard Backend Validation Wrappers

Backend validation now uses three wrappers:

- `scripts/dev/erp-backend-fast` for focused slice validation
- `scripts/dev/erp-backend-ci` only for an explicit local full-suite escalation or a
  phase integration checkpoint; it is not the normal response to an `L3` risk
- `scripts/dev/erp-backend-migration-guard` for migration-sensitive tasks

## Fast Local Validation

For a bounded implementation change, use the change-aware local loop before the
complete gate:

```sh
scripts/dev/erp-logged-run local-fast <<'EOF'
set -euo pipefail
scripts/dev/erp-local-fast --base origin/main \\
  --backend-tests tests/backend/path_or_module.py
EOF
```

Repeat `--backend-tests` or use `--frontend-tests` for each explicit target. The
helper automatically runs `git diff --check`, touched-scope static checks, selected
tests, and the frontend build when applicable. It stops on mandatory-risk paths and
directs the agent to the complete backend/frontend gate. Do not use
`--allow-no-tests` for a claimed behavior fix unless the report explicitly records
the resulting `UNCONFIRMED` evidence.

The GitHub backend gate uses four deterministic test-file shards, each with its own
PostgreSQL and Redis services. This reduces wall-clock time without using shared
database workers. The full local wrapper remains the fallback when diagnosing a
cross-file or concurrency-sensitive failure.

## Backend Productivity Report

After each backend PR finalizes, add a short backend productivity report to the PR
body or final repo-facing report. Keep it lightweight and evidence-based.

## Phase Closeout Validation

Do not postpone a lot's proportional validation or PR/main CI. Once every approved lot
of a phase is merged and its exact-SHA `main` CI is green, the orchestrator runs one
read-only phase closeout: complete affected-stack gates, changed end-to-end journeys,
and the relevant role, responsive, or operational checks. Consolidate ordinary findings
into one subsequent corrective bundle; fix security, authorization, integrity, migration,
financial, concurrency, CI, and release-blocking failures immediately.

Include:

- task ID and title
- agent used
- backend worktree and branch
- selected backend skills
- whether the Backend Skill Plan was present before coding
- whether selected skills were actually used
- local validation commands run
- focused validation result
- migration guard result, if applicable
- selected validation level and full backend wrapper result only when applicable
- PR number
- PR CI first-pass result
- number of CI attempts before green
- merge SHA
- exact-SHA `main` CI result
- total elapsed time if known
- blockers or hard stops
- rework reason, if any
- final outcome

Interpretation guidance:

- Good outcome: small PR, skill plan present, relevant skills only, focused tests used
  during development, proportional gate and mandatory risk overrides satisfied, PR CI
  green first try or with an understood repair, exact-SHA `main` CI green
- Warning signs: all skills selected by default, no skill plan, migration guard skipped
  on model changes, only focused pytest when the matrix or a risk override requires
  broader evidence, PR CI fails from a predictable local issue, backend and frontend
  scope mixed
- Do not optimize for raw speed alone.
- Do not reward large PRs.
- Do not treat PR count as productivity.
- Prioritize merge reliability, safety, and reduced rework.

Minimal future-report template:

```md
### Backend Productivity Report

- Task: F153X - Short title
- Agent: Agent A / Agent B / ...
- Worktree/branch: `...`
- Skills used: `...`
- Skill plan present before coding: yes/no
- Skills actually used: yes/no + short note
- Local validation: `...`
- Focused result: pass/fail
- Migration guard: pass/fail/n-a
- Backend CI wrapper: pass/fail
- PR: #123
- PR CI first pass: pass/fail
- PR CI attempts: 1/2/...
- Merge SHA: `...`
- Exact-SHA main CI: pass/fail
- Elapsed time: `...`
- Blockers/hard stops: `...`
- Rework reason: `...`
- Final outcome: `...`
```

## Backend Skill Plan

Before any backend implementation, include a short Backend Skill Plan:

- Task slice: one sentence about the backend slice
- Selected skills: only the relevant backend specialist skills
- Validation plan: selected `L0`–`L4` level, focused command, applicable risk override,
  and full wrapper only when that level requires it
- Hard stops: auth/security, payment/idempotency, transaction/data-integrity, migration drift, API contract ambiguity, CI failure, scope drift, `.env`/secret need
- Completion plan: PR checks, head-SHA merge protection, exact-SHA main CI, cleanup after main CI success

Skill selection shortcuts:

- auth/session/permissions -> `erp-backend-auth-permission-auditor`
- migrations -> `erp-backend-migration-guardian`
- payments/refunds -> `erp-backend-payment-idempotency`
- reservations/locking -> `erp-backend-transaction-concurrency`
- contracts -> `erp-backend-api-contracts`
- invariants/data consistency -> `erp-backend-data-integrity`
- test repair or slice selection -> `erp-backend-test-triage`
- backend PR finish line -> `erp-backend-pr-finalizer`

Fast backend loop example:

```sh
scripts/dev/erp-logged-run backend-fast <<'EOF'
set -euo pipefail

scripts/dev/erp-backend-fast tests/backend/test_identity_api.py -q
EOF
```

Explicit local full-backend escalation (not the default for `L3`/`L4`):

```sh
scripts/dev/erp-logged-run backend-ci <<'EOF'
set -euo pipefail

scripts/dev/erp-backend-compose-ci run --rm backend python backend/manage.py check
scripts/dev/erp-backend-ci
EOF
```

Migration-sensitive backend tasks should use the migration guard:

```sh
scripts/dev/erp-logged-run backend-migration-guard <<'EOF'
set -euo pipefail

scripts/dev/erp-backend-migration-guard
EOF
```

## Backend Skills Selection Guide

Use the smallest specialist skill that matches the backend risk:

- `erp-backend-test-triage` for focused test selection, failure reproduction, and documented local full-suite escalation only when necessary
- `erp-backend-migration-guardian` for migrations, schema drift, and non-destructive validation
- `erp-backend-auth-permission-auditor` for DRF permissions, object-level access, and sensitive actions
- `erp-backend-transaction-concurrency` for atomicity, locking, race conditions, and rollback behavior
- `erp-backend-payment-idempotency` for payment, refund, receipt, and replay-safety slices
- `erp-backend-api-contracts` for endpoint shape, error shape, pagination, and frontend compatibility
- `erp-backend-data-integrity` for lifecycle invariants, stock movement, audit fields, and domain consistency
- `erp-backend-pr-finalizer` for proportional local evidence, applicable migration gate,
  scope, and independent-review readiness before PR

General rule:

- start with `erp-backend-test-triage` when the failure or slice is unclear
- add exactly one specialist skill for the dominant risk area unless the backend slice genuinely spans multiple risks
- stop and re-scope if finishing would require backend code, script, manifest, or `.github/` changes

## Standard Frontend Commands

Frontend tasks start with a frontend-only scope check after F138B/F138C merge:

```sh
scripts/dev/erp-logged-run frontend-preflight <<'EOF'
set -euo pipefail

scripts/dev/erp-worktree-preflight frontend
EOF
```

Passing a profile to `erp-worktree-preflight` already runs the matching scope guard;
do not invoke the guard a second time in the same preflight.

Standard frontend validation (F152B — wrapped):

```sh
scripts/dev/erp-logged-run frontend-quality <<'EOF'
set -euo pipefail

scripts/dev/erp-frontend-ci
EOF
```

The full frontend wrapper (`scripts/dev/erp-frontend-ci`) performs:
1. Frontend scope guard
2. Automatic `npm ci` when vitest/tsc/vite are missing in `node_modules`
3. `npm test`
4. `npm run build`
5. Manifest integrity check — fails if `package.json` or `package-lock.json` changed
   unexpectedly

Use it for `L3`/`L4`, dependency/build configuration changes, or a mandatory risk
override. For `L1`/`L2`, run affected Vitest files and a production build when shipped
frontend source changes. Run only the relevant Playwright journey when browser-level,
routing, responsive, or integration behavior requires it.

It never runs `npm audit fix`.

Fast existing helper (pre-F152B, kept for compatibility):

```sh
scripts/dev/erp-logged-run frontend-quality-helper <<'EOF'
set -euo pipefail

scripts/dev/erp-quality-check frontend
EOF
```

## Standard Docker Agent Cleanup

_Introduced in F149A._

Agent CI Docker containers, networks, and volumes can accumulate across multiple
backend validation sessions. Use `scripts/dev/erp-docker-agent-cleanup` to
safely clean up resources created by `compose.agent-ci.yaml`.

Dry-run by default. Use `--apply` to perform changes:

```sh
scripts/dev/erp-logged-run docker-agent-cleanup <<'EOF'
set -euo pipefail

bash scripts/dev/erp-docker-agent-cleanup --apply
EOF
```

If the original task worktree was already removed, target the former worktree's Compose
project explicitly by basename:

```sh
scripts/dev/erp-logged-run docker-agent-cleanup-recovery <<'EOF'
set -euo pipefail

bash scripts/dev/erp-docker-agent-cleanup \
  --project-name hahitantsoa-titan-erp-task-name
EOF
```

To also remove agent CI volumes (postgres and redis test data), which speeds up
cleanup but destroys cached test state:

```sh
scripts/dev/erp-logged-run docker-agent-cleanup-with-volumes <<'EOF'
set -euo pipefail

bash scripts/dev/erp-docker-agent-cleanup --apply --dangerous-allow-volume-removal
EOF
```

**Rules:**
- The wrapper never removes Docker volumes without the
  `--dangerous-allow-volume-removal` flag. This prevents accidental data loss.
- The wrapper never touches n8n or any container not created by
  `compose.agent-ci.yaml`.
- The wrapper defaults to the active worktree basename because Docker Compose project
  naming follows the worktree directory name in this repository.
- `--project-name` is the approved recovery path when the original worktree no longer
  exists; only ERP-prefixed project names are allowed.
- Backend/frontend dependency caches (`.venv`, `~/.cache/pip`, `node_modules`,
  `~/.npm`) are never affected.
- Running `erp-docker-agent-cleanup` is safe even when no ERP containers exist;
  it reports "none found" and exits cleanly.
- To keep test environments fast without keeping orphan containers alive, run the
  cleanup after each backend session and use `--dangerous-allow-volume-removal`
  sparingly — preserved volumes avoid expensive postgres/redis data rebuilds.

## Standard PR, CI, And Main CI Commands

Before commit:

```sh
scripts/dev/erp-logged-run task-final-checks <<'EOF'
set -euo pipefail

git diff --check
git status --short
EOF
```

Create a commit:

```sh
scripts/dev/erp-logged-run task-commit <<'EOF'
set -euo pipefail

git add path1 path2
git commit -m "type(scope): concise summary"
EOF
```

Push branch:

```sh
scripts/dev/erp-logged-run task-push <<'EOF'
set -euo pipefail

git push -u origin branch-name
EOF
```

Open or inspect a PR:

```sh
scripts/dev/erp-logged-run task-pr <<'EOF'
set -euo pipefail

gh pr view branch-name --json number,url,state,mergeable,headRefName,baseRefName,title 2>/dev/null || \
gh pr create --base main --head branch-name --title "title" --body "body"
EOF
```

Wait for PR CI:

```sh
scripts/dev/erp-logged-run task-pr-checks <<'EOF'
set -euo pipefail

gh pr checks pr-number --watch --interval 30
EOF
```

Inspect main CI after merge:

```sh
scripts/dev/erp-logged-run task-main-ci <<'EOF'
set -euo pipefail

gh run list --branch main --limit 5
gh run watch run-id --interval 30
EOF
```

Human merge remains mandatory unless a task explicitly says otherwise.

Root-only finalization rule:

- PR finalization is a separate phase from PR creation.
- Task worktrees may commit, push, open PRs, and wait for PR CI.
- The main-root worktree at `/home/raillersing/projects/hahitantsoa-titan-erp`
  may merge PRs, sync `main`, wait for post-merge `main` CI, remove task worktrees, and
  delete task branches using `scripts/dev/erp-pr-finalize-from-root`.
- A dedicated task worktree may finalize its own PR using
  `scripts/dev/erp-pr-worktree-finalize` (see below).
- Do not run raw `gh pr merge` from any worktree. Always use the approved wrapper.
- Do not use `gh pr merge --delete-branch` from a task worktree.

Root-main finalization helper:

```sh
scripts/dev/erp-logged-run task-pr-finalize <<'EOF'
set -euo pipefail

scripts/dev/erp-pr-finalize-from-root PR-NUMBER \
  --task-worktree /home/raillersing/projects/hahitantsoa-titan-erp-agent-lifecycle \
  --task-branch branch-name \
  --allow scripts/dev/erp-pr-finalize-from-root \
  --allow docs/ai-agents/pr-quality-gates.md
EOF
```

### Worktree PR Finalization

_Merged in F148B, validated in F148C, main-sync bug fixed in F149B._

A dedicated task worktree may finalize its own PR using
`scripts/dev/erp-pr-worktree-finalize`. This avoids the `cannot delete branch used by
worktree` error by running from the task worktree itself.

One task = one dedicated branch = one dedicated worktree. The script enforces this by
refusing to run from the root/main worktree and by checking that the branch is not
checked out in another worktree.

After merge, the script switches to the main repository root (derived from
`git worktree list --porcelain`) to sync `main`, because the task worktree is still
on the feature branch and `git pull --ff-only origin main` would fail there.
This was the main-sync bug fixed in F149B.

Workflow:

1. merging with `gh pr merge --squash --match-head-commit` without `--delete-branch`
2. requiring all CI checks completed with SUCCESS (rejects pending or failed checks)
3. confirming PR state becomes MERGED and main CI is green
4. switching to the main repository root (MAIN_PATH) to sync `main`
5. removing the clean worktree with `git worktree remove`
6. deleting the local branch after the worktree is gone; remote deletion is separate
   and only applies when explicitly authorized
7. pruning stale worktree metadata

Only use this when the worktree is dedicated to the task and the user has explicitly
authorized finalization. Hard stops are enforced for dirty worktrees, unmergeable PRs,
pending/failed CI, non-unique branch checkouts, and missing arguments.

Recovery behavior:

- If the PR is already `MERGED`, the finalizer must not stop just because the merge step
  is no longer needed.
- In that case it must continue with exact-SHA `main` CI verification, task Docker
  cleanup, worktree removal when still present, and branch cleanup.
- If GitHub CLI calls fail transiently because of TLS, GraphQL, or API errors, retry the
  exact `gh` command before declaring a hard stop.

Run from the task worktree (not from root/main). Both `--worktree` and `--branch` default
to the current worktree and branch, so they can be omitted in the standard case:

```sh
scripts/dev/erp-logged-run task-pr-worktree-finalize <<'EOF'
set -euo pipefail

scripts/dev/erp-pr-worktree-finalize PR-NUMBER
EOF
```

When the task worktree path or branch differs from the current context (edge case only),
provide them explicitly:

```sh
scripts/dev/erp-logged-run task-pr-worktree-finalize <<'EOF'
set -euo pipefail

scripts/dev/erp-pr-worktree-finalize PR-NUMBER \
  --worktree /path/to/worktree \
  --branch branch-name
EOF
```

### Finalizer Main-Sync Validation

_Added in F149B._

When reviewing a PR that modifies `erp-pr-worktree-finalize`, verify the main-sync
path is correct:

Static validation:

```sh
scripts/dev/erp-logged-run finalizer-verify-main-sync <<'EOF'
set -euo pipefail

# Verify post-merge cd targets MAIN_PATH, not REPO_ROOT
grep -n 'cd "\$MAIN_PATH"' scripts/dev/erp-pr-worktree-finalize
echo "---"
# Verify merge still uses --match-head-commit
grep -n 'gh pr merge.*--match-head-commit' scripts/dev/erp-pr-worktree-finalize
echo "---"
# Verify no --delete-branch in executable merge command
git show PR_REF:scripts/dev/erp-pr-worktree-finalize | grep -En 'gh pr merge' | grep -- '--delete-branch' || echo "No --delete-branch found (PASS)"
EOF
```

Expected results:
- `cd "$MAIN_PATH"` appears on two lines (post-merge main sync, and after worktree removal)
- `gh pr merge` includes `--match-head-commit` in the executable call (not just help text)
- No `--delete-branch` result from the grep

If any of these fail, the finalizer main-sync behaviour is broken and the PR must
stop until fixed.

### PR Check Finalization Rules

- **Required Checks:** Verification of required PR checks via `gh pr checks <PR> --required` is preferred when configured on the branch protection rules.
- **Rollup Fallback:** If no required checks are reported by the CLI, the finalizer
  requires `CI policy gate` to be `SUCCESS` in statusCheckRollup. The gate itself checks
  that every stack selected by the fail-closed path/risk classifier succeeded.

## Conditional CI policy

The `CI` workflow always runs `Classify changes` and `CI policy gate`.

- Documentation and agent-governance-only changes run neither application stack.
- Backend or frontend application changes run the affected full stack.
- Backend-only or frontend-only CI helpers run their affected stack plus tooling checks.
- Agent orchestration and CI policy helpers run tooling checks without unrelated application stacks.
- Authentication/API trust-boundary changes, shared test infrastructure, and CI workflow changes run both stacks.
- Unknown paths, empty diffs, and invalid Git ranges fail closed by selecting both.
- `CI policy gate` accepts `SKIPPED` only for a stack the classifier explicitly did not
  select.

Until GitHub branch protection requires `CI policy gate`, the protected ERP finalizers
remain the enforcement boundary. Configure that single stable check when repository
rules are enabled; do not require conditionally skipped job names.
- **JSON Processing:** The use of external `jq` is strictly forbidden in project scripts to maintain environment portability. All JSON parsing and filtering must be handled natively using the `gh --json --jq` option built into the GitHub CLI.

## CI Wait Policy

### Pre-merge CI wait

After opening a PR, the agent must wait for all required CI checks to complete with a
`SUCCESS` conclusion before requesting human merge. Backend CI commonly takes several
minutes, so `--interval 30` (30 seconds) is the preferred watch interval — rapid polling
is unnecessary and produces noisy output.

Use:

```sh
scripts/dev/erp-logged-run task-pr-checks <<'EOF'
set -euo pipefail

gh pr checks PR-NUMBER --watch --interval 30
EOF
```

Stop conditions during CI wait:

- a required check fails → stop and report without merging
- CI is cancelled or times out → stop and re-run or escalate
- CI runs but the PR is blocked by merge conflicts → stop and report

### Post-merge main CI wait

After the PR is merged, the agent must verify that the `main` branch CI passes before declaring the task complete.

- **SHA-Bound Validation:** The main CI validation must be bound to the exact current main HEAD SHA. Relying merely on the "latest main CI success" is insufficient and unsafe because it could accept a successful run for a previous commit.
- **Run Identification:** Identify the workflow run triggered for the exact post-merge HEAD SHA using `gh run list --branch main --event push --json databaseId,headSha` and filter by the SHA.

Use:

```sh
scripts/dev/erp-logged-run task-main-ci <<'EOF'
set -euo pipefail

# Compute current main HEAD SHA
current_main_sha="$(git rev-parse HEAD)"

# Find CI run matching the exact SHA
run_id="$(gh run list --branch main --event push --json databaseId,headSha --jq ".[] | select(.headSha == \"$current_main_sha\") | .databaseId" | head -n 1)"

gh run view "$run_id" --json databaseId,headSha,status,conclusion,url
gh run watch "$run_id" --interval 30
EOF
```

If the post-merge verification is resumed after the PR is already merged, reuse this
same exact-SHA main CI flow instead of reopening merge logic.

If `main` CI fails after merge, or the conclusion of the SHA-bound run is not success:

- report the failure immediately with the run URL
- do not start the next task until `main` CI is green for the current HEAD SHA
- escalate to the human for resolution

The pre-merge and post-merge CI check is required for every mutating task that opens a
PR. Review-only and plan-only tasks are exempt.

## Executable Bit Policy

Script files under `scripts/dev/` must have the executable bit set when:

- they are written as `#!/usr/bin/env bash` or other shebang-executed scripts
- they are intended to be run directly by an agent or CI workflow (directly executed repo helpers must have the executable bit set)
- they are referenced as standalone commands in runbook examples

*Invoking Helpers:*
- Helpers called from another script or orchestrator workflow may be invoked explicitly through bash (e.g. `bash scripts/dev/helper-name`) to prevent execution failures due to missing shebang/permissions.
- If a cleanup or finalization permission failure is encountered (e.g. exit code 126), the script must stop safely, log the error, and produce an actionable recovery path (e.g. suggesting the operator run `chmod +x` or invoke via bash).

When a new script is created or an existing script is modified, verify the executable bit:

```sh
test -x scripts/dev/script-name || echo "MISSING EXECUTABLE BIT"
```

If the bit is missing on a committed script, it must be set in a dedicated fix commit:

```sh
chmod +x scripts/dev/script-name
git add scripts/dev/script-name
git commit -m "chore(agent): mark script-name executable"
```

The `chmod` prohibition in the permanent prohibitions does not apply to setting the
executable bit on approved `scripts/dev/` files as part of a tools-governance task.

## Dirty Worktree Policy

A dirty worktree must be handled according to the following rules:

- If the dirty files are within the approved scope and the task prompt explicitly allows
  them, the task may proceed.
- If the dirty files are outside the approved scope, the agent must stop and report.
- If the dirty files include `.env`, `.env.*`, `.pem`, `.key`, or secret-like paths, the
  agent must stop immediately and escalate.
- If the worktree was already dirty before the task started and the dirtiness is not
  covered by the task, the agent must stop and ask whether to proceed.
- A dirty worktree must never be reset, stashed, or cleaned without explicit human
  approval.

The authoritative dirty-worktree stop condition must be stated in every task prompt.

## Resume After Connection Cut

Use a restart block that re-verifies the exact branch and status before any new action:

```sh
scripts/dev/erp-logged-run task-resume <<'EOF'
set -euo pipefail

pwd
git branch --show-current
git status --short
git log --oneline --decorate -8
git diff --name-only origin/main...HEAD
EOF
```

If the task is backend and F138B/F138C is merged, re-run:

```sh
scripts/dev/erp-logged-run task-resume-backend <<'EOF'
set -euo pipefail

scripts/dev/erp-worktree-preflight backend
scripts/dev/erp-backend-compose-ci config --quiet
EOF
```

If the task is frontend and F138B/F138C is merged, re-run:

```sh
scripts/dev/erp-logged-run task-resume-frontend <<'EOF'
set -euo pipefail

scripts/dev/erp-worktree-preflight frontend
EOF
```

## Post-Merge Cleanup Commands

After merge is confirmed and the exact-SHA `main` CI is green, the protected PR
finalizer automatically cleans the clean task worktree and local branch. A dirty,
ambiguous, or orphaned worktree stops the finalizer for human inspection. Remote branch
deletion remains separate and explicit.

```sh
scripts/dev/erp-logged-run task-post-merge <<'EOF'
set -euo pipefail

git fetch origin
git checkout --detach origin/main
git branch --show-current || true
git rev-parse --short HEAD
git status --short
EOF
```

### Branch and Worktree Cleanup

_Container cleanup rules added in F149A; branch/worktree cleanup rules refined in F149A._

After a PR is merged, the task branch, worktree, and any agent CI Docker resources
should be cleaned up to prevent accumulation.

The root finalizer performs local cleanup automatically after the merge and green
exact-SHA `main` CI. Never use `gh pr merge --delete-branch`, which is unsafe when a
worktree is checked out on the branch. For an already merged branch or an authorized
recovery, use the dedicated wrapper:

```sh
scripts/dev/erp-logged-run task-branch-cleanup <<'EOF'
set -euo pipefail

bash scripts/dev/erp-worktree-clean-after-merge --apply branch-name
EOF
```

Worktree cleanup using the dedicated wrapper. The wrapper refuses to run on dirty
worktrees, secret-like paths, or the main worktree. It removes the worktree first and
then deletes only the local branch; use remote branch deletion separately when it is
explicitly authorized:

```sh
scripts/dev/erp-logged-run task-worktree-cleanup <<'EOF'
set -euo pipefail

bash scripts/dev/erp-worktree-clean-after-merge --apply branch-name
EOF
```

Alternatively, finalize the PR from the task worktree itself using
`erp-pr-worktree-finalize`, which handles merge, branch deletion, worktree
removal, and main CI verification in one step:

```sh
scripts/dev/erp-logged-run task-pr-finalize <<'EOF'
set -euo pipefail

scripts/dev/erp-pr-worktree-finalize PR-NUMBER
EOF
```

﻿### Docker Container Cleanup After Backend Sessions

After a backend validation session ends, stale agent CI containers may remain.
The wrapper now uses `docker compose down --remove-orphans` as the **primary**
cleanup mechanism, which is project-scoped and never touches unrelated containers.
Manual label-based cleanup is used only as a fallback for leftovers.

Clean them with the dry-run-safe wrapper:

```sh
scripts/dev/erp-logged-run docker-cleanup-after-backend <<'EOF'
set -euo pipefail

bash scripts/dev/erp-docker-agent-cleanup --apply
EOF
```

**New behavior:**
- `docker compose down --remove-orphans` is the primary cleanup method.
- `--dangerous-allow-volume-removal` adds `-v` to the compose down command.
- `docker ps` and `docker system df` are logged before and after cleanup
  (suppress with `--no-logs` for scripted/automated cleanup).
- `erp-pr-worktree-finalize` and `erp-worktree-clean-after-merge` now
  **automatically** call `erp-docker-agent-cleanup --apply --no-logs`
  before removing the worktree, preventing residual containers after merge.

**Cleanup rules to prevent accumulation:**
1. After every backend session, run `erp-docker-agent-cleanup --apply` to stop
   and remove containers and networks.
2. Prefer `docker compose run --rm` for one-shot validation containers so they
   self-remove on exit.
3. Preserve volumes by default (no `--dangerous-allow-volume-removal`) so test
   data is reused and postgres/redis do not need to rebuild from scratch.
4. Run full cleanup with `--dangerous-allow-volume-removal` only when explicitly
   authorized, and only when a complete fresh state is required.
5. Remove merged branches using `git branch -d` and `git push origin --delete`,
   never `gh pr merge --delete-branch` (unsafe with active worktrees).
6. Remove stale worktrees using `erp-worktree-clean-after-merge` or
   `erp-pr-worktree-finalize`, never `rm -rf`.
7. Never manually delete `.git/worktrees/` metadata — use `git worktree prune`
   or the dedicated wrappers.

## PR Script Validation Patterns

When reviewing a PR that creates or modifies a script under `scripts/dev/`, validators
often need to run the script to check its `--help` output or grep for sensitive patterns.
Two common mistakes have been documented during F148C review.

### Materialise Before Executing

Problem: `git show <pr>:scripts/dev/script | bash -s -- --help` breaks scripts that
use `BASH_SOURCE[0]` to compute `SCRIPT_DIR` or `REPO_ROOT`, because stdin piping loses
the script path context. The script either fails or produces wrong paths.

Safe approach — materialise to a temp file, then execute:

```sh
scripts/dev/erp-logged-run pr-script-inspect <<'EOF'
set -euo pipefail

tmp=$(mktemp /tmp/pr-script.XXXXXX)
git show PR_REF:scripts/dev/script-name > "$tmp"
chmod +x "$tmp"
"$tmp" --help
rm -f "$tmp"
EOF
```

Replace `PR_REF` with the PR's commit or `origin/branch-name` and
`scripts/dev/script-name` with the target path.

### Safe Grep for `--delete-branch`

Problem: A broad `grep --delete-branch` on the script file produces false positives
when the string appears in `--help` usage text or comments that say "without
`--delete-branch`".

Safe approach — grep only executable `gh pr merge` invocations that actually pass the
flag, excluding help text and comments:

```sh
scripts/dev/erp-logged-run pr-script-grep <<'EOF'
set -euo pipefail

git show PR_REF:scripts/dev/script-name | grep -En 'gh pr merge' | grep -- '--delete-branch'
EOF
```

An empty result confirms the flag does not appear in any `gh pr merge` invocation.
If the result is non-empty, inspect each hit to verify it is not inside a `cat <<'USAGE'`
heredoc or a comment.

## Forbidden Commands

Never use:

- `git reset --hard`
- `git checkout -- path`
- `git clean -fd`
- `docker compose --env-file .env ...`
- `source .env`
- `cat .env`
- `cp .env ...`
- ad hoc secret exports copied from private files
- unlogged important commands outside `scripts/dev/erp-logged-run`
- automatic merge commands unless explicitly authorized by a human task

## Application Cartography Update Rule (F176A)

After any PR that changes product behavior, API, navigation, or business workflow,
the responsible agent must either:

- update the application cartography (`docs/architecture/application-map/`), or
- explicitly state in the final report why no cartography update is required.

Before starting a new implementation task, the orchestrator must confirm that
agents have consulted the current application cartography:

- `docs/architecture/application-map/README.md`
- `docs/architecture/application-map/APPLICATION_FUNCTION_CATALOG.md`
- `docs/architecture/application-map/BACKEND_MAP.md`
- `docs/architecture/application-map/FRONTEND_MAP.md`
- `docs/architecture/application-map/API_AND_DATA_FLOW_MAP.md`
- `docs/architecture/application-map/NAVIGATION_TREE_TARGET.md`
- `docs/architecture/application-map/AGENT_USAGE_GUIDE.md`

## Secret And Scope Reminder

- Never read, source, print, inspect, create, copy, or modify `.env`.
- Use only the approved worktree for the active task.
- Keep backend, frontend, and agent-docs or agent-tools worktrees separated.
- After merge of F138B/F138C, `scripts/dev/erp-backend-compose-ci`,
  `scripts/dev/erp-agent-scope-guard`, and `scripts/dev/erp-worktree-preflight` become
  standard required wrappers where applicable.
- After merge of F149A, `scripts/dev/erp-docker-agent-cleanup` becomes the standard
  wrapper for cleaning up agent CI Docker resources. Use it instead of raw
  `docker compose down` or `docker stop` to avoid accidentally affecting n8n or
  non-ERP resources.

## Qualified remote execution pilot

The [ChatGPT remote development pilot](chatgpt-remote-pilot.md) defines the sole bounded exception to local worktree and pre-publication command requirements for the explicitly qualified remote profile. Until human acceptance, the existing execution rules remain in force. Mandatory review, exact-SHA CI, business/security gates and human merge control are unchanged.
