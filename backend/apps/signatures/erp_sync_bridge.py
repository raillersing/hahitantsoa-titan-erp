"""TitanSign <-> ERP-SYNC transactional bridge (TS-017..TS-020 shared contract).

Preserves a single source of truth:
- ERP-SYNC (`backend/apps/documents/operational_revision.py`, reservations,
  Hahitantsoa events, payments, logistics) owns all commercial state, locks,
  and business transitions via `ERPSyncPort`.
- TitanSign owns signature requests, obsolete-request invalidation, frozen
  operational revisions, Vault evidence, atomic finalization/outbox, durable
  projection receipts, evidence history, and verified signed-PDF readback.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from django.db import connections

from apps.signatures.erp_issuance import AuthorizedRevision, ERPDocumentRevision
from apps.signatures.final_document_readback import (
    PDFReadbackScope,
    PDFReadbackSource,
    read_verified_pdf_pair,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    ProjectionStatus,
)
from apps.signatures.trust.pyhanko_verifier import (
    PyHankoVerificationResult,
    verify_pdf_pades_strict,
)

_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_OPEN_REQUEST_STATES = ("draft", "ready", "in_progress", "partially_signed")


class ERPSyncPort(Protocol):
    """Port implemented by ERP-SYNC (Codex) to wire live ERP state without duplication."""

    def lock_and_resolve_revision(
        self, *, actor_id: UUID, target: ERPDocumentRevision, using: str
    ) -> AuthorizedRevision: ...

    def project_signed_receipt(
        self, receipt: OperationalFinalizationReceipt, using: str
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class DossierEvidenceEntry:
    tenant_id: UUID
    outbox_event_id: UUID
    activity: str
    dossier_id: UUID
    document_id: UUID
    revision_id: UUID
    event_id: UUID | None
    template_key: str
    application_id: UUID | None
    request_id: UUID
    original_pdf_sha256: str
    signed_pdf_sha256: str
    manifest_sha256: str
    roles_sha256: str
    projection_status: ProjectionStatus
    projection_reason: str | None
    created_at: datetime
    projected_at: datetime | None


@dataclass(frozen=True, slots=True)
class VerifiedSignedPDF:
    original_pdf_bytes: bytes
    signed_pdf_bytes: bytes
    original_pdf_sha256: str
    signed_pdf_sha256: str
    pades_verification: PyHankoVerificationResult | None = None


def _valid_uuid(value: object) -> bool:
    return isinstance(value, UUID) and value.int != 0


def enforce_independent_paper_scan_reviewer(
    *, uploader_actor_id: object, reviewer_actor_id: object
) -> None:
    """Enforce strict separation between paper-scan uploader and independent reviewer."""
    if (
        uploader_actor_id is None
        or reviewer_actor_id is None
        or uploader_actor_id == reviewer_actor_id
    ):
        raise SignatureLifecycleError("signature_paper_scan_self_review_forbidden")


def _validated_schema(schema: str) -> str:
    if (
        not isinstance(schema, str)
        or not _SCHEMA.fullmatch(schema)
        or schema in {"public", "information_schema"}
        or schema.startswith("pg_")
    ):
        raise SignatureLifecycleError("signature_bridge_invalid_schema")
    return schema


def invalidate_obsolete_requests_for_document(
    *,
    tenant_id: UUID,
    current_revision_id: UUID,
    superseded_revision_ids: tuple[UUID, ...],
    using: str = "default",
) -> tuple[UUID, ...]:
    """Atomically cancel open signature requests bound to superseded revisions.

    Must execute inside an active PostgreSQL transaction (caller holds the
    dossier/document lock from ERP-SYNC). Never invalidates `current_revision_id`
    and never mutates already-terminal (`completed`, `cancelled`, `declined`,
    `expired`, `failed`) or `finalizing` requests.
    """
    if not _valid_uuid(tenant_id) or not _valid_uuid(current_revision_id):
        raise SignatureLifecycleError("signature_invalidation_invalid_scope")
    if not isinstance(superseded_revision_ids, tuple) or not superseded_revision_ids:
        return ()
    if any(not _valid_uuid(rid) or rid == current_revision_id for rid in superseded_revision_ids):
        raise SignatureLifecycleError("signature_invalidation_invalid_scope")

    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")

    from apps.signatures.models import SignatureRequest

    qs = (
        SignatureRequest.objects.using(using)
        .select_for_update()
        .filter(
            tenant_id=tenant_id,
            revision_id__in=superseded_revision_ids,
            state__in=_OPEN_REQUEST_STATES,
        )
        .order_by("id")
    )
    cancelled: list[UUID] = []
    for req in qs:
        req.state = "cancelled"
        req.save(using=using, update_fields=["state"])
        cancelled.append(req.id)
    return tuple(cancelled)


def require_request_revision_current(
    *,
    tenant_id: UUID,
    request_id: UUID,
    current_revision_id: UUID,
    using: str = "default",
) -> None:
    """Fail closed if a signature request is cancelled/obsolete or bound to a stale revision."""
    if not all(_valid_uuid(v) for v in (tenant_id, request_id, current_revision_id)):
        raise SignatureLifecycleError("signature_revision_obsolete")

    from apps.signatures.models import SignatureRequest

    req = (
        SignatureRequest.objects.using(using)
        .filter(tenant_id=tenant_id, pk=request_id)
        .only("id", "revision_id", "state")
        .first()
    )
    if req is None:
        raise SignatureLifecycleError("signature_revision_obsolete")
    if req.revision_id != current_revision_id:
        raise SignatureLifecycleError("signature_revision_obsolete")
    if req.state not in _OPEN_REQUEST_STATES:
        raise SignatureLifecycleError("signature_request_not_open")


def load_dossier_evidence_history(
    *,
    schema: str,
    tenant_id: UUID,
    activity: str,
    dossier_id: UUID,
    limit: int = 200,
    using: str = "default",
) -> tuple[DossierEvidenceEntry, ...]:
    """Read immutable chronological signature evidence receipts for one ERP dossier."""
    s = _validated_schema(schema)
    if (
        not _valid_uuid(tenant_id)
        or not _valid_uuid(dossier_id)
        or activity not in {"titan", "hahitantsoa"}
        or type(limit) is not int
        or not 1 <= limit <= 1000
    ):
        raise SignatureLifecycleError("signature_history_invalid_scope")
    db = connections[using]
    if db.vendor != "postgresql":
        raise SignatureLifecycleError("signature_transaction_required")
    table = f'"{s}"."titansign_operational_projection_receipt"'
    with db.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT tenant_id, outbox_event_id, activity, dossier_id, document_id,
                   revision_id, event_id, template_key, application_id, request_id,
                   original_pdf_sha256, signed_pdf_sha256, manifest_sha256,
                   roles_sha256, projection_status, projection_reason,
                   created_at, projected_at
            FROM {table}
            WHERE tenant_id = %s AND activity = %s AND dossier_id = %s
            ORDER BY created_at ASC, outbox_event_id ASC
            LIMIT %s
            """,
            [tenant_id, activity, dossier_id, limit],
        )
        rows = cursor.fetchall()
    return tuple(
        DossierEvidenceEntry(
            tenant_id=row[0],
            outbox_event_id=row[1],
            activity=row[2],
            dossier_id=row[3],
            document_id=row[4],
            revision_id=row[5],
            event_id=row[6],
            template_key=row[7],
            application_id=row[8],
            request_id=row[9],
            original_pdf_sha256=row[10],
            signed_pdf_sha256=row[11],
            manifest_sha256=row[12],
            roles_sha256=row[13],
            projection_status=ProjectionStatus(row[14]),
            projection_reason=row[15],
            created_at=row[16],
            projected_at=row[17],
        )
        for row in rows
    )


