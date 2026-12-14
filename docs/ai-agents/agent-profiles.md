# Agent Profiles

## Purpose

This document defines the approved multi-agent compatibility layer for this repository.

The orchestrator must assign one explicit profile before assigning a task. Agents must not
infer their own execution profile from vague tool availability or UI context.

Use this document with:

- [Agent prompt procedure](prompt-contracts/agent-prompt-procedure.md)
- [Agent command runbook](agent-command-runbook.md)
- [Orchestrator delegation protocol](orchestrator-delegation-protocol.md)
- [Worktree registry](worktree-registry.md)
- [Parallel agent policy](parallel-agent-policy.md)

## Global Rules

- Live baseline wins over stale static docs.
- Agents must not infer current repository state from static docs alone.
- The orchestrator must assign a profile before assigning a task.
- Task-start baseline is part of the task itself.
- No separate human pre-baseline command should be required before every prompt.
- One agent profile operates in one approved worktree scope at a time.
- `.env`, secrets, `/tmp` script workflows, and unauthorized `chmod` remain forbidden
  across all profiles.
- Review-only or plan-only profiles are not mutation-capable until explicit promotion plus
  acceptance-test evidence are recorded.

## Required Live Baseline

Every active profile that is allowed to execute commands must begin with a relevant subset
of:

- `git fetch origin --prune`
- `git log --oneline --decorate -8`
- `git status --short`
- `gh pr list`
- `bash scripts/dev/erp-orchestrator-state-check`
- `bash scripts/dev/erp-task-queue-validate`
- `bash scripts/dev/erp-worktree-list-validated`

Executable agents should normally satisfy this requirement by running:

- `bash scripts/dev/erp-agent-task-start`

inside `scripts/dev/erp-logged-run` as their first command.

Plan-only agents must propose the same baseline to the human supervisor and wait.

If static docs disagree with the live baseline:

- the live baseline wins
- the mismatch must be reported
- the task must not continue on stale assumptions

## Profile Matrix

### `codex-native-wsl-mutating`

- Approved environment:
  - native Ubuntu/WSL bash session
- Allowed autonomy levels:
  - Level 1 through Level 4, only as explicitly authorized by the task
- Allowed command mode:
  - native WSL/bash only
  - `scripts/dev/erp-logged-run ... <<'EOF'`
- Allowed worktree behavior:
  - may inspect and mutate the single authorized worktree
  - may not mutate sibling worktrees
- Allowed mutation scope:
  - task-approved docs, tools, backend, or frontend scope only
- Forbidden actions:
  - `wsl`, `wsl.exe`, `wsl -d`, PowerShell, `cmd.exe`, Windows paths, improvised bridges
  - `.env` or secret handling
  - scope drift outside the task
- Required live baseline behavior:
  - run the integrated task-start baseline as the first command before trusting state
- Required deliverable format:
  - chat report and/or approved repo docs
- Merge/push policy:
  - only when explicitly authorized by the task
  - PR finalization is root-main only via `scripts/dev/erp-pr-finalize-from-root` or an
    equivalent logged command from `/home/raillersing/projects/hahitantsoa-titan-erp`

### `antigravity-review-docs`

- Approved environment:
  - Antigravity review or docs session under human supervision
- Allowed autonomy levels:
  - Level 0 or Level 1 by default
  - docs-only mutation only if the task explicitly promotes it
- Allowed command mode:
  - plan-only by default
  - if promoted, use only approved repo command patterns
- Allowed worktree behavior:
  - inspect only by default
  - may mutate docs-only scope when explicitly promoted
- Allowed mutation scope:
  - `docs/ai-agents/**`, docs audits, approved governance docs only
- Forbidden actions:
  - no `/tmp` scripts
  - no `chmod`
  - no backend mutation
  - no frontend mutation
  - no tool-script mutation unless explicitly reassigned
- Required live baseline behavior:
  - propose the integrated task-start baseline to the human supervisor before review or docs edits
- Required deliverable format:
  - review findings or docs/governance report in chat and/or repo docs
- Merge/push policy:
  - no merge
  - push only if explicitly authorized in a docs-governance task

### `antigravity-plan-only`

- Approved environment:
  - Antigravity plan/review session
- Allowed autonomy levels:
  - Level 0 only
