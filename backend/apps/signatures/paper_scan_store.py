"""Durable PostgreSQL persistence for paper-scan uploads and independent reviews (F01).

Replaces any in-memory scan registry with an ACID, multi-worker-safe PostgreSQL
table protected by CHECK constraints and a BEFORE UPDATE/DELETE/TRUNCATE guard
trigger:
- Idempotent upload per `(tenant_id, request_id, scan_sha256)` under row/unique
  protection (conflicting size/path fails closed).
- Database-enforced separation `reviewer_actor_id <> uploader_actor_id`.
- Strictly one-way `pending_review -> approved | rejected` transition under
  `SELECT ... FOR UPDATE` (concurrent double-review yields strictly 1 winner).
- Zero DELETE/TRUNCATE and zero mutation of immutable upload columns.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from hmac import compare_digest
from uuid import UUID, uuid4

from django.db import connections

from apps.signatures.lifecycle import SignatureLifecycleError

_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ZERO_UUID = "00000000-0000-0000-0000-000000000000"
MAX_PAPER_SCAN_BYTES = 10 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class DurablePaperScanRecord:
    scan_id: UUID
    tenant_id: UUID
    request_id: UUID
    activity: str
    dossier_id: UUID
    document_id: UUID
    revision_id: UUID
    storage_path: str
    scan_sha256: str
    scan_size_bytes: int
    uploader_actor_id: int
    review_status: str
    review_id: UUID | None
    reviewer_actor_id: int | None
    review_note: str
    created_at: datetime
    reviewed_at: datetime | None


def _table(schema: str) -> str:
    if (
        not isinstance(schema, str)
        or not _SCHEMA.fullmatch(schema)
        or schema in {"public", "information_schema"}
        or schema.startswith("pg_")
    ):
        raise SignatureLifecycleError("signature_paper_scan_invalid_schema")
    return f'"{schema}"."titansign_paper_scan_submission"'


def _valid_uuid(value: object) -> bool:
    return isinstance(value, UUID) and value.int != 0


def _valid_digest(value: object) -> bool:
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


def paper_scan_schema_statements(schema: str) -> tuple[str, ...]:
    """Candidate PostgreSQL DDL for durable paper-scan upload & independent review state."""
    table = _table(schema)
    guard_fn = f'"{schema}"."ts_guard_paper_scan_submission"'
    return (
        f"""CREATE TABLE {table} (
            scan_id uuid PRIMARY KEY CHECK (scan_id <> '{_ZERO_UUID}'::uuid),
            tenant_id uuid NOT NULL CHECK (tenant_id <> '{_ZERO_UUID}'::uuid),
            request_id uuid NOT NULL CHECK (request_id <> '{_ZERO_UUID}'::uuid),
            activity varchar(16) NOT NULL CHECK (activity IN ('titan', 'hahitantsoa')),
            dossier_id uuid NOT NULL CHECK (dossier_id <> '{_ZERO_UUID}'::uuid),
            document_id uuid NOT NULL CHECK (document_id <> '{_ZERO_UUID}'::uuid),
            revision_id uuid NOT NULL CHECK (revision_id <> '{_ZERO_UUID}'::uuid),
            storage_path varchar(512) NOT NULL CHECK (length(storage_path) > 0),
            scan_sha256 varchar(64) NOT NULL CHECK (scan_sha256 ~ '^[0-9a-f]{{64}}$'),
            scan_size_bytes bigint NOT NULL
                CHECK (scan_size_bytes > 0 AND scan_size_bytes <= {MAX_PAPER_SCAN_BYTES}),
            uploader_actor_id bigint NOT NULL CHECK (uploader_actor_id > 0),
            review_status varchar(16) NOT NULL DEFAULT 'pending_review'
                CHECK (review_status IN ('pending_review', 'approved', 'rejected')),
            review_id uuid CHECK (review_id <> '{_ZERO_UUID}'::uuid),
            reviewer_actor_id bigint
                CHECK (reviewer_actor_id IS NULL OR reviewer_actor_id > 0),
            review_note varchar(500) NOT NULL DEFAULT '',
            created_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
            reviewed_at timestamptz,
            UNIQUE (tenant_id, request_id, scan_sha256),
            CHECK (reviewer_actor_id IS NULL OR reviewer_actor_id <> uploader_actor_id),
            CHECK (
                (
                    review_status = 'pending_review'
                    AND review_id IS NULL
                    AND reviewer_actor_id IS NULL
                    AND reviewed_at IS NULL
                )
                OR (
                    review_status IN ('approved', 'rejected')
                    AND review_id IS NOT NULL
                    AND reviewer_actor_id IS NOT NULL
                    AND reviewed_at IS NOT NULL
                )
            )
        )""",
        f"""CREATE FUNCTION {guard_fn}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
                RAISE EXCEPTION 'TitanSign paper scan submission is immutable'
                    USING ERRCODE = '55000';
            END IF;
            IF OLD.scan_id <> NEW.scan_id
               OR OLD.tenant_id <> NEW.tenant_id
               OR OLD.request_id <> NEW.request_id
               OR OLD.activity <> NEW.activity
               OR OLD.dossier_id <> NEW.dossier_id
               OR OLD.document_id <> NEW.document_id
               OR OLD.revision_id <> NEW.revision_id
               OR OLD.storage_path <> NEW.storage_path
               OR OLD.scan_sha256 <> NEW.scan_sha256
               OR OLD.scan_size_bytes <> NEW.scan_size_bytes
               OR OLD.uploader_actor_id <> NEW.uploader_actor_id
               OR OLD.created_at <> NEW.created_at
            THEN
                RAISE EXCEPTION 'TitanSign paper scan upload metadata is immutable'
                    USING ERRCODE = '55000';
            END IF;
            IF OLD.review_status <> 'pending_review' THEN
                RAISE EXCEPTION 'TitanSign paper scan review already finalized'
                    USING ERRCODE = '55000';
            END IF;
            IF NEW.review_status NOT IN ('approved', 'rejected') THEN
                RAISE EXCEPTION 'TitanSign paper scan allows only pending_review->approved|rejected'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$""",
        "CREATE TRIGGER ts_paper_scan_submission_guard "
        "BEFORE UPDATE OR DELETE "
        f"ON {table} FOR EACH ROW EXECUTE FUNCTION {guard_fn}()",
        "CREATE TRIGGER ts_paper_scan_submission_no_truncate "
        "BEFORE TRUNCATE "
        f"ON {table} FOR EACH STATEMENT EXECUTE FUNCTION {guard_fn}()",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_paper_scan_submission_guard",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_paper_scan_submission_no_truncate",
    )


_SELECT_COLUMNS = (
    "scan_id, tenant_id, request_id, activity, dossier_id, document_id, revision_id, "
    "storage_path, scan_sha256, scan_size_bytes, uploader_actor_id, review_status, "
    "review_id, reviewer_actor_id, review_note, created_at, reviewed_at"
)


def _row_to_record(row: tuple) -> DurablePaperScanRecord:
    return DurablePaperScanRecord(*row)


def record_paper_scan_upload_pg(
    *,
    schema: str,
    tenant_id: UUID,
    request_id: UUID,
    activity: str,
    dossier_id: UUID,
    document_id: UUID,
    revision_id: UUID,
    storage_path: str,
    scan_sha256: str,
    scan_size_bytes: int,
    uploader_actor_id: int,
    scan_id: UUID | None = None,
    using: str = "default",
) -> tuple[DurablePaperScanRecord, bool]:
    """Durably persist a verified paper-scan upload in PostgreSQL (idempotent on exact replay).

    Must run inside an active PostgreSQL transaction. Returns `(record, created)`.
    On exact replay `(tenant_id, request_id, scan_sha256)` with matching binding,
    returns `(existing_record, False)`. Conflicting metadata fails closed.
    """
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    chosen_id = scan_id if scan_id is not None else uuid4()
    if (
        not all(
            _valid_uuid(v)
            for v in (chosen_id, tenant_id, request_id, dossier_id, document_id, revision_id)
        )
        or activity not in {"titan", "hahitantsoa"}
        or not isinstance(storage_path, str)
        or not 0 < len(storage_path) <= 512
        or not _valid_digest(scan_sha256)
        or type(scan_size_bytes) is not int
        or not 0 < scan_size_bytes <= MAX_PAPER_SCAN_BYTES
        or type(uploader_actor_id) is not int
        or uploader_actor_id <= 0
    ):
        raise SignatureLifecycleError("signature_paper_scan_invalid")

    table = _table(schema)
    with db.cursor() as cursor:
        cursor.execute(
            f"""
            INSERT INTO {table} (
                scan_id, tenant_id, request_id, activity, dossier_id, document_id,
                revision_id, storage_path, scan_sha256, scan_size_bytes, uploader_actor_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, request_id, scan_sha256) DO NOTHING
            RETURNING {_SELECT_COLUMNS}
            """,
            [
                chosen_id,
                tenant_id,
                request_id,
                activity,
                dossier_id,
                document_id,
                revision_id,
                storage_path,
                scan_sha256,
                scan_size_bytes,
                uploader_actor_id,
            ],
        )
        inserted = cursor.fetchone()
        if inserted is not None:
            return _row_to_record(inserted), True

        cursor.execute(
            f"""
            SELECT {_SELECT_COLUMNS}
            FROM {table}
            WHERE tenant_id = %s AND request_id = %s AND scan_sha256 = %s
            FOR UPDATE
            """,
            [tenant_id, request_id, scan_sha256],
        )
        existing_row = cursor.fetchone()
    if existing_row is None:
        raise SignatureLifecycleError("signature_paper_scan_conflict")
    existing = _row_to_record(existing_row)
    if (
        existing.activity != activity
        or existing.dossier_id != dossier_id
        or existing.document_id != document_id
        or existing.revision_id != revision_id
        or existing.scan_size_bytes != scan_size_bytes
    ):
        raise SignatureLifecycleError("signature_paper_scan_conflict")
    return existing, False


def lock_paper_scan_submission_pg(
    *,
    schema: str,
    tenant_id: UUID,
    request_id: UUID,
    scan_id: UUID,
    using: str = "default",
) -> DurablePaperScanRecord:
    """Lock and return a durable paper-scan row scoped to `(tenant_id, request_id, scan_id)`."""
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    if not all(_valid_uuid(v) for v in (tenant_id, request_id, scan_id)):
        raise SignatureLifecycleError("signature_operational_target_invalid")
    table = _table(schema)
    with db.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT {_SELECT_COLUMNS}
            FROM {table}
            WHERE tenant_id = %s AND request_id = %s AND scan_id = %s
            FOR UPDATE
            """,
            [tenant_id, request_id, scan_id],
        )
        row = cursor.fetchone()
    if row is None:
        raise SignatureLifecycleError("signature_operational_target_invalid")
    return _row_to_record(row)