def verify_and_read_signed_pdf_for_receipt(
    *,
    receipt: OperationalFinalizationReceipt,
    readback_source: PDFReadbackSource,
    trust_roots_pem: tuple[bytes, ...] | None = None,
) -> VerifiedSignedPDF:
    """Read private verified original+signed PDF pair and optionally enforce strict pyHanko."""
    if not isinstance(receipt, OperationalFinalizationReceipt):
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    scope = PDFReadbackScope(
        tenant_id=receipt.tenant_id,
        request_id=receipt.request_id,
        revision_id=receipt.revision_id,
        original_sha256=receipt.original_pdf_sha256,
        final_sha256=receipt.signed_pdf_sha256,
    )
    original_pdf, signed_pdf = read_verified_pdf_pair(scope, readback_source)
    pades_result: PyHankoVerificationResult | None = None
    if trust_roots_pem is not None:
        pades_result = verify_pdf_pades_strict(
            signed_pdf,
            trust_roots_pem=trust_roots_pem,
            tenant_max_pdf_bytes=readback_source.tenant_max_pdf_bytes,
        )
        if not pades_result.verified:
            raise SignatureLifecycleError(f"signature_pades_failed:{pades_result.reason}")
    return VerifiedSignedPDF(
        original_pdf_bytes=original_pdf,
        signed_pdf_bytes=signed_pdf,
        original_pdf_sha256=receipt.original_pdf_sha256,
        signed_pdf_sha256=receipt.signed_pdf_sha256,
        pades_verification=pades_result,
    )