- Allowed command mode:
  - plan-only
  - no terminal commands or shell execution of any kind
- Allowed worktree behavior:
  - inspect via file-reading tools only
- Allowed mutation scope:
  - none (read-only)
- Forbidden actions:
  - any direct terminal command execution (e.g. `git`, `gh`, `ls`, or shell execution)
  - `/tmp` scripts, `chmod`, backend/frontend mutation
- Required live baseline behavior:
  - propose the integrated task-start baseline inside standard heredoc wrapper for human/Codex execution
- Required deliverable format:
  - review findings or plan proposals in chat only
- Merge/push policy:
  - no push
  - no merge

### `antigravity-logged-readonly-review`

- Approved environment:
  - Antigravity review session under human supervision
- Allowed autonomy levels:
  - Level 1 only for non-mutating checks
- Allowed command mode:
  - wrapped readonly commands only
  - all shell execution MUST be wrapped inside `scripts/dev/erp-logged-run`
- Allowed worktree behavior:
  - inspect/read-only
- Allowed mutation scope:
  - none
- Forbidden actions:
  - direct git/gh/shell execution without `erp-logged-run` wrapper
  - any backend or frontend file mutation, `chmod`, or `/tmp` scripts
- Required live baseline behavior:
  - run the integrated task-start baseline through `erp-logged-run` as the first step
- Required deliverable format:
  - review report including protocol audit details
- Merge/push policy:
  - no push
  - no merge

### `antigravity-docs-only-mutation-pilot`

- Approved environment:
  - Antigravity docs-only mutation session under human supervision
- Allowed autonomy levels:
  - Level 1 only for authorized documents mutation
- Allowed command mode:
  - plan-only or wrapped readonly commands (for baseline checking)
  - no command-based edits allowed; mutations must be done strictly via file-editing tools
- Allowed worktree behavior:
  - requires isolated worktree usage (docs/review scope worktree only)
- Allowed mutation scope:
  - `docs/ai-agents/**` and `docs/audits/**` only when explicitly scoped
- Forbidden actions:
  - any backend mutation (`backend/**`), frontend mutation (`frontend/**`), Github workflows (`.github/**`), Docker/compose setup (`compose*`, `Docker*`), `.env` or secrets
  - direct git/gh/shell commands, `/tmp` scripts, and `chmod`
- Required live baseline behavior:
  - run or propose the integrated task-start baseline before applying mutations
- Required deliverable format:
  - updated document files in the authorized worktree and/or chat report
- Merge/push policy:
  - no commit, no push, no merge
  - requires human or Codex validation before any PR is created or integrated
  - may not finalize PRs under the docs-only mutation pilot

### `antigravity-root-finalization-pilot`

- Approved environment:
  - native WSL/Linux context only
- Allowed autonomy levels:
  - Level 1 only for authorized PR finalization sequence execution
- Allowed command mode:
  - `scripts/dev/erp-logged-run` only
- Allowed worktree behavior:
  - root main worktree only
- Allowed mutation scope:
  - PR squash merge, main branch sync, branch/worktree deletion only
- Forbidden actions:
  - backend mutation (`backend/**`), frontend mutation (`frontend/**`), and all file edits
  - any Windows-to-WSL bridge wrapper (such as `wsl`, `wsl.exe`, `wsl --exec`, `wsl -e`, or PowerShell pipes)
  - background task execution (must run synchronously and return the complete real erp-logged-run log in the chat/output)
- Required live baseline behavior:
  - verify root main worktree path and main branch before merging
- Required deliverable format:
  - finalization summary with the real erp-logged-run final state log
- Merge/push policy:
  - PR squash merge and branch deletion only

### `antigravity-windows-wsl-adapter-full-cycle-pilot`

- Approved environment:
  - Windows-hosted with an approved, audited adapter wrapper only
- Allowed autonomy levels:
  - Level 1 only for full-cycle pilot tasks (commit, push, PR, merge)
- Allowed command mode:
  - approved adapter wrapper command mode only (relaying to `scripts/dev/erp-logged-run` inside WSL)
- Allowed worktree behavior:
  - operates on WSL worktrees via the adapter wrapper
- Allowed mutation scope:
  - allowed feature worktree files and root-finalizer operations only
