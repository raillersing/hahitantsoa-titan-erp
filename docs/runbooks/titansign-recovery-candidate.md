# TitanSign recovery candidate — TS-029

Status: offline development only. No production restore or change authorized by this file.

## Preparation

- Recovery owner and independent reviewer approve an isolated target, backup scope,
  recovery point objective (RPO), recovery time objective (RTO), and explicit stop criteria.
  Values are not yet agreed. Record snapshot boundary, creation time, DB backup method,
  object-store versions, key inventory versions, retention and recovery-key access.
- Capture a consistent DB/object inventory using an approved snapshot or quiescence
  procedure. Separate key-reference inventory from secret key material. Escrow/access
  to encrypted backups and required historical key versions must be independently tested.
- Keep signing public key, expected manifest digest, tenant and snapshot identifiers
  in a trusted independent recovery catalog. The manifest is not its own trust anchor.
- `operations.recovery_manifest.verify_backup` checks the signed inventory and exact
  file bytes, not database consistency, PDF signature validity, or decryptability.
  Use a bounded, authorized snapshot-only reader with no mutable file aliases.
  The current format describes one tenant-scoped database export, one key-reference
  inventory and zero or more objects. Full multi-tenant snapshots require a separate
  catalog/format; do not mislabel a shared DB dump as a tenant-only backup.

## Isolated drill

1. Disable external notifications, callbacks, scheduled jobs and projections in the
   recovery environment. Do not point the clone at live storage, KMS or credentials.
2. Verify the trusted manifest, exact inventory and hashes before any restore.
3. Restore into a fresh isolated database and object namespace using authorized
   tooling. Record actual snapshot time, restore start/end, versions and migration level.
4. Verify tenant isolation, counts and request/revision/evidence/outbox relationships.
   Independently verify original/final PDFs, evidence manifests and cryptographic
   signatures. Confirm historical keys can decrypt only the corresponding objects.
5. Replay pending work in the clone under explicit authorization; verify idempotency,
   revocation and absence of duplicate financial/operational effects. Never replay
   production side effects from the recovery clone.
6. Compare achieved recovery point/time with approved RPO/RTO. A passing manifest
   check is not a passing recovery drill. Obtain independent sign-off before G5/G7.

## Incident response and observability

Record aggregate counts, durations and stable error codes. No raw signatures, tokens,
customer identifiers, document bytes, secret references or key material in metrics.
On missing/corrupt artifacts, key failures, unexpected cross-tenant linkage or failed
proof verification: stop activation, preserve evidence, isolate the target and escalate.
Do not repair historical proofs by regenerating documents or deleting ledger rows.
Rotation must preserve authorized verification/decryption of historical artifacts.
No automatic production cutover, purge, or destruction is provided here.

## Isolated qualification drill evidence (LOT H — 2026-12-14)

Executed on an isolated PostgreSQL 17.10 container (`postgres:17.10-bookworm`) plus
an isolated private `DJANGO_MEDIA_ROOT` directory (zero production data):

- **Pre-`0005` backup (`pg_dump -Fc`, ERP `public` + `titansign` `0001..0004`)**:
  - Measured duration: `1.510 s` (`609,976` bytes)
  - Dump SHA-256: `36912bc23808625413a1aa8a0a7b4e2298c1970f34ee580f9dd9c4717c568653`
  - Isolated restore into fresh DB (`restore_pre0005`): **`7.723 s`**; verified `titansign_operational_revision` present and `titansign_operational_projection_receipt` absent.
- **Post-`0006` backup (`pg_dump -Fc` + `media.tar.gz`, after irreversible `0005` and `0006`)**:
  - Measured duration: `1.885 s` (`631,789` bytes DB dump)
  - Dump SHA-256: `073ffad893edf77df49cae8806c6a31ce388f6b64ce2cc390d5b73fc93f2f81d`
  - Private `MEDIA_ROOT` tar SHA-256: `255f35a1550ee2654fa8e9fee88d4465bea9c7def68a9209c7a805dc5536ff44`
  - Isolated restore into fresh DB (`restore_post0006`) + fresh `MEDIA_ROOT`: **`6.455 s`**; verified **`15`** append-only/guard triggers restored in `titansign`, ERP `DocumentInstance` row preserved, and restored PDF SHA-256 matched `b3ff7c9880d4e5a6a1a56aa9d78d5b97ea65847d8ee6c12647d5709f0a5f38fa`.
- **Important distinction**: these timings are measured on a synthetic isolated drill dataset, **not** production RPO/RTO SLAs. Production RPO/RTO targets and off-site escrow remain subject to owner approval before G5/G7 sign-off.

## Isolated 3-state in-flight recovery & outbox replay drill (LOT K — 2026-12-15)

Executed on an isolated PostgreSQL 17.10 container (`postgres:17.10-bookworm`) + isolated private `MEDIA_ROOT` with `synchronous_commit = on`:

- **Backup**:
  - `pg_dump -Fc` (`public` + `titansign` `0001..0006`): **`1.758 s`**, SHA-256 `f2daf2a28ff6e5433a7acb0a47336538142f2ffb2c9e7f1276824b67817f21c2`.
  - Private `MEDIA_ROOT` tarball: SHA-256 `6ce920081614f2ef2dd2de0ee1e335cb18621ff8f0fd1c3a72d82c0b158b5c7b`.
- **Isolated restore into fresh DB + fresh `MEDIA_ROOT`**: **`11.364 s`**.
- **3 in-flight states verified end-to-end after restore (`LOTK_RESTORE_ALL_3_STATES_OK`)**:
  1. **State A (operator captured only, `PARTIALLY_SIGNED`)**: resumed after restore by client counter signing → autonomous visual PDF finalization + real ERP-SYNC projection (`contract_signed_at` set).
  2. **State B (finalized `UNPROJECTED` before crash/snapshot)**: replayed cleanly via `python backend/manage.py process_titansign_outbox` (rebuilding and re-verifying `FinalizationBinding` + manifest + signed PDF digest) → `PROJECTED` with zero duplicate writes.
  3. **State C (already `PROJECTED` before snapshot)**: restored private signed PDF verified byte-for-byte against persisted `signed_pdf_sha256`.
- **Important distinction**: laboratory measurements on isolated synthetic data; production RPO/RTO targets, off-site escrow, and production KMS key escrow remain subject to human approval before G5/G7 sign-off.
