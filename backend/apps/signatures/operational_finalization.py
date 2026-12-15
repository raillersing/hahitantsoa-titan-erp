"""TS-019/020 operational finalization verification and atomic outbox projection.

Connects Core finalization (`FinalizationBinding` + `OutboxCandidate`) with the
frozen operational revision (`OperationalRevision`) and independent signed-PDF
verification without duplicating the outbox infrastructure or mutating ERP-SYNC
files.

Key invariants:
- Reuses `apps.signatures.finalization_manifest.finalization_manifest` (single
  canonical digest, zero duplication, import-safe).
- Reuses `apps.signatures.outbox_store.consume_next_candidate` as the single
  PostgreSQL outbox infrastructure.
- Persists durable projection receipts in PostgreSQL inside the exact same
  atomic transaction (`SELECT ... FOR UPDATE`) as the ERP database projection,
  eliminating duplicate effects under concurrency, crash, or replay.
- Enforces monotonic `unprojected -> projected` transition via PostgreSQL
  trigger and keeps explicit `UNPROJECTED` state with zero fake ERP side effects
  when no ERP projection adapter is mounted.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from hashlib import sha256
from hmac import compare_digest
from types import MappingProxyType
from uuid import UUID

from django.db import connections

from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
    roles_evidence_fingerprint,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_issuance import ROUTES, DocumentRoute
from apps.signatures.operational_revision_store import OperationalRevision
from apps.signatures.outbox_store import (
    AdapterUnavailableOutboxError,
    OutboxCandidate,
    consume_next_candidate,
    list_quarantined_candidates,
)
from apps.signatures.pdf_limits import (
    PDFLimitError,
    has_basic_pdf_envelope,
    resolve_pdf_limit,
)

_ERROR = "signature_operational_finalization_invalid"
_CONFLICT_ERROR = "signature_operational_finalization_conflict"
_TX_ERROR = "signature_transaction_required"
_UNPROJECTED_ACK_ERROR = "signature_unprojected_ack_forbidden"
_ADAPTER_REQUIRED_ERROR = "signature_erp_adapter_required"
_QUARANTINE_NOT_FOUND_ERROR = "signature_quarantined_candidate_not_found"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_ZERO_UUID = "00000000-0000-0000-0000-000000000000"

# Commercial contract & amendment templates eligible for operational projection
# (kept distinct from operational_issuance.ROUTES which remains post-contract only).
FINALIZATION_ROUTES = MappingProxyType(
    {
        **ROUTES,
        "titan.material_contract.v1": DocumentRoute("titan", "material_contract"),
        "hahitantsoa.contract.v1": DocumentRoute("hahitantsoa", "contract"),
        "titan.material_amendment.v1": DocumentRoute("titan", "amendment", current_contract=True),
        "hahitantsoa.contract_amendment.v1": DocumentRoute(
            "hahitantsoa", "amendment", current_contract=True
        ),
    }
)


class ProjectionStatus(StrEnum):
    PROJECTED = "projected"
    UNPROJECTED = "unprojected"


@dataclass(frozen=True, slots=True)
class UnprojectedReceiptRef:
    tenant_id: UUID
    outbox_event_id: UUID
    activity: str
    dossier_id: UUID
    document_id: UUID
    revision_id: UUID
    request_id: UUID
    manifest_sha256: str
    projection_reason: str | None


@dataclass(frozen=True, slots=True)
class OperationalFinalizationReceipt:
    tenant_id: UUID
    activity: str
    dossier_id: UUID
    document_id: UUID
    revision_id: UUID
    event_id: UUID | None
    template_key: str
    application_id: UUID | None
    request_id: UUID
    policy_sha256: str
    original_pdf_sha256: str
    signed_pdf_sha256: str
    manifest_sha256: str
    roles_sha256: str
    roles: tuple[ExpectedRoleEvidence, ...]
    outbox_event_id: UUID
    projection_status: ProjectionStatus
    projection_reason: str | None = None

    @property
    def participant_ids(self) -> tuple[UUID, ...]:
        return tuple(role.participant_id for role in self.roles)


def _fail(code: str = _ERROR) -> None:
    raise SignatureLifecycleError(code)


def _valid_uuid(value: object) -> bool:
    return isinstance(value, UUID) and value.int != 0


def _valid_digest(value: object) -> bool:
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


def _table(schema: str) -> str:
    if (
        not isinstance(schema, str)
        or not _SCHEMA.fullmatch(schema)
        or schema in {"public", "information_schema"}
        or schema.startswith("pg_")
    ):
        _fail()
    return f'"{schema}"."titansign_operational_projection_receipt"'


def operational_projection_schema_statements(schema: str) -> tuple[str, ...]:
    """Candidate PostgreSQL DDL for atomic idempotent operational projection receipts.

    Enforces single row per `(tenant_id, outbox_event_id)`, cryptographic digest
    formats, immutability of all identity/evidence columns, prohibition of
    DELETE/TRUNCATE, and strictly one-way `unprojected -> projected` transition.
    """
    table = _table(schema)
    guard_fn = f'"{schema}"."ts_guard_operational_projection"'
    return (
        f"""CREATE TABLE {table} (
            tenant_id uuid NOT NULL CHECK (tenant_id <> '{_ZERO_UUID}'::uuid),
            outbox_event_id uuid NOT NULL CHECK (outbox_event_id <> '{_ZERO_UUID}'::uuid),
            activity varchar(16) NOT NULL CHECK (activity IN ('titan', 'hahitantsoa')),
            dossier_id uuid NOT NULL CHECK (dossier_id <> '{_ZERO_UUID}'::uuid),
            document_id uuid NOT NULL CHECK (document_id <> '{_ZERO_UUID}'::uuid),
            revision_id uuid NOT NULL CHECK (revision_id <> '{_ZERO_UUID}'::uuid),
            event_id uuid CHECK (event_id <> '{_ZERO_UUID}'::uuid),
            template_key varchar(128) NOT NULL,
            application_id uuid CHECK (application_id <> '{_ZERO_UUID}'::uuid),
            request_id uuid NOT NULL CHECK (request_id <> '{_ZERO_UUID}'::uuid),
            policy_sha256 varchar(64) NOT NULL CHECK (policy_sha256 ~ '^[0-9a-f]{{64}}$'),
            original_pdf_sha256 varchar(64) NOT NULL
                CHECK (original_pdf_sha256 ~ '^[0-9a-f]{{64}}$'),
            signed_pdf_sha256 varchar(64) NOT NULL
                CHECK (signed_pdf_sha256 ~ '^[0-9a-f]{{64}}$'),
            manifest_sha256 varchar(64) NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{{64}}$'),
            roles_sha256 varchar(64) NOT NULL CHECK (roles_sha256 ~ '^[0-9a-f]{{64}}$'),
            projection_status varchar(16) NOT NULL
                CHECK (projection_status IN ('unprojected', 'projected')),
            projection_reason varchar(128),
            created_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
            projected_at timestamptz,
            PRIMARY KEY (tenant_id, outbox_event_id),
            CHECK (original_pdf_sha256 <> signed_pdf_sha256),
            CHECK (
                (projection_status = 'unprojected' AND projected_at IS NULL)
                OR (
                    projection_status = 'projected'
                    AND projection_reason IS NULL
                    AND projected_at IS NOT NULL
                )
            )
        )""",
        f"""CREATE FUNCTION {guard_fn}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
                RAISE EXCEPTION 'TitanSign operational projection receipt is immutable'
                    USING ERRCODE = '55000';
            END IF;
            IF OLD.tenant_id <> NEW.tenant_id
               OR OLD.outbox_event_id <> NEW.outbox_event_id
               OR OLD.activity <> NEW.activity
               OR OLD.dossier_id <> NEW.dossier_id
               OR OLD.document_id <> NEW.document_id
               OR OLD.revision_id <> NEW.revision_id
               OR OLD.event_id IS DISTINCT FROM NEW.event_id
               OR OLD.template_key <> NEW.template_key
               OR OLD.application_id IS DISTINCT FROM NEW.application_id
               OR OLD.request_id <> NEW.request_id
               OR OLD.policy_sha256 <> NEW.policy_sha256
               OR OLD.original_pdf_sha256 <> NEW.original_pdf_sha256
               OR OLD.signed_pdf_sha256 <> NEW.signed_pdf_sha256
               OR OLD.manifest_sha256 <> NEW.manifest_sha256
               OR OLD.roles_sha256 <> NEW.roles_sha256
               OR OLD.created_at <> NEW.created_at
            THEN
                RAISE EXCEPTION 'TitanSign operational projection binding is immutable'
                    USING ERRCODE = '55000';
            END IF;
            IF OLD.projection_status = 'projected' THEN
                RAISE EXCEPTION 'TitanSign operational projection already finalized'
                    USING ERRCODE = '55000';
            END IF;
            IF NEW.projection_status <> 'projected' OR NEW.projection_reason IS NOT NULL THEN
                RAISE EXCEPTION 'TitanSign projection allows only unprojected->projected'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$""",
        "CREATE TRIGGER ts_operational_projection_guard "
        "BEFORE UPDATE OR DELETE "
        f"ON {table} FOR EACH ROW EXECUTE FUNCTION {guard_fn}()",
        "CREATE TRIGGER ts_operational_projection_no_truncate "
        "BEFORE TRUNCATE "
        f"ON {table} FOR EACH STATEMENT EXECUTE FUNCTION {guard_fn}()",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_operational_projection_guard",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_operational_projection_no_truncate",
    )


def verify_operational_finalization_binding(
    *,
    revision: OperationalRevision,
    binding: FinalizationBinding,
    candidate: OutboxCandidate,
    signed_pdf_bytes: bytes,
    verify_signed_pdf: Callable[[bytes, bytes, OperationalRevision, FinalizationBinding], None],
    tenant_max_pdf_bytes: int | None = None,
) -> OperationalFinalizationReceipt:
    """Verify exact binding between frozen operational revision, Core finalization, and signed PDF.

    Enforces exact canonical manifest match (`candidate.manifest_sha256 ==
    finalization_manifest(binding)`) and exact role-evidence binding.
    `verify_signed_pdf` must be an independent server-side verifier.
    """
    if (
        not isinstance(revision, OperationalRevision)
        or not isinstance(binding, FinalizationBinding)
        or not isinstance(candidate, OutboxCandidate)
        or not callable(verify_signed_pdf)
    ):
        _fail()

    expected_manifest = finalization_manifest(binding)
    roles_sha256 = roles_evidence_fingerprint(binding.roles)

    target = revision.target
    route = FINALIZATION_ROUTES.get(revision.template_key)
    if route is None or target.activity not in {"titan", "hahitantsoa"}:
        _fail()
    if route.activity != "shared" and route.activity != target.activity:
        _fail()
    if route.operation is not None and not _valid_uuid(target.event_id):
        _fail()
    if route.operation is None and target.event_id is not None:
        _fail()
    if revision.application_id is not None and not _valid_uuid(revision.application_id):
        _fail()
    if any(
        not _valid_uuid(v)
        for v in (
            target.tenant_id,
            target.dossier_id,
            target.document_id,
            target.revision_id,
            candidate.event_id,
            candidate.tenant_id,
            candidate.request_id,
            candidate.revision_id,
        )
    ):
        _fail()

    if (
        target.tenant_id != binding.tenant_id
        or target.tenant_id != candidate.tenant_id
        or target.revision_id != binding.revision_id
        or target.revision_id != candidate.revision_id
        or binding.request_id != candidate.request_id
    ):
        _fail()

    if any(
        not _valid_digest(d)
        for d in (
            revision.pdf_sha256,
            candidate.original_sha256,
            candidate.final_sha256,
            candidate.manifest_sha256,
        )
    ):
        _fail()

    if (
        not compare_digest(revision.pdf_sha256, binding.original_sha256)
        or not compare_digest(revision.pdf_sha256, candidate.original_sha256)
        or not compare_digest(binding.final_sha256, candidate.final_sha256)
        or not compare_digest(expected_manifest, candidate.manifest_sha256)
        or compare_digest(binding.original_sha256, binding.final_sha256)
    ):
        _fail()

    try:
        limit = resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
    except PDFLimitError:
        _fail("signature_pdf_limit_invalid")

    if (
        type(revision.pdf_bytes) is not bytes
        or not 0 < len(revision.pdf_bytes) <= limit
        or not compare_digest(sha256(revision.pdf_bytes).hexdigest(), revision.pdf_sha256)
        or not has_basic_pdf_envelope(revision.pdf_bytes)
    ):
        _fail()

    if (
        type(signed_pdf_bytes) is not bytes
        or not 0 < len(signed_pdf_bytes) <= limit
        or not compare_digest(sha256(signed_pdf_bytes).hexdigest(), binding.final_sha256)
        or not has_basic_pdf_envelope(signed_pdf_bytes)
    ):
        _fail()

    try:
        verify_signed_pdf(revision.pdf_bytes, signed_pdf_bytes, revision, binding)
    except SignatureLifecycleError:
        raise
    except Exception:
        _fail()

    return OperationalFinalizationReceipt(
        tenant_id=target.tenant_id,
        activity=target.activity,
        dossier_id=target.dossier_id,
        document_id=target.document_id,
        revision_id=target.revision_id,
        event_id=target.event_id,
        template_key=revision.template_key,
        application_id=revision.application_id,
        request_id=binding.request_id,
        policy_sha256=binding.policy_sha256,
        original_pdf_sha256=revision.pdf_sha256,
        signed_pdf_sha256=binding.final_sha256,
        manifest_sha256=expected_manifest,
        roles_sha256=roles_sha256,
        roles=binding.roles,
        outbox_event_id=candidate.event_id,
        projection_status=ProjectionStatus.UNPROJECTED,
        projection_reason="verification_only",
    )


def _row_matches_receipt(row: tuple, verified: OperationalFinalizationReceipt) -> bool:
    (
        activity,
        dossier_id,
        document_id,
        revision_id,
        event_id,
        template_key,
        application_id,
        request_id,
        policy_sha256,
        original_pdf_sha256,
        signed_pdf_sha256,
        manifest_sha256,
        roles_sha256,
    ) = row
    return (
        activity == verified.activity
        and dossier_id == verified.dossier_id
        and document_id == verified.document_id
        and revision_id == verified.revision_id
        and event_id == verified.event_id
        and template_key == verified.template_key
        and application_id == verified.application_id
        and request_id == verified.request_id
        and compare_digest(policy_sha256, verified.policy_sha256)
        and compare_digest(original_pdf_sha256, verified.original_pdf_sha256)
        and compare_digest(signed_pdf_sha256, verified.signed_pdf_sha256)
        and compare_digest(manifest_sha256, verified.manifest_sha256)
        and compare_digest(roles_sha256, verified.roles_sha256)
    )


def consume_operational_outbox_projection_pg(
    *,
    schema: str,
    revision: OperationalRevision,
    binding: FinalizationBinding,
    candidate: OutboxCandidate,
    signed_pdf_bytes: bytes,
    verify_signed_pdf: Callable[[bytes, bytes, OperationalRevision, FinalizationBinding], None],
    apply_erp_projection: Callable[[OperationalFinalizationReceipt, str], None] | None = None,
    tenant_max_pdf_bytes: int | None = None,
    using: str = "default",
) -> OperationalFinalizationReceipt:
    """Atomically verify, lock, project, and persist receipt in ONE PostgreSQL transaction.

    Must run inside an active PostgreSQL `transaction.atomic(using=using)` block.
    Serializes concurrent workers on `(tenant_id, outbox_event_id)` via
    `INSERT ... ON CONFLICT DO NOTHING` followed by `SELECT ... FOR UPDATE`.
    If `apply_erp_projection` raises or the process crashes before commit,
    PostgreSQL rolls back BOTH the ERP database write and the receipt update.
    """
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        _fail(_TX_ERROR)
    if apply_erp_projection is not None and not callable(apply_erp_projection):
        _fail()

    table = _table(schema)
    verified = verify_operational_finalization_binding(
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=signed_pdf_bytes,
        verify_signed_pdf=verify_signed_pdf,
        tenant_max_pdf_bytes=tenant_max_pdf_bytes,
    )

    with db.cursor() as cursor:
        cursor.execute(
            f"""
            INSERT INTO {table} (
                tenant_id, outbox_event_id, activity, dossier_id, document_id,
                revision_id, event_id, template_key, application_id, request_id,
                policy_sha256, original_pdf_sha256, signed_pdf_sha256,
                manifest_sha256, roles_sha256, projection_status, projection_reason
            )
            VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, 'unprojected', 'erp_projection_adapter_unavailable'
            )
            ON CONFLICT (tenant_id, outbox_event_id) DO NOTHING
            """,
            [
                verified.tenant_id,
                verified.outbox_event_id,
                verified.activity,
                verified.dossier_id,
                verified.document_id,
                verified.revision_id,
                verified.event_id,
                verified.template_key,
                verified.application_id,
                verified.request_id,
                verified.policy_sha256,
                verified.original_pdf_sha256,
                verified.signed_pdf_sha256,
                verified.manifest_sha256,
                verified.roles_sha256,
            ],
        )
        cursor.execute(
            f"""
            SELECT activity, dossier_id, document_id, revision_id, event_id,
                   template_key, application_id, request_id,
                   policy_sha256, original_pdf_sha256, signed_pdf_sha256,
                   manifest_sha256, roles_sha256,
                   projection_status, projection_reason
            FROM {table}
            WHERE tenant_id = %s AND outbox_event_id = %s
            FOR UPDATE
            """,
            [verified.tenant_id, verified.outbox_event_id],
        )
        row = cursor.fetchone()
        if row is None or not _row_matches_receipt(row[:13], verified):
            _fail(_CONFLICT_ERROR)

        existing_status, existing_reason = row[13], row[14]
        if existing_status == ProjectionStatus.PROJECTED.value:
            return replace(
                verified,
                projection_status=ProjectionStatus.PROJECTED,
                projection_reason=None,
            )

        if apply_erp_projection is None:
            return replace(
                verified,
                projection_status=ProjectionStatus.UNPROJECTED,
                projection_reason=existing_reason or "erp_projection_adapter_unavailable",
            )

        projected = replace(
            verified,
            projection_status=ProjectionStatus.PROJECTED,
            projection_reason=None,
        )
        # Execute ERP database projection and monotonic receipt transition in the
        # exact same PostgreSQL transaction so crash/error rolls back both.
        apply_erp_projection(projected, using)
        cursor.execute(
            f"""
            UPDATE {table}
            SET projection_status = 'projected',
                projection_reason = NULL,
                projected_at = pg_catalog.clock_timestamp()
            WHERE tenant_id = %s
              AND outbox_event_id = %s
              AND projection_status = 'unprojected'
            """,
            [verified.tenant_id, verified.outbox_event_id],
        )
        if cursor.rowcount != 1:
            _fail(_CONFLICT_ERROR)
        return projected


def consume_operational_outbox_event_atomic(
    *,
    schema: str,
    resolve_operational_inputs: Callable[
        [OutboxCandidate, str], tuple[OperationalRevision, FinalizationBinding, bytes]
    ],
    verify_signed_pdf: Callable[[bytes, bytes, OperationalRevision, FinalizationBinding], None],
    apply_erp_projection: Callable[[OperationalFinalizationReceipt, str], None] | None = None,
    defer_when_unprojected: bool = True,
    allow_durable_unprojected_ack: bool = False,
    tenant_max_pdf_bytes: int | None = None,
    using: str = "default",
) -> tuple[str | None, OperationalFinalizationReceipt | None]:
    """Reuse the existing `outbox_store.consume_next_candidate` for operational projection.

    No second outbox table is introduced. The outbox lock (`FOR UPDATE SKIP
    LOCKED`), cryptographic/manifest verification, durable projection receipt,
    ERP database projection callback, and `delivered` acknowledgement share a
    single PostgreSQL transaction.

    When `apply_erp_projection is None`:
    - `defer_when_unprojected=True` (default): verifies the candidate and
      binding without writing any phantom receipt, then raises
      `AdapterUnavailableOutboxError` so the outbox candidate remains `pending`
      with `attempts` UNCHANGED (never exhausting attempts or triggering
      quarantine during prolonged adapter unavailability). Returns
      `("deferred", None)` so callers never mistake an uncommitted in-memory
      object for a persisted `UNPROJECTED` receipt.
    - `defer_when_unprojected=False` requires explicit
      `allow_durable_unprojected_ack=True` (otherwise fails closed with
      `signature_unprojected_ack_forbidden`). When explicitly authorized,
      commits a durable `UNPROJECTED` receipt in PostgreSQL atomically with
      outbox intake; recover later via `list_unprojected_receipts_pg` and
      `replay_unprojected_receipt_pg`.
    """
    if not callable(resolve_operational_inputs) or not callable(verify_signed_pdf):
        _fail()
    if apply_erp_projection is not None and not callable(apply_erp_projection):
        _fail()
    if not defer_when_unprojected and not allow_durable_unprojected_ack:
        _fail(_UNPROJECTED_ACK_ERROR)

    receipt_holder: list[OperationalFinalizationReceipt] = []

    def _project_in_outbox_tx(candidate: OutboxCandidate, alias: str) -> None:
        revision, binding, signed_pdf_bytes = resolve_operational_inputs(candidate, alias)
        if apply_erp_projection is None and defer_when_unprojected:
            # Verify cryptographic/manifest integrity fail-closed, then defer
            # without consuming an outbox attempt or claiming a persisted receipt.
            verify_operational_finalization_binding(
                revision=revision,
                binding=binding,
                candidate=candidate,
                signed_pdf_bytes=signed_pdf_bytes,
                verify_signed_pdf=verify_signed_pdf,
                tenant_max_pdf_bytes=tenant_max_pdf_bytes,
            )
            raise AdapterUnavailableOutboxError("erp_projection_adapter_unavailable")

        receipt = consume_operational_outbox_projection_pg(
            schema=schema,
            revision=revision,
            binding=binding,
            candidate=candidate,
            signed_pdf_bytes=signed_pdf_bytes,
            verify_signed_pdf=verify_signed_pdf,
            apply_erp_projection=apply_erp_projection,
            tenant_max_pdf_bytes=tenant_max_pdf_bytes,
            using=alias,
        )
        receipt_holder.append(receipt)

    state = consume_next_candidate(
        schema=schema,
        apply_database_projection=_project_in_outbox_tx,
        using=using,
    )
    if state == "delivered" and receipt_holder:
        return state, receipt_holder[-1]
    return state, None


def list_unprojected_receipts_pg(
    *,
    schema: str,
    tenant_id: UUID | None = None,
    limit: int = 100,
    using: str = "default",
) -> tuple[UnprojectedReceiptRef, ...]:
    """List durable `UNPROJECTED` receipts awaiting explicit replay once adapter is mounted."""
    table = _table(schema)
    if tenant_id is not None and not _valid_uuid(tenant_id):
        _fail()
    if type(limit) is not int or not 1 <= limit <= 1000:
        _fail()
    db = connections[using]
    if db.vendor != "postgresql":
        _fail(_TX_ERROR)
    with db.cursor() as cursor:
        if tenant_id is None:
            cursor.execute(
                f"""
                SELECT tenant_id, outbox_event_id, activity, dossier_id,
                       document_id, revision_id, request_id, manifest_sha256,
                       projection_reason
                FROM {table}
                WHERE projection_status = 'unprojected'
                ORDER BY created_at, outbox_event_id
                LIMIT %s
                """,
                [limit],
            )
        else:
            cursor.execute(
                f"""
                SELECT tenant_id, outbox_event_id, activity, dossier_id,
                       document_id, revision_id, request_id, manifest_sha256,
                       projection_reason
                FROM {table}
                WHERE projection_status = 'unprojected' AND tenant_id = %s
                ORDER BY created_at, outbox_event_id
                LIMIT %s
                """,
                [tenant_id, limit],
            )
        rows = cursor.fetchall()
    return tuple(UnprojectedReceiptRef(*row) for row in rows)


def replay_unprojected_receipt_pg(
    *,
    schema: str,
    revision: OperationalRevision,
    binding: FinalizationBinding,
    candidate: OutboxCandidate,
    signed_pdf_bytes: bytes,
    verify_signed_pdf: Callable[[bytes, bytes, OperationalRevision, FinalizationBinding], None],
    apply_erp_projection: Callable[[OperationalFinalizationReceipt, str], None],
    tenant_max_pdf_bytes: int | None = None,
    using: str = "default",
) -> OperationalFinalizationReceipt:
    """Explicitly replay a durable `UNPROJECTED` receipt into `PROJECTED` atomically.

    Requires an active PostgreSQL transaction and a mounted `apply_erp_projection`
    adapter. Re-verifies the canonical binding/manifest/PDF, locks the receipt
    row `FOR UPDATE`, projects atomically, and transitions `unprojected -> projected`.
    Idempotent if already `PROJECTED` with identical binding; fails closed on
    missing receipt or conflicting binding.
    """
    if not callable(apply_erp_projection):
        _fail(_ADAPTER_REQUIRED_ERROR)
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        _fail(_TX_ERROR)
    table = _table(schema)
    with db.cursor() as cursor:
        cursor.execute(
            f"SELECT projection_status FROM {table} "
            "WHERE tenant_id = %s AND outbox_event_id = %s FOR UPDATE",
            [candidate.tenant_id, candidate.event_id],
        )
        row = cursor.fetchone()
    if row is None:
        _fail(_CONFLICT_ERROR)
    return consume_operational_outbox_projection_pg(
        schema=schema,
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=signed_pdf_bytes,
        verify_signed_pdf=verify_signed_pdf,
        apply_erp_projection=apply_erp_projection,
        tenant_max_pdf_bytes=tenant_max_pdf_bytes,
        using=using,
    )


def replay_quarantined_candidate_pg(
    *,
    schema: str,
    revision: OperationalRevision,
    binding: FinalizationBinding,
    candidate: OutboxCandidate,
    signed_pdf_bytes: bytes,
    verify_signed_pdf: Callable[[bytes, bytes, OperationalRevision, FinalizationBinding], None],
    apply_erp_projection: Callable[[OperationalFinalizationReceipt, str], None],
    tenant_max_pdf_bytes: int | None = None,
    using: str = "default",
) -> OperationalFinalizationReceipt:
    """Controlled atomic replay of a genuinely quarantined outbox candidate.

    Verifies that `candidate` is recorded in `titansign_finalization_outbox`
    with `state = 'quarantined'` and exact matching digests without mutating the
    immutable quarantined outbox audit row, then executes the atomic idempotent
    projection receipt + ERP database write inside the caller's PG transaction.
    """
    if not callable(apply_erp_projection):
        _fail(_ADAPTER_REQUIRED_ERROR)
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        _fail(_TX_ERROR)
    quarantined = list_quarantined_candidates(
        schema=schema, tenant_id=candidate.tenant_id, limit=1000, using=using
    )
    if candidate not in quarantined:
        _fail(_QUARANTINE_NOT_FOUND_ERROR)
    return consume_operational_outbox_projection_pg(
        schema=schema,
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=signed_pdf_bytes,
        verify_signed_pdf=verify_signed_pdf,
        apply_erp_projection=apply_erp_projection,
        tenant_max_pdf_bytes=tenant_max_pdf_bytes,
        using=using,
    )
