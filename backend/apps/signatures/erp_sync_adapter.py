"""Hardened Django ORM adapter wiring TitanSign to real ERP-SYNC services (F01–F05).

Lives strictly inside `backend/apps/signatures/` without mutating any ERP-SYNC
module. Enforces every P0 invariant from the Phase 7 counter-review:
- F01: Durable PostgreSQL persistence (`titansign_paper_scan_submission`) for
  paper-scan uploads and independent reviews (zero in-memory state; multi-worker,
  restart, concurrency, double-review, and idempotent replay safe).
- F02: Strictly server-side resolution of canonical frozen revision, current
  document, ERP-SYNC provenance (`apps.documents.operational_revision` — zero
  `ImportError` fallback), and logistics `LogisticsEvent` link.
- F03: Delegates request creation exclusively to the canonical TitanSign issuer
  (`issue_erp_request` -> `issue_signature_request` + `store_request_policy`),
  using server-owned frozen `SignaturePolicySnapshot`, `ParticipantIdentity`,
  policy-driven TTL bounded by `document.valid_until`, and single-live-request
  idempotency.
- F04: Delegates ERP business transitions exclusively to real DEC-009 & logistics
  services (`mark_reservation_draft_contract_signed`,
  `mark_hahitantsoa_event_draft_contract_signed`,
  `update_logistics_event_signature`, and explicit amendment service) inside the
  exact same PostgreSQL transaction & alias (`default`) after locking and
  verifying the immutable projection receipt and current document checksum.
- F05: Enforces object-level binding `(tenant_id, request_id, activity,
  dossier_id, document_id, revision_id)` on every operation, server-scoped
  invalidation, and explicit comparison of downloaded PDF bytes against the
  immutable PostgreSQL `original_pdf_sha256` / `signed_pdf_sha256` hashes.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from hmac import compare_digest
from importlib import import_module
from typing import Protocol
from uuid import UUID

from django.db import connections, transaction
from django.utils import timezone

from apps.signatures.api_views import (
    AuthorizedPDFDownloadDTO,
    IssuedRequestDTO,
    PaperScanReviewDTO,
    UploadedPaperScanDTO,
    VerifiedPDFMetadataDTO,
)
from apps.signatures.erp_issuance import (
    AuthorizedRevision,
    ERPDocumentRevision,
    issue_erp_request,
)
from apps.signatures.erp_sync_bridge import (
    invalidate_obsolete_requests_for_document,
    load_dossier_evidence_history,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    ProjectionStatus,
)
from apps.signatures.paper_scan_store import (
    MAX_PAPER_SCAN_BYTES,
    finalize_paper_scan_review_pg,
    lock_paper_scan_submission_pg,
    record_paper_scan_upload_pg,
)
from apps.signatures.pdf_limits import has_basic_pdf_envelope
from apps.signatures.policies import SignaturePolicySnapshot
from apps.signatures.request_issuance import ParticipantIdentity
from apps.signatures.trust.pyhanko_verifier import verify_pdf_pades_strict

_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_CONTRACT_DOCUMENT_TYPES = frozenset({"contract", "material_contract"})
_AMENDMENT_DOCUMENT_TYPES = frozenset({"amendment"})
_LOGISTICS_DOCUMENT_TYPES = frozenset({"delivery_note", "return_note"})
_FORBIDDEN_SIGNATURE_TYPES = frozenset({"proforma"})
_OPEN_UPLOAD_STATES = frozenset({"ready", "in_progress", "partially_signed"})


class PrivatePDFStore(Protocol):
    """Server-side private immutable binary store (never public URLs)."""

    def read_bytes(self, storage_path: str) -> bytes: ...

    def write_immutable(self, storage_path: str, pdf_bytes: bytes) -> None: ...


@dataclass(frozen=True, slots=True)
class CanonicalRevisionBinding:
    revision_id: UUID
    tenant_id: UUID
    activity: str
    dossier_id: UUID
    document_id: UUID
    event_id: UUID | None
    template_key: str
    application_id: UUID | None
    pdf_sha256: str


@dataclass(frozen=True, slots=True)
class ImmutableReceiptDigests:
    request_id: UUID
    activity: str
    dossier_id: UUID
    document_id: UUID
    revision_id: UUID
    original_pdf_sha256: str
    signed_pdf_sha256: str
    manifest_sha256: str


def _validated_schema(schema: str) -> str:
    if (
        not isinstance(schema, str)
        or not _SCHEMA.fullmatch(schema)
        or schema in {"public", "information_schema"}
        or schema.startswith("pg_")
    ):
        raise SignatureLifecycleError("signature_bridge_invalid_schema")
    return schema


def _default_erp_sync_provenance_resolver(
    *, draft: object, document: object, using: str
) -> UUID | None:
    """Resolve effective ERP-SYNC contract provenance strictly (zero silent ImportError bypass)."""
    try:
        op_rev = import_module("apps.documents.operational_revision")
    except ImportError:
        raise SignatureLifecycleError("signature_erp_sync_provenance_unavailable") from None
    op_rev.lock_operational_document_dossier(draft=draft, template_key=document.template_key)
    effective = op_rev.current_operational_application(
        draft=draft, template_key=document.template_key
    )
    return effective.pk if effective is not None else None


def _require_authenticated_actor(actor: object) -> int:
    from apps.identity.authorization import is_authenticated_active_actor

    if not is_authenticated_active_actor(actor=actor):
        raise SignatureLifecycleError("signature_employee_access_denied")
    actor_pk = getattr(actor, "pk", None)
    if type(actor_pk) is not int or actor_pk <= 0:
        raise SignatureLifecycleError("signature_employee_access_denied")
    return actor_pk


def _require_dossier_write_actor(actor: object, *, document_type: str) -> int:
    from apps.identity.authorization import (
        is_logistics_operator_actor,
        is_reservation_sensitive_actor,
    )

    actor_pk = _require_authenticated_actor(actor)
    if document_type in _LOGISTICS_DOCUMENT_TYPES:
        if not (
            is_logistics_operator_actor(actor=actor) or is_reservation_sensitive_actor(actor=actor)
        ):
            raise SignatureLifecycleError("signature_employee_access_denied")
    elif not is_reservation_sensitive_actor(actor=actor):
        raise SignatureLifecycleError("signature_employee_access_denied")
    return actor_pk


def _require_private_document_read_actor(actor: object) -> int:
    from apps.identity.authorization import is_private_document_actor

    actor_pk = _require_authenticated_actor(actor)
    if not is_private_document_actor(actor=actor):
        raise SignatureLifecycleError("signature_employee_access_denied")
    return actor_pk


def _require_paper_scan_reviewer_actor(actor: object) -> int:
    from apps.identity.authorization import capabilities_for_persisted_actor

    actor_pk = _require_authenticated_actor(actor)
    caps = capabilities_for_persisted_actor(actor=actor)
    if not (caps.get("canSensitiveWrite") and caps.get("canViewAudit")):
        raise SignatureLifecycleError("signature_employee_access_denied")
    return actor_pk


def _lock_dossier_orm(*, activity: str, dossier_id: UUID, using: str):
    if activity == "titan":
        from apps.reservations.models import ReservationDraft

        draft = (
            ReservationDraft.objects.using(using)
            .select_for_update()
            .filter(pk=dossier_id, is_deleted=False)
            .first()
        )
    elif activity == "hahitantsoa":
        from apps.hahitantsoa.models import HahitantsoaEventDraft

        draft = (
            HahitantsoaEventDraft.objects.using(using)
            .select_for_update()
            .filter(pk=dossier_id, is_deleted=False)
            .first()
        )
    else:
        raise SignatureLifecycleError("signature_operational_target_invalid")
    if draft is None:
        raise SignatureLifecycleError("signature_operational_target_invalid")
    return draft


def _lock_document_orm(*, activity: str, dossier_id: UUID, document_id: UUID, using: str):
    from apps.documents.models import DocumentInstance

    owner_filter = (
        {"reservation_draft_id": dossier_id, "hahitantsoa_event_draft__isnull": True}
        if activity == "titan"
        else {"hahitantsoa_event_draft_id": dossier_id, "reservation_draft__isnull": True}
    )
    doc = (
        DocumentInstance.objects.using(using)
        .select_for_update()
        .filter(pk=document_id, **owner_filter)
        .first()
    )
    if doc is None or doc.voided_at is not None or doc.status not in ("generated", "issued"):
        raise SignatureLifecycleError("signature_operational_target_invalid")
    return doc


def _lock_logistics_handover_event_orm(
    *,
    activity: str,
    dossier_id: UUID,
    document_id: UUID,
    document_type: str,
    event_id: UUID,
    using: str,
):
    from apps.logistics.models import LogisticsEvent

    expected_operation = "outbound" if document_type == "delivery_note" else "return"
    owner_filter = (
        {"reservation_draft_id": dossier_id, "hahitantsoa_event_draft__isnull": True}
        if activity == "titan"
        else {"hahitantsoa_event_draft_id": dossier_id, "reservation_draft__isnull": True}
    )
    event = (
        LogisticsEvent.objects.using(using)
        .select_for_update()
        .filter(pk=event_id, **owner_filter)
        .first()
    )
    if (
        event is None
        or event.event_type != "handover"
        or event.operation != expected_operation
        or event.status != "completed"
        or event.signature_required is not True
    ):
        raise SignatureLifecycleError("signature_operational_target_invalid")
    # Post-#993 ERP-SYNC schema binds LogisticsEvent directly to DocumentInstance
    if hasattr(event, "document_instance_id") and event.document_instance_id != document_id:
        raise SignatureLifecycleError("signature_operational_target_invalid")
    return event


def _verify_stored_document_pdf(*, document, pdf_store: PrivatePDFStore) -> bytes:
    """Read real private PDF bytes from storage and verify SHA-256 against DocumentInstance."""
    storage_path = getattr(document, "pdf_storage_path", None)
    checksum = getattr(document, "pdf_content_checksum", None)
    if not isinstance(storage_path, str) or not storage_path:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    if not isinstance(checksum, str) or len(checksum) != 64:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    try:
        raw_bytes = pdf_store.read_bytes(storage_path)
    except Exception:
        raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
    if (
        type(raw_bytes) is not bytes
        or not raw_bytes
        or not has_basic_pdf_envelope(raw_bytes)
        or not compare_digest(sha256(raw_bytes).hexdigest(), checksum)
    ):
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    return raw_bytes


def _load_canonical_revision_for_document(
    *,
    schema: str,
    tenant_id: UUID,
    activity: str,
    dossier_id: UUID,
    document_id: UUID,
    pdf_sha256: str,
    using: str,
) -> CanonicalRevisionBinding:
    """Resolve the server-frozen `titansign_operational_revision` row for a document."""
    s = _validated_schema(schema)
    table = f'"{s}"."titansign_operational_revision"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT revision_id, tenant_id, activity, dossier_id, document_id,
                   event_id, template_key, application_id, pdf_sha256
            FROM {table}
            WHERE tenant_id = %s AND document_id = %s AND pdf_sha256 = %s
            """,
            [tenant_id, document_id, pdf_sha256],
        )
        row = cursor.fetchone()
    if row is None:
        raise SignatureLifecycleError("signature_revision_scope_mismatch")
    binding = CanonicalRevisionBinding(*row)
    if binding.activity != activity or binding.dossier_id != dossier_id:
        raise SignatureLifecycleError("signature_revision_scope_mismatch")
    return binding


