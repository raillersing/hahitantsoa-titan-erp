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