- Forbidden actions:
  - direct unwrapped Windows host execution, raw `wsl`/`wsl.exe`/`bash -c` commands on the host outside the approved adapter
  - background finalization (execution must run synchronously and return the complete real terminal log)
  - backend/frontend mutation outside approved task scopes, `.env` or secrets
- Required live baseline behavior:
  - run the integrated task-start baseline via the adapter and bind main CI validation strictly to the current main HEAD SHA
- Required deliverable format:
  - full-cycle execution report containing the final logged stdout/stderr
- Merge/push policy:
  - squash merge only via the adapter wrapper (no `--delete-branch`)

### `opencode-web-wsl-review`

- Approved environment:
  - OpenCode Web where the execution backend terminal is already inside WSL
- Allowed autonomy levels:
  - Level 0 or Level 1 by default
  - higher levels only if explicitly promoted and proven stable
- Allowed command mode:
  - native WSL/bash only
  - no Windows-to-WSL bridge commands
- Allowed worktree behavior:
  - inspect by default
  - mutate only the authorized scope if explicitly promoted
- Allowed mutation scope:
  - default review-only
  - promoted scope must still be task-bounded
- Forbidden actions:
  - `wsl -d`, `wsl.exe`, PowerShell relays, host-shell bridges
  - unauthorized backend/frontend mutation
- Required live baseline behavior:
  - run the integrated task-start baseline first when execution is allowed
- Required deliverable format:
  - review output first; if promoted, repo-doc or bounded task report
- Merge/push policy:
  - no merge
  - push only if explicitly authorized
  - review agents must not finalize PRs

### `opencode-desktop-windows-plan-only`

- Approved environment:
  - OpenCode Desktop on Windows
- Allowed autonomy levels:
  - Level 0 only unless a future stable WSL backend mode is explicitly approved
- Allowed command mode:
  - plan-only
- Allowed worktree behavior:
  - no direct worktree mutation
- Allowed mutation scope:
  - none
- Forbidden actions:
  - autonomous mutation
  - PowerShell-to-WSL improvisation
  - backend or frontend validation execution
- Required live baseline behavior:
  - may only propose the integrated task-start baseline for a human or approved executing agent
- Required deliverable format:
  - plan, review, or escalation notes in chat
- Merge/push policy:
  - no push
  - no merge

### `windows-hosted-agent-plan-only`

- Approved environment:
  - Windows desktop app
  - PowerShell-hosted agent
  - unknown host shell
- Allowed autonomy levels:
  - Level 0 only by default
- Allowed command mode:
  - plan-only unless a bridge adapter is explicitly approved
- Allowed worktree behavior:
  - no direct worktree mutation
- Allowed mutation scope:
  - none
- Forbidden actions:
  - improvised PowerShell-to-WSL bridges
  - host Python backend validation
  - pretending bridge mode is native WSL mode
- Required live baseline behavior:
  - propose the integrated task-start baseline in standard heredoc format for human execution
- Required deliverable format:
  - plan, review notes, or command proposal
- Merge/push policy:
  - no push
  - no merge

### `human-supervisor`

- Approved environment:
  - human-controlled terminal, browser, and GitHub session
- Allowed autonomy levels:
  - not applicable; human final authority
- Allowed command mode:
  - may run approved repo commands or approve agents to do so
- Allowed worktree behavior:
  - may coordinate across worktrees
  - should still respect explicit scope separation where possible
- Allowed mutation scope:
  - any approved scope under human responsibility
- Forbidden actions:
  - none at policy level, but humans should still avoid bypassing secret and scope rules
- Required live baseline behavior:
  - must confirm merge, CI, and current branch state before override decisions
- Required deliverable format:
  - approval, escalation, merge decision, or operator note
- Merge/push policy:
  - human-controlled

### `future-crewai-orchestrator-framework`

- Approved environment:
  - future orchestrator framework only after explicit repository adoption
- Allowed autonomy levels:
  - none at present
- Allowed command mode:
  - not active
- Allowed worktree behavior:
  - none at present
- Allowed mutation scope:
  - none at present
- Forbidden actions:
  - acting as an active coding agent before explicit approval
- Required live baseline behavior:
  - if adopted later, it must honor the same live-baseline and scope rules
- Required deliverable format:
  - orchestration design or future integration proposal only
- Merge/push policy:
  - no push
  - no merge

