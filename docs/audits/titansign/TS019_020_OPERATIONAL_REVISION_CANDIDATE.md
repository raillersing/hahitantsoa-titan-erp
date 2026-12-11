# TS-019/020 — durable operational revision candidate

Status: disabled by default; local candidate only. No release gate, migration,
CI or real ERP database qualification is asserted. No SYNC, stock, billing,
logistics marker or contract service is changed.

## Installation and ownership

Apply after Core #990, the approved TS-023 `pdf_limits.py` and TS-019/020
operational issuance candidate. Migration `0004_operational_document_revision`
is a proposed slot: reconcile migration numbering with the actual integrated
TitanSign graph. Do not run on production or create a competing schema.
The migration uses the Core dedicated-schema guard and existing append-only
trigger function from 0002. Runtime table access is schema-qualified. Its
owner must be distinct from the runtime application role; grant only SELECT
and INSERT, no ownership, DDL, UPDATE, DELETE or TRUNCATE. Verify trigger and
role integrity independently on the actual DB. This raw-SQL table has no
Django model; document it in the migration and recovery inventory. No
reverse migration deletes stored evidence.

## Flow

`issue_persisted_operational_request` calls the existing `issue_operational_request`.
The server supplies an authorized target with a candidate UUID, never a client
revision identity. After the dossier, event and document locks and the existing
business guards, the resolver checks the registry for the same tenant, document
and PDF SHA-256. It reuses an existing revision UUID only if the template,
activity, dossier, event and effective application all match. Conflicting
metadata is rejected, not silently rewritten. If no snapshot exists, the
current authorized storage path is checked against the canonical document UUID
and digest (legacy 12-hex prefix or full digest). Read only through private
storage, by 64 KiB blocks, with the configurable server/tenant PDF budget.
Verify the original bytes and store them in the append-only registry before
calling the real Core request/participant/policy issuer. This is one atomic
PostgreSQL transaction; failure must roll back all new rows. No storage write
or regeneration is performed. The next issuance reuses the stored bytes,
not the mutable ERP storage path. Separate revisions preserve prior bytes.
The SQL constraint rechecks the length and SHA-256 on insert, and readback
validates both before returning any bytes. A direct repository call is trusted
server-only and checks single-tenant configuration; it is NOT an HTTP API or
object-level authorization service.

## Design and open blockers

The candidate deliberately uses private PostgreSQL `bytea` for the exact
original, to keep freezing and request creation in a single DB transaction
without a cross-storage commit. This duplicates original PDF storage. It does
not add application-level encryption; access control, at-rest protection,
retention, backup/restore and storage capacity need approval and measurement.
The configured 100 MiB default remains unchanged; PostgreSQL/driver and memory
limits still apply. Reading storage and hashing are bounded, but the existing
Core consumes a complete bytes object; this is not an end-to-end streaming
implementation. Large documents and concurrent issuance must be load-tested.
Consider qualified private immutable object storage instead if necessary;
do not migrate or delete evidence automatically. Enable
`TITANSIGN_OPERATIONAL_FREEZE_ENABLED` only after these decisions and actual
migration/role/transaction tests. No policy, signatories or signature zones
are invented by the resolver.

The next work is finalization readback and verified event projection, including
checking live document identity, state and provenance again; an earlier request
must not authorize an operation after a newer PDF or contract revision. The
legacy passation service is not a proof and must not be called by this resolver.
Document generation, corrected return provenance, receipt projection and
synchronization remain on the corresponding authorized business-service path.
The signatory policy resolver, production page parser, HTTP wiring and actual
Core migrations remain required. The SQL test is prepared for the project's
PostgreSQL pytest-django profile, not executed in the isolated local environment.
