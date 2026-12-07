# GitHub remote development pilot — ChatGPT

Status: proposed by the project owner on 2026-12-07; effective only after human-approved integration of this governance PR and documented profile qualification. No retroactive approval of unvalidated changes.

## Purpose
Allow bounded remote implementation without requiring the owner's WSL terminal for every edit. Local Codex remains a supported execution and independent review environment. This pilot changes the execution location, not the product requirements, security boundaries, or release gates.

## Scope and baseline
Assign `chatgpt-github-remote-pilot` explicitly, with a task ID, exact main/base and head SHA, one dedicated branch, allowed paths, forbidden paths, owner, risk level, test plan and publication authorization. Query live PRs, commit metadata and relevant source files. Check active scopes for overlap. Local worktree status is UNKNOWN unless independently provided; never assume clean or take over an active local branch. Use a new bounded branch for the pilot; for an existing branch require explicit handoff and exact-head agreement from its owner. Stop on ambiguity. Do not touch the local worktree or claim that local wrappers ran. Record relevant cartography and code inspection; report unavailable or stale Graphify, and defer structural changes that require its regeneration.

## Publication and evidence
- Before publishing, run available focused tests, lint/diff checks and scope checks on exact source snapshots; record commands, exit codes and SHA or blob identities. Never claim unavailable checks passed.
- Candidate commits only; no direct main writes, force pushes, branch deletion, production changes, secrets, or customer data. Use a non-forced ref update with expected head where supported; inspect exact resulting diff and head.
- A draft PR may precede local validation only in this qualified profile, with every missing local gate explicitly marked NOT_RUN. This is not merge readiness or an exception to mandatory tests.
- Use the unmodified canonical CI and applicable approved isolated jobs on the exact candidate SHA. If dispatch is unavailable, record it and obtain execution via an authorized environment. Stacked PRs are not automatically CI-qualified. No weakening, bypass, or treating skipped jobs as passed.
- For a mandatory local gate, an equivalent remote execution must prove the same assertions, runtime/dependency versions, isolation, scope and evidence. Record equivalence and independent reviewer acceptance. Otherwise the gate remains pending; PostgreSQL/security/financial/migration/browser/hardware/restore tests may not be replaced with synthetic tests.
- Independent reviewer must not be the same implementing agent's self-check. No auto-approval or automatic merge. Human final merge authority, exact-SHA post-merge main CI and protected local cleanup remain unchanged.
- Do not combine governance, CI tooling, backend and frontend edits in one task. Continue sequentially with independent non-overlapping tasks while a candidate awaits review, but do not start dependent integration before its gates are satisfied.

## Qualification and stop conditions
A governance-only candidate is the first qualification exercise. Required evidence: exact base and head, allowed-path diff, document/link checks, canonical CI, independent review, human acceptance and exact main CI after merge. Record capability limits and negative cases in cross-agent-acceptance-tests.md. Until qualified, product changes remain local preparations or review findings, not remote mutations. For any local-only, hardware, legal, real-data, secret or protected operation, hand off only the relevant task to an authorized operator. All existing business and security hard stops apply. Do not treat the owner's permission to develop as permission to approve one's own code.

## Report
Task, branch, base/head SHA, touched paths, actual tests and run URLs, NOT_RUN items, ownership handoff, independent review, residual risk, and next non-overlapping task. No percentage of completion inferred from draft commits. 