## Assignment Rule

Every delegated task must name:

- one agent profile
- one authorized worktree
- one allowed mutation scope
- one command mode

If any of these are missing, the task assignment is incomplete.

## Validation

Run:

```sh
bash scripts/dev/erp-agent-profile-validate
```

This validates the required profiles and contract fields without inspecting secrets.

### `gemini-native-wsl-titansign-mutating`

- Approved environment:
  - native Ubuntu/WSL bash session only (no Windows-to-WSL bridges)
- Allowed autonomy levels:
  - `QUALIFICATION_ONLY`: temporary human-authorized Level 1/2 strictly limited to an isolated `TEST ONLY` branch/worktree to produce operational acceptance proofs; no merge, no deployment, no edits to existing delivery branches
  - `ACTIVE`: Level 1 through global Level 3 within the owner-authorized TitanSign ONE GO scope without intermediate micro-lot approvals; stops on scope conflict, missing authorization, irreversible risk, business/legal/licensing decision, or real capability limit
- Allowed command mode:
  - native WSL/bash only
  - 100% wrapped in `scripts/dev/erp-logged-run <task-name> <<'EOF'`
- Allowed worktree behavior:
  - dedicated TitanSign worktrees only, strictly one worktree per scope (`titansign-backend`, `titansign-frontend`, `titansign-packages`, `titansign-docs`)
  - never mutate `main`, Codex/ERP-SYNC worktrees, or sibling worktrees; preserve unpushed third-party work
- Allowed mutation scope:
  - strictly enforced by per-worktree TitanSign allowlist in `scripts/dev/erp-agent-scope-guard` before every commit and push:
    - `titansign-backend`: `backend/apps/signatures/**`, `tests/backend/test_titansign_*.py`
    - `titansign-frontend`: `frontend/src/features/signatures/**`, `frontend/e2e/titansign-*.spec.ts`
    - `titansign-packages`: `packages/titansign_bridge/**`, `packages/titansign_partner_sdk/**`, `tests/partners/**`
    - `titansign-docs`: `docs/audits/titansign/**`, `docs/runbooks/titansign-*.md`
  - experimental biometrics (`TS-026/027`) and SaaS modules (`TS-028/030/031`) remain disabled on Ergon
- Forbidden actions:
  - any ERP-SYNC path (`#983`/`#993`, including `backend/apps/documents/operational_revision.py` and other `backend/apps/{billing,common,documents,hahitantsoa,inventory,logistics,payments,reservations}/**` files)
  - self-modifying `AGENTS.md`, `docs/ai-agents/**`, `.github/workflows/**`, or `scripts/dev/**` to expand permissions
  - `.env`, secrets, real client or biometric data, live SMTP/KMS/provider calls, Windows/WSL bridge wrappers (`wsl`, `wsl.exe`, PowerShell pipes), `/tmp` script workflows, unauthorized `chmod`, force push, third-party branch deletion, automatic or agent merge, and production migrations or deployment
- Required live baseline behavior:
  - run `bash scripts/dev/erp-agent-task-start` inside `scripts/dev/erp-logged-run` before any mutation; verify `#975` reservations, worktrees, migrations, and patch preimages; live baseline wins over stale static docs
- Required deliverable format:
  - checkpoint report in French with base/head SHA, branch/worktree/PR, modified files, exact commands and exit codes, real pass/fail/skip counts (never summing overlapping suites), exact-SHA CI links, explicit status (`NON COMMENCÉ` / `CANDIDAT` / `INTÉGRÉ` / `TESTÉ RÉELLEMENT` / `QUALIFIÉ` / `BLOQUÉ`), and blockers for independent ChatGPT counter-review
- Merge/push policy:
  - commit, push to dedicated TitanSign branches, and open/update PRs when authorized; no automatic merge and no agent merge authority; human remains final merge authority after independent review and green exact-SHA CI
- Activation lifecycle:
  - `PROPOSED -> GOVERNANCE_INTEGRATED -> QUALIFICATION_ONLY -> QUALIFICATION_ACCEPTED -> ACTIVE`
  - syntactic validation (`bash scripts/dev/erp-agent-profile-validate`) is necessary but NOT operational acceptance evidence; `ACTIVE` requires accepted operational proofs under [cross-agent-acceptance-tests.md](cross-agent-acceptance-tests.md) and explicit owner activation