def _load_canonical_revision_by_id(
    *, schema: str, tenant_id: UUID, revision_id: UUID, using: str
) -> CanonicalRevisionBinding:
    s = _validated_schema(schema)
    table = f'"{s}"."titansign_operational_revision"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT revision_id, tenant_id, activity, dossier_id, document_id,
                   event_id, template_key, application_id, pdf_sha256
            FROM {table}
            WHERE tenant_id = %s AND revision_id = %s
            """,
            [tenant_id, revision_id],
        )
        row = cursor.fetchone()
    if row is None:
        raise SignatureLifecycleError("signature_revision_scope_mismatch")
    return CanonicalRevisionBinding(*row)


def _load_dossier_revision_ids(
    *, schema: str, tenant_id: UUID, activity: str, dossier_id: UUID, using: str
) -> frozenset[UUID]:
    s = _validated_schema(schema)
    table = f'"{s}"."titansign_operational_revision"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT revision_id
            FROM {table}
            WHERE tenant_id = %s AND activity = %s AND dossier_id = %s
            """,
            [tenant_id, activity, dossier_id],
        )
        return frozenset(row[0] for row in cursor.fetchall())


def _load_immutable_receipt_for_request(
    *, schema: str, tenant_id: UUID, request_id: UUID, using: str
) -> ImmutableReceiptDigests:
    s = _validated_schema(schema)
    table = f'"{s}"."titansign_operational_projection_receipt"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT request_id, activity, dossier_id, document_id, revision_id,
                   original_pdf_sha256, signed_pdf_sha256, manifest_sha256
            FROM {table}
            WHERE tenant_id = %s AND request_id = %s
            ORDER BY created_at DESC
            LIMIT 1
            """,
            [tenant_id, request_id],
        )
        row = cursor.fetchone()
    if row is None:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    return ImmutableReceiptDigests(*row)


def project_erp_signed_document_atomic(
    *,
    schema: str,
    receipt: OperationalFinalizationReceipt,
    actor: object,
    resolve_provenance: Callable[..., UUID | None] | None = None,
    apply_amendment_service: Callable[..., None] | None = None,
    signed_by_client_name: str = "",
    signed_document_storage_path: str = "",
    using: str = "default",
) -> None:
    """Apply authoritative ERP-SYNC business services inside the caller's PostgreSQL transaction.

    Enforces F04:
    - Requires active PostgreSQL transaction on `using == "default"` (same
      transaction & DB alias as outbox/projection receipt).
    - Verifies the locked durable `titansign_operational_projection_receipt` row
      matches `receipt` digests and verifies `DocumentInstance.pdf_content_checksum`
      under lock (`SELECT ... FOR UPDATE`).
    - Delegates to REAL ERP services:
      * Titan `material_contract` -> `mark_reservation_draft_contract_signed`
      * Hahitantsoa `contract` -> `mark_hahitantsoa_event_draft_contract_signed`
      * `amendment` -> explicit `apply_amendment_service` (fails closed if absent)
      * Logistics handover -> `update_logistics_event_signature`
    - Records durable `AuditEvent` in the exact same transaction.
    """
    from apps.audit.models import AuditEvent

    db = connections[using]
    if using != "default" or db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    _require_authenticated_actor(actor)
    s = _validated_schema(schema)

    # Lock & verify durable projection receipt matches receipt digests inside same tx
    receipt_table = f'"{s}"."titansign_operational_projection_receipt"'
    with db.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT document_id, revision_id, request_id, original_pdf_sha256,
                   signed_pdf_sha256, manifest_sha256
            FROM {receipt_table}
            WHERE tenant_id = %s AND outbox_event_id = %s
            FOR UPDATE
            """,
            [receipt.tenant_id, receipt.outbox_event_id],
        )
        rrow = cursor.fetchone()
    if (
        rrow is None
        or rrow[0] != receipt.document_id
        or rrow[1] != receipt.revision_id
        or rrow[2] != receipt.request_id
        or not compare_digest(rrow[3], receipt.original_pdf_sha256)
        or not compare_digest(rrow[4], receipt.signed_pdf_sha256)
        or not compare_digest(rrow[5], receipt.manifest_sha256)
    ):
        raise SignatureLifecycleError("signature_operational_finalization_conflict")

    draft = _lock_dossier_orm(activity=receipt.activity, dossier_id=receipt.dossier_id, using=using)
    doc = _lock_document_orm(
        activity=receipt.activity,
        dossier_id=receipt.dossier_id,
        document_id=receipt.document_id,
        using=using,
    )
    if doc.document_type in _FORBIDDEN_SIGNATURE_TYPES:
        raise SignatureLifecycleError("signature_operational_target_invalid")
    if not isinstance(doc.pdf_content_checksum, str) or not compare_digest(
        doc.pdf_content_checksum, receipt.original_pdf_sha256
    ):
        raise SignatureLifecycleError("signature_operational_finalization_conflict")

    provenance_fn = resolve_provenance or _default_erp_sync_provenance_resolver
    effective_app_id = provenance_fn(draft=draft, document=doc, using=using)
    if effective_app_id is not None and receipt.application_id not in (None, effective_app_id):
        raise SignatureLifecycleError("signature_revision_obsolete")

    if doc.document_type in _CONTRACT_DOCUMENT_TYPES:
        if receipt.activity == "titan":
            from apps.reservations.confirmation import mark_reservation_draft_contract_signed

            mark_reservation_draft_contract_signed(reservation_draft=draft, actor=actor)
        else:
            from apps.hahitantsoa.services import mark_hahitantsoa_event_draft_contract_signed

            mark_hahitantsoa_event_draft_contract_signed(event_draft=draft, actor=actor)
    elif doc.document_type in _AMENDMENT_DOCUMENT_TYPES:
        if not callable(apply_amendment_service):
            raise SignatureLifecycleError("signature_amendment_service_required")
        apply_amendment_service(
            draft=draft, document=doc, receipt=receipt, actor=actor, using=using
        )
    elif doc.document_type in _LOGISTICS_DOCUMENT_TYPES:
        if draft.status != "confirmed" or receipt.event_id is None:
            raise SignatureLifecycleError("signature_operational_target_invalid")
        event = _lock_logistics_handover_event_orm(
            activity=receipt.activity,
            dossier_id=receipt.dossier_id,
            document_id=receipt.document_id,
            document_type=doc.document_type,
            event_id=receipt.event_id,
            using=using,
        )
        from apps.logistics.models import HandoverSignatureStatus
        from apps.logistics.services import update_logistics_event_signature

        update_logistics_event_signature(
            actor=actor,
            event=event,
            signature_status=HandoverSignatureStatus.RECEIVED,
            signed_by_client_name=signed_by_client_name or draft.customer.display_name,
            signed_document_file=signed_document_storage_path,
        )
    else:
        raise SignatureLifecycleError("signature_operational_target_invalid")

    AuditEvent.objects.using(using).create(
        actor=actor,
        action="titansign.operational_document_projected",
        target_type="document_instance",
        target_id=str(doc.pk),
        metadata={
            "activity": receipt.activity,
            "dossier_id": str(receipt.dossier_id),
            "document_id": str(receipt.document_id),
            "revision_id": str(receipt.revision_id),
            "request_id": str(receipt.request_id),
            "outbox_event_id": str(receipt.outbox_event_id),
            "original_pdf_sha256": receipt.original_pdf_sha256,
            "signed_pdf_sha256": receipt.signed_pdf_sha256,
            "manifest_sha256": receipt.manifest_sha256,
            "event_id": str(receipt.event_id) if receipt.event_id else None,
            "projection_status": ProjectionStatus.PROJECTED.value,
        },
    )