def finalize_paper_scan_review_pg(
    *,
    schema: str,
    tenant_id: UUID,
    request_id: UUID,
    scan_id: UUID,
    reviewer_actor_id: int,
    decision: str,
    note: str,
    expected_scan_sha256: str,
    using: str = "default",
) -> DurablePaperScanRecord:
    """Atomically finalize `pending_review -> approved | rejected` once under `FOR UPDATE`.

    Enforces:
    - Exact `(tenant_id, request_id, scan_id)` ownership;
    - Strict `reviewer_actor_id != uploader_actor_id` (both app & DB check);
    - Exact `expected_scan_sha256` match against stored digest;
    - Single-winner review: any second review (concurrent or replay) fails
      closed with `signature_paper_scan_already_reviewed`.
    """
    if decision not in {"approved", "rejected"} or type(note) is not str or len(note) > 500:
        raise SignatureLifecycleError("signature_paper_scan_invalid")
    if type(reviewer_actor_id) is not int or reviewer_actor_id <= 0:
        raise SignatureLifecycleError("signature_employee_access_denied")
    if not _valid_digest(expected_scan_sha256):
        raise SignatureLifecycleError("signature_pdf_readback_invalid")

    locked = lock_paper_scan_submission_pg(
        schema=schema,
        tenant_id=tenant_id,
        request_id=request_id,
        scan_id=scan_id,
        using=using,
    )
    if locked.uploader_actor_id == reviewer_actor_id:
        raise SignatureLifecycleError("signature_paper_scan_self_review_forbidden")
    if locked.review_status != "pending_review":
        raise SignatureLifecycleError("signature_paper_scan_already_reviewed")
    if not compare_digest(locked.scan_sha256, expected_scan_sha256):
        raise SignatureLifecycleError("signature_pdf_readback_invalid")

    review_id = uuid4()
    table = _table(schema)
    db = connections[using]
    with db.cursor() as cursor:
        cursor.execute(
            f"""
            UPDATE {table}
            SET review_status = %s,
                review_id = %s,
                reviewer_actor_id = %s,
                review_note = %s,
                reviewed_at = pg_catalog.clock_timestamp()
            WHERE tenant_id = %s
              AND request_id = %s
              AND scan_id = %s
              AND review_status = 'pending_review'
            RETURNING {_SELECT_COLUMNS}
            """,
            [
                decision,
                review_id,
                reviewer_actor_id,
                note,
                tenant_id,
                request_id,
                scan_id,
            ],
        )
        updated = cursor.fetchone()
    if updated is None:
        raise SignatureLifecycleError("signature_paper_scan_already_reviewed")
    return _row_to_record(updated)