### `gemini-native-wsl-erp-integration`

- Approved environment:
  - native Ubuntu/WSL bash session only (no Windows-to-WSL bridges)
- Allowed autonomy levels:
  - `ACTIVE`: Level 1 through global Level 3 within the owner-authorized ERP Ergon ONE GO integration scope (`#975` `#7703253056`) without intermediate micro-lot approvals; stops on missing human merge/irreversible authorization, business/legal/licensing decision, or real capability limit
- Allowed command mode:
  - native WSL/bash only
  - 100% wrapped in `scripts/dev/erp-logged-run <task-name> <<'EOF'`
- Allowed worktree behavior:
  - isolated ERP integration worktree and dedicated Gemini delivery branch (plus dedicated TitanSign worktrees when needed)
  - preserve existing PR sources (`#999`–`#1005`) and never overwrite unpushed third-party work or delete sibling worktrees without verification
- Allowed mutation scope:
  - strictly enforced by the bounded `erp-integration` allowlist in `scripts/dev/erp-agent-scope-guard` before every commit and push (never an unrestricted wildcard):
    - `backend/apps/**`, `backend/config/**`, `tests/**`
    - `frontend/src/**`, `frontend/e2e/**`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/playwright.config.ts`, `frontend/vite.config.ts`, `frontend/tsconfig*.json`
    - `packages/**`
    - `pyproject.toml`, `requirements*.txt`
    - `.github/workflows/ci.yml` (owner-authorized CI-critical exception for ERP/TitanSign CI integration only; subject to unchanged `erp-ci-change-policy` and `erp-ci-policy-gate`; all other `.github/**` paths forbidden)
    - `docs/audits/**`, `docs/runbooks/**`, `docs/deployment/**`, `docs/architecture/application-map/**`
    - `compose.yaml`, `compose.prod.yaml`, `compose.ergon.yaml`, `Dockerfile*`, `deploy/**` (`compose.agent-ci.yaml` explicitly forbidden)
  - `TITANSIGN_ENABLED=False` by default in delivery config; physical Wacom, live external providers, experimental biometrics (`TS-026/027`), and SaaS (`TS-028/030/031`) remain OFF
- Forbidden actions:
  - self-modifying `AGENTS.md`, `docs/ai-agents/**`, `scripts/dev/**` (including `erp-agent-scope-guard`, `erp-agent-profile-validate`, and `erp-ci-change-policy`), `compose.agent-ci.yaml`, `.github/workflows/*` other than `ci.yml`, `.github/copilot-instructions.md`, `docs/decisions/**`, `docs/business-rules/**`, `CLAUDE.md`, or `.agents/skills/**`
  - `frontend/dist/**`, `.env*` and secret-looking files (case-insensitive), real client or biometric data, live SMTP/KMS/provider calls, Windows/WSL bridge wrappers (`wsl`, `wsl.exe`, PowerShell pipes), `/tmp` script workflows, unauthorized `chmod`, force push, third-party branch deletion, fake independent approvals, automatic or agent merge, and production migrations or deployment
- Required live baseline behavior:
  - run `bash scripts/dev/erp-agent-task-start` inside `scripts/dev/erp-logged-run` before mutations; verify live GitHub SHAs, `#975`, worktrees, and migrations; live baseline wins over stale static docs
- Required deliverable format:
  - consolidated report in French with exact SHAs, 7-PR consolidation matrix, PostgreSQL/Chromium/backend/frontend proofs, exact-SHA CI links, honest G0–G7 gate status, ErgonServer readiness dossier, and remaining human decisions
- Merge/push policy:
  - commit, push to dedicated Gemini integration/delivery branches, and open/update PRs when authorized; no automatic merge and no agent merge authority; human remains final merge authority after independent review and green exact-SHA CI
- Activation lifecycle:
  - differential qualification from already-`ACTIVE` `gemini-native-wsl-titansign-mutating`: `PROPOSED -> GOVERNANCE_INTEGRATED -> ACTIVE` after owner integration of the governance patches, green `erp-agent-profile-validate` + `test-erp-titansign-scope-guard` (covering `erp-integration` positive/negative cases), and explicit owner activation (`#975` `#7703253056`)