class DjangoCommercialSignatureGateway:
    """Hardened `CommercialSignatureGateway` backed by durable PostgreSQL & real ERP ORM."""

    def __init__(
        self,
        *,
        schema: str,
        tenant_id: UUID,
        pdf_store: PrivatePDFStore,
        policies: Mapping[tuple[UUID, str, str], SignaturePolicySnapshot],
        approved_template_policies: Mapping[str, str],
        resolve_participants: Callable[[object, object, str], tuple[ParticipantIdentity, ...]],
        read_page_count: Callable[[bytes], int],
        available_methods: frozenset[str] = frozenset({"native", "paper_scan"}),
        resolve_provenance: Callable[..., UUID | None] | None = None,
        trust_roots_pem: tuple[bytes, ...] | None = None,
        resolve_pdf_storage_paths: Callable[[UUID], tuple[str, str]] | None = None,
        using: str = "default",
    ) -> None:
        self._schema = _validated_schema(schema)
        self._tenant_id = tenant_id
        self._pdf_store = pdf_store
        self._policies = policies
        self._approved_template_policies = approved_template_policies
        self._resolve_participants = resolve_participants
        self._read_page_count = read_page_count
        self._available_methods = available_methods
        self._resolve_provenance = resolve_provenance or _default_erp_sync_provenance_resolver
        self._trust_roots_pem = trust_roots_pem
        self._resolve_pdf_storage_paths = resolve_pdf_storage_paths
        self._using = using

    def issue_request(
        self,
        *,
        actor: object,
        activity: str,
        dossier_id: UUID,
        document_id: UUID,
        revision_id: UUID,
        event_id: UUID | None,
    ) -> IssuedRequestDTO:
        """Issue via canonical `issue_erp_request` after strict server-side provenance & locks."""
        with transaction.atomic(using=self._using):
            draft = _lock_dossier_orm(activity=activity, dossier_id=dossier_id, using=self._using)
            doc = _lock_document_orm(
                activity=activity,
                dossier_id=dossier_id,
                document_id=document_id,
                using=self._using,
            )
            if doc.document_type in _FORBIDDEN_SIGNATURE_TYPES:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            actor_pk = _require_dossier_write_actor(actor, document_type=doc.document_type)

            # F02: Strict ERP-SYNC provenance resolution (never silently bypassed on ImportError)
            effective_app_id = self._resolve_provenance(
                draft=draft, document=doc, using=self._using
            )
            doc_app_id = getattr(doc, "effective_contract_application_id", None)
            if effective_app_id is not None and doc_app_id != effective_app_id:
                raise SignatureLifecycleError("signature_revision_obsolete")

            now = timezone.now()
            if doc.valid_until is not None and doc.valid_until.astimezone(UTC) <= now.astimezone(
                UTC
            ):
                raise SignatureLifecycleError("signature_revision_obsolete")

            if doc.document_type in _LOGISTICS_DOCUMENT_TYPES:
                if draft.status != "confirmed" or event_id is None:
                    raise SignatureLifecycleError("signature_operational_target_invalid")
                event = _lock_logistics_handover_event_orm(
                    activity=activity,
                    dossier_id=dossier_id,
                    document_id=document_id,
                    document_type=doc.document_type,
                    event_id=event_id,
                    using=self._using,
                )
                if event.signature_received is not False or event.signature_status != "pending":
                    raise SignatureLifecycleError("signature_operational_target_invalid")
            elif event_id is not None:
                raise SignatureLifecycleError("signature_operational_target_invalid")

            # Verify real private PDF bytes and resolve canonical frozen server revision (F02)
            pdf_bytes = _verify_stored_document_pdf(document=doc, pdf_store=self._pdf_store)
            canonical_rev = _load_canonical_revision_for_document(
                schema=self._schema,
                tenant_id=self._tenant_id,
                activity=activity,
                dossier_id=dossier_id,
                document_id=document_id,
                pdf_sha256=doc.pdf_content_checksum,
                using=self._using,
            )
            if canonical_rev.revision_id != revision_id or canonical_rev.event_id != event_id:
                raise SignatureLifecycleError("signature_revision_scope_mismatch")

            policy_key = self._approved_template_policies.get(doc.template_key)
            if not isinstance(policy_key, str) or not policy_key:
                raise SignatureLifecycleError("signature_policy_unavailable")
            page_count = self._read_page_count(pdf_bytes)
            if type(page_count) is not int or not 0 < page_count < 2**31:
                raise SignatureLifecycleError("signature_pdf_readback_invalid")
            participants = self._resolve_participants(draft, doc, self._using)
            core_target = ERPDocumentRevision(
                tenant_id=self._tenant_id,
                activity=activity,
                document_id=document_id,
                revision_id=canonical_rev.revision_id,
            )

            # F03: Canonical issuance engine (frozen policy snapshot, participants, policy TTL,
            # single-live-request lock) — zero synthetic policy_sha or hardcoded 24h TTL.
            req = issue_erp_request(
                actor_id=actor_pk,
                target=core_target,
                resolve_authorized_revision=lambda a_id, tgt, alias: AuthorizedRevision(
                    revision=tgt,
                    policy_key=policy_key,
                    document_sha256=doc.pdf_content_checksum,
                    page_count=page_count,
                    participants=participants,
                    available_methods=self._available_methods,
                ),
                policies=self._policies,
                using=self._using,
            )
            if doc.valid_until is not None and req.expires_at > doc.valid_until:
                raise SignatureLifecycleError("signature_request_issuance_invalid")
            return IssuedRequestDTO(
                request_id=req.id,
                revision_id=req.revision_id,
                document_sha256=req.document_sha256,
                policy_sha256=req.policy_sha256,
                state=req.state,
                expires_at_iso=req.expires_at.astimezone(UTC).isoformat(),
            )

    def invalidate_obsolete(
        self,
        *,
        actor: object,
        activity: str,
        dossier_id: UUID,
        current_revision_id: UUID,
        superseded_revision_ids: tuple[UUID, ...],
    ) -> tuple[UUID, ...]:
        """Server-scoped invalidation: only revisions belonging to `(tenant, activity, dossier)`."""
        _require_dossier_write_actor(actor, document_type="contract")
        with transaction.atomic(using=self._using):
            _lock_dossier_orm(activity=activity, dossier_id=dossier_id, using=self._using)
            dossier_revs = _load_dossier_revision_ids(
                schema=self._schema,
                tenant_id=self._tenant_id,
                activity=activity,
                dossier_id=dossier_id,
                using=self._using,
            )
            # F05: Reject foreign or cross-dossier revision IDs
            if current_revision_id not in dossier_revs:
                raise SignatureLifecycleError("signature_invalidation_invalid_scope")
            if superseded_revision_ids:
                if any(rid not in dossier_revs for rid in superseded_revision_ids):
                    raise SignatureLifecycleError("signature_invalidation_invalid_scope")
                scoped_superseded = superseded_revision_ids
            else:
                scoped_superseded = tuple(
                    sorted(rid for rid in dossier_revs if rid != current_revision_id)
                )
            return invalidate_obsolete_requests_for_document(
                tenant_id=self._tenant_id,
                current_revision_id=current_revision_id,
                superseded_revision_ids=scoped_superseded,
                using=self._using,
            )

    def upload_paper_scan(
        self,
        *,
        actor: object,
        request_id: UUID,
        pdf_bytes: bytes,
        scan_sha256: str,
        scan_size_bytes: int,
    ) -> UploadedPaperScanDTO:
        """Persist verified real PDF scan durably in PostgreSQL + private storage (F01 + F05)."""
        if (
            type(pdf_bytes) is not bytes
            or not 0 < len(pdf_bytes) <= MAX_PAPER_SCAN_BYTES
            or len(pdf_bytes) != scan_size_bytes
            or not has_basic_pdf_envelope(pdf_bytes)
            or not compare_digest(sha256(pdf_bytes).hexdigest(), scan_sha256)
        ):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")

        from apps.signatures.models import SignatureRequest

        with transaction.atomic(using=self._using):
            req = (
                SignatureRequest.objects.using(self._using)
                .select_for_update()
                .filter(pk=request_id, tenant_id=self._tenant_id)
                .first()
            )
            if req is None:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            if req.state not in _OPEN_UPLOAD_STATES or req.expires_at <= timezone.now():
                raise SignatureLifecycleError("signature_request_not_open")

            rev = _load_canonical_revision_by_id(
                schema=self._schema,
                tenant_id=self._tenant_id,
                revision_id=req.revision_id,
                using=self._using,
            )
            _lock_dossier_orm(activity=rev.activity, dossier_id=rev.dossier_id, using=self._using)
            doc = _lock_document_orm(
                activity=rev.activity,
                dossier_id=rev.dossier_id,
                document_id=rev.document_id,
                using=self._using,
            )
            actor_pk = _require_dossier_write_actor(actor, document_type=doc.document_type)

            storage_path = f"titansign/paper_scans/{self._tenant_id}/{request_id}/{scan_sha256}.pdf"
            record, created = record_paper_scan_upload_pg(
                schema=self._schema,
                tenant_id=self._tenant_id,
                request_id=request_id,
                activity=rev.activity,
                dossier_id=rev.dossier_id,
                document_id=rev.document_id,
                revision_id=rev.revision_id,
                storage_path=storage_path,
                scan_sha256=scan_sha256,
                scan_size_bytes=scan_size_bytes,
                uploader_actor_id=actor_pk,
                using=self._using,
            )
            if created:
                self._pdf_store.write_immutable(record.storage_path, pdf_bytes)
            return UploadedPaperScanDTO(
                scan_id=record.scan_id,
                scan_sha256=record.scan_sha256,
                scan_size_bytes=record.scan_size_bytes,
                status=record.review_status,
            )

    def review_paper_scan(
        self,
        *,
        actor: object,
        request_id: UUID,
        scan_id: UUID,
        decision: str,
        note: str,
    ) -> PaperScanReviewDTO:
        """Atomically review a durable paper-scan row once under `FOR UPDATE` (F01 + F05)."""
        from apps.audit.models import AuditEvent
        from apps.signatures.models import SignatureRequest

        reviewer_pk = _require_paper_scan_reviewer_actor(actor)
        with transaction.atomic(using=self._using):
            locked_scan = lock_paper_scan_submission_pg(
                schema=self._schema,
                tenant_id=self._tenant_id,
                request_id=request_id,
                scan_id=scan_id,
                using=self._using,
            )
            req = (
                SignatureRequest.objects.using(self._using)
                .select_for_update()
                .filter(pk=request_id, tenant_id=self._tenant_id)
                .first()
            )
            if req is None or req.revision_id != locked_scan.revision_id:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            if req.state not in _OPEN_UPLOAD_STATES or req.expires_at <= timezone.now():
                raise SignatureLifecycleError("signature_request_not_open")
            _lock_dossier_orm(
                activity=locked_scan.activity,
                dossier_id=locked_scan.dossier_id,
                using=self._using,
            )
            _lock_document_orm(
                activity=locked_scan.activity,
                dossier_id=locked_scan.dossier_id,
                document_id=locked_scan.document_id,
                using=self._using,
            )

            # Re-read real private file from storage and verify size + SHA-256
            raw = self._pdf_store.read_bytes(locked_scan.storage_path)
            if (
                type(raw) is not bytes
                or len(raw) != locked_scan.scan_size_bytes
                or not has_basic_pdf_envelope(raw)
            ):
                raise SignatureLifecycleError("signature_pdf_readback_invalid")
            observed_sha = sha256(raw).hexdigest()

            finalized = finalize_paper_scan_review_pg(
                schema=self._schema,
                tenant_id=self._tenant_id,
                request_id=request_id,
                scan_id=scan_id,
                reviewer_actor_id=reviewer_pk,
                decision=decision,
                note=note,
                expected_scan_sha256=observed_sha,
                using=self._using,
            )
            AuditEvent.objects.using(self._using).create(
                actor=actor,
                action="titansign.paper_scan_review_recorded",
                target_type="signature_request",
                target_id=str(request_id),
                metadata={
                    "activity": finalized.activity,
                    "dossier_id": str(finalized.dossier_id),
                    "document_id": str(finalized.document_id),
                    "revision_id": str(finalized.revision_id),
                    "scan_id": str(finalized.scan_id),
                    "review_id": str(finalized.review_id),
                    "scan_sha256": finalized.scan_sha256,
                    "decision": finalized.review_status,
                    "note": finalized.review_note,
                    "uploader_actor_id": str(finalized.uploader_actor_id),
                },
            )
            return PaperScanReviewDTO(
                request_id=request_id,
                review_id=finalized.review_id,
                decision=finalized.review_status,
                projection_status="unprojected",
            )

    def dossier_history(
        self, *, actor: object, activity: str, dossier_id: UUID
    ) -> list[dict[str, object]]:
        """Read chronological evidence history after verifying actor & dossier existence (F05)."""
        _require_private_document_read_actor(actor)
        with transaction.atomic(using=self._using):
            _lock_dossier_orm(activity=activity, dossier_id=dossier_id, using=self._using)
        entries = load_dossier_evidence_history(
            schema=self._schema,
            tenant_id=self._tenant_id,
            activity=activity,
            dossier_id=dossier_id,
            using=self._using,
        )
        return [
            {
                "outbox_event_id": str(e.outbox_event_id),
                "activity": e.activity,
                "dossier_id": str(e.dossier_id),
                "document_id": str(e.document_id),
                "revision_id": str(e.revision_id),
                "event_id": str(e.event_id) if e.event_id else None,
                "template_key": e.template_key,
                "request_id": str(e.request_id),
                "original_pdf_sha256": e.original_pdf_sha256,
                "signed_pdf_sha256": e.signed_pdf_sha256,
                "projection_status": e.projection_status.value,
                "created_at": e.created_at.astimezone(UTC).isoformat()
                if isinstance(e.created_at, datetime)
                else str(e.created_at),
            }
            for e in entries
        ]

    def verified_pdf_metadata(self, *, actor: object, request_id: UUID) -> VerifiedPDFMetadataDTO:
        """Verify original & signed PDFs against immutable PostgreSQL receipt hashes (F05)."""
        _require_private_document_read_actor(actor)
        if self._resolve_pdf_storage_paths is None:
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        immutable = _load_immutable_receipt_for_request(
            schema=self._schema,
            tenant_id=self._tenant_id,
            request_id=request_id,
            using=self._using,
        )
        with transaction.atomic(using=self._using):
            _lock_dossier_orm(
                activity=immutable.activity, dossier_id=immutable.dossier_id, using=self._using
            )
        orig_path, signed_path = self._resolve_pdf_storage_paths(request_id)
        orig_bytes = self._pdf_store.read_bytes(orig_path)
        signed_bytes = self._pdf_store.read_bytes(signed_path)
        orig_sha = sha256(orig_bytes).hexdigest()
        signed_sha = sha256(signed_bytes).hexdigest()
        if not compare_digest(orig_sha, immutable.original_pdf_sha256) or not compare_digest(
            signed_sha, immutable.signed_pdf_sha256
        ):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        if self._trust_roots_pem is not None:
            pades = verify_pdf_pades_strict(signed_bytes, trust_roots_pem=self._trust_roots_pem)
            pades_ok, pades_reason = pades.verified, pades.reason
        else:
            pades_ok, pades_reason = False, "no_trust_root_configured"
        return VerifiedPDFMetadataDTO(
            request_id=request_id,
            revision_id=immutable.revision_id,
            original_pdf_sha256=orig_sha,
            signed_pdf_sha256=signed_sha,
            pades_verified=pades_ok,
            pades_reason=pades_reason,
        )

    def read_authorized_pdf(
        self, *, actor: object, request_id: UUID, kind: str
    ) -> AuthorizedPDFDownloadDTO:
        """Download private PDF ONLY after object binding & immutable hash verification (F05)."""
        _require_private_document_read_actor(actor)
        if kind not in {"original", "signed"} or self._resolve_pdf_storage_paths is None:
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        immutable = _load_immutable_receipt_for_request(
            schema=self._schema,
            tenant_id=self._tenant_id,
            request_id=request_id,
            using=self._using,
        )
        with transaction.atomic(using=self._using):
            _lock_dossier_orm(
                activity=immutable.activity, dossier_id=immutable.dossier_id, using=self._using
            )
        orig_path, signed_path = self._resolve_pdf_storage_paths(request_id)
        path = orig_path if kind == "original" else signed_path
        expected_sha = (
            immutable.original_pdf_sha256 if kind == "original" else immutable.signed_pdf_sha256
        )
        raw = self._pdf_store.read_bytes(path)
        digest = sha256(raw).hexdigest()
        # F05: Strict comparison against immutable PostgreSQL hash for BOTH original & signed!
        if not compare_digest(digest, expected_sha) or not has_basic_pdf_envelope(raw):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        return AuthorizedPDFDownloadDTO(
            pdf_bytes=raw,
            sha256_hex=digest,
            filename=f"titansign-{kind}-{str(request_id)[:8]}.pdf",
        )
