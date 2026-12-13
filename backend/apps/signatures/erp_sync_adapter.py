"""Concrete Django ORM adapter wiring TitanSign to real ERP-SYNC models & permissions.

Lives strictly inside `backend/apps/signatures/` without mutating any ERP-SYNC
module. Consumes real Django models (`ReservationDraft`, `HahitantsoaEventDraft`,
`DocumentInstance`, `LogisticsEvent`, `AuditEvent`) and real authorization rules
(`apps.identity.authorization`), and automatically delegates operational
contract provenance to `apps.documents.operational_revision` when present.

Security invariants:
- Never trusts browser-supplied hashes, statuses, or actor claims.
- Enforces server-side user/activity/dossier/document authorization.
- Locks dossier + document rows (`SELECT ... FOR UPDATE`) before resolution or
  projection inside the exact same PostgreSQL transaction.
- Verifies real private PDF bytes against `DocumentInstance.pdf_content_checksum`.
- Preserves DEC-009: proformas cannot be signed as contracts; signing a contract
  NEVER confirms a dossier without received deposit; logistics handover requires
  confirmed dossier + valid `event_id`.
- Enforces distinct independent reviewer (`uploader != reviewer`) + `canSensitiveWrite`
  and `canViewAudit` for paper-scan approval.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from hmac import compare_digest
from importlib import import_module
from typing import Protocol
from uuid import UUID, uuid4

from django.db import transaction
from django.utils import timezone

from apps.signatures.api_views import (
    AuthorizedPDFDownloadDTO,
    IssuedRequestDTO,
    PaperScanReviewDTO,
    UploadedPaperScanDTO,
    VerifiedPDFMetadataDTO,
)
from apps.signatures.erp_sync_bridge import (
    enforce_independent_paper_scan_reviewer,
    invalidate_obsolete_requests_for_document,
    load_dossier_evidence_history,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    ProjectionStatus,
)
from apps.signatures.pdf_limits import has_basic_pdf_envelope
from apps.signatures.trust.pyhanko_verifier import verify_pdf_pades_strict

_CONTRACT_DOCUMENT_TYPES = frozenset({"contract", "material_contract", "amendment"})
_LOGISTICS_DOCUMENT_TYPES = frozenset({"delivery_note", "return_note"})
_FORBIDDEN_SIGNATURE_TYPES = frozenset({"proforma"})


class PrivatePDFStore(Protocol):
    """Server-side private immutable binary store (never public URLs)."""

    def read_bytes(self, storage_path: str) -> bytes: ...

    def write_immutable(self, storage_path: str, pdf_bytes: bytes) -> None: ...


@dataclass(frozen=True, slots=True)
class StoredPaperScan:
    scan_id: UUID
    request_id: UUID
    storage_path: str
    scan_sha256: str
    scan_size_bytes: int
    uploader_actor_id: object


def _resolve_operational_revision_module():
    """Load `apps.documents.operational_revision` (from #993 ERP-SYNC) if available."""
    try:
        return import_module("apps.documents.operational_revision")
    except ImportError:
        return None


def _require_authenticated_actor(actor: object) -> None:
    from apps.identity.authorization import is_authenticated_active_actor

    if not is_authenticated_active_actor(actor=actor):
        raise SignatureLifecycleError("signature_employee_access_denied")


def _require_dossier_write_actor(actor: object, *, document_type: str) -> None:
    from apps.identity.authorization import (
        is_logistics_operator_actor,
        is_reservation_sensitive_actor,
    )

    _require_authenticated_actor(actor)
    if document_type in _LOGISTICS_DOCUMENT_TYPES:
        if not (
            is_logistics_operator_actor(actor=actor) or is_reservation_sensitive_actor(actor=actor)
        ):
            raise SignatureLifecycleError("signature_employee_access_denied")
    elif not is_reservation_sensitive_actor(actor=actor):
        raise SignatureLifecycleError("signature_employee_access_denied")


def _require_private_document_read_actor(actor: object) -> None:
    from apps.identity.authorization import is_private_document_actor

    _require_authenticated_actor(actor)
    if not is_private_document_actor(actor=actor):
        raise SignatureLifecycleError("signature_employee_access_denied")


def _require_paper_scan_reviewer_actor(actor: object) -> None:
    from apps.identity.authorization import capabilities_for_persisted_actor

    _require_authenticated_actor(actor)
    caps = capabilities_for_persisted_actor(actor=actor)
    if not (caps.get("canSensitiveWrite") and caps.get("canViewAudit")):
        raise SignatureLifecycleError("signature_employee_access_denied")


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
    if doc is None or doc.voided_at is not None:
        raise SignatureLifecycleError("signature_operational_target_invalid")
    return doc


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


def project_erp_signed_document_atomic(
    *,
    receipt: OperationalFinalizationReceipt,
    actor: object,
    using: str = "default",
) -> None:
    """Apply authoritative ERP-SYNC side effects inside the caller's PostgreSQL transaction.

    Preserves DEC-009:
    - Signing a contract/amendment stamps `contract_signed_at` + `contract_signed_by`
      ONLY when not yet set, and NEVER confirms the dossier or bypasses deposit.
    - Signing a logistics handover verifies the dossier is confirmed and the
      `LogisticsEvent` belongs to the dossier, then records durable `AuditEvent`.
    - Always appends a durable `AuditEvent` inside the same transaction so
      rollback reverts both ERP state and audit together.
    """
    from apps.audit.models import AuditEvent
    from apps.documents.models import DocumentInstance

    _require_authenticated_actor(actor)
    draft = _lock_dossier_orm(activity=receipt.activity, dossier_id=receipt.dossier_id, using=using)
    doc = _lock_document_orm(
        activity=receipt.activity,
        dossier_id=receipt.dossier_id,
        document_id=receipt.document_id,
        using=using,
    )
    if doc.document_type in _FORBIDDEN_SIGNATURE_TYPES:
        raise SignatureLifecycleError("signature_operational_target_invalid")

    now = timezone.now()
    if doc.document_type in _CONTRACT_DOCUMENT_TYPES:
        # Preserve `contract_signed_marker_complete` constraint; NEVER confirm without deposit.
        if draft.contract_signed_at is None:
            draft.contract_signed_at = now
            draft.contract_signed_by = actor
            draft.save(using=using, update_fields=["contract_signed_at", "contract_signed_by"])
    elif doc.document_type in _LOGISTICS_DOCUMENT_TYPES:
        if draft.status != "confirmed" or receipt.event_id is None:
            raise SignatureLifecycleError("signature_operational_target_invalid")
        from apps.logistics.models import LogisticsEvent

        owner_filter = (
            {"reservation_draft_id": receipt.dossier_id}
            if receipt.activity == "titan"
            else {"hahitantsoa_event_draft_id": receipt.dossier_id}
        )
        event = (
            LogisticsEvent.objects.using(using)
            .select_for_update()
            .filter(pk=receipt.event_id, **owner_filter)
            .first()
        )
        if event is None:
            raise SignatureLifecycleError("signature_operational_target_invalid")

    AuditEvent.objects.using(using).create(
        actor=actor,
        action="titansign.operational_document_projected",
        target_type="document_instance",
        target_id=str(DocumentInstance.objects.using(using).get(pk=doc.pk).pk),
        metadata={
            "activity": receipt.activity,
            "dossier_id": str(receipt.dossier_id),
            "document_id": str(receipt.document_id),
            "revision_id": str(receipt.revision_id),
            "request_id": str(receipt.request_id),
            "outbox_event_id": str(receipt.outbox_event_id),
            "signed_pdf_sha256": receipt.signed_pdf_sha256,
            "manifest_sha256": receipt.manifest_sha256,
            "event_id": str(receipt.event_id) if receipt.event_id else None,
            "projection_status": ProjectionStatus.PROJECTED.value,
        },
    )


class DjangoCommercialSignatureGateway:
    """Concrete `CommercialSignatureGateway` backed by real ERP ORM models & private PDF storage."""

    def __init__(
        self,
        *,
        schema: str,
        tenant_id: UUID,
        pdf_store: PrivatePDFStore,
        trust_roots_pem: tuple[bytes, ...] | None = None,
        resolve_signed_pdf_path: Callable[[UUID], tuple[str, str, str, UUID]] | None = None,
        using: str = "default",
    ) -> None:
        self._schema = schema
        self._tenant_id = tenant_id
        self._pdf_store = pdf_store
        self._trust_roots_pem = trust_roots_pem
        self._resolve_signed_pdf_path = resolve_signed_pdf_path
        self._using = using
        self._pending_scans: dict[UUID, StoredPaperScan] = {}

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
            _require_dossier_write_actor(actor, document_type=doc.document_type)

            # Enforce ERP-SYNC provenance lock when operational_revision.py (#993) is present
            op_rev = _resolve_operational_revision_module()
            if op_rev is not None:
                op_rev.lock_operational_document_dossier(draft=draft, template_key=doc.template_key)
                effective_app = op_rev.current_operational_application(
                    draft=draft, template_key=doc.template_key
                )
                doc_app_id = getattr(doc, "effective_contract_application_id", None)
                if effective_app is not None and doc_app_id != effective_app.pk:
                    raise SignatureLifecycleError("signature_revision_obsolete")

            now = timezone.now()
            if doc.valid_until is not None and doc.valid_until.astimezone(UTC) <= now.astimezone(
                UTC
            ):
                raise SignatureLifecycleError("signature_revision_obsolete")

            if doc.document_type in _LOGISTICS_DOCUMENT_TYPES:
                if draft.status != "confirmed" or event_id is None:
                    raise SignatureLifecycleError("signature_operational_target_invalid")
            elif event_id is not None:
                raise SignatureLifecycleError("signature_operational_target_invalid")

            # Verify real private PDF bytes against DocumentInstance.pdf_content_checksum
            _verify_stored_document_pdf(document=doc, pdf_store=self._pdf_store)
            policy_sha = sha256(f"{activity}:{doc.template_key}:v1".encode("ascii")).hexdigest()
            expires_at = now + timezone.timedelta(hours=24)
            from apps.signatures.models import SignatureRequest

            req = SignatureRequest.objects.using(self._using).create(
                tenant_id=self._tenant_id,
                revision_id=revision_id,
                document_sha256=doc.pdf_content_checksum,
                policy_sha256=policy_sha,
                state="ready",
                created_at=now,
                expires_at=expires_at,
            )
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
        _require_dossier_write_actor(actor, document_type="contract")
        with transaction.atomic(using=self._using):
            _lock_dossier_orm(activity=activity, dossier_id=dossier_id, using=self._using)
            return invalidate_obsolete_requests_for_document(
                tenant_id=self._tenant_id,
                current_revision_id=current_revision_id,
                superseded_revision_ids=superseded_revision_ids,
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
        _require_dossier_write_actor(actor, document_type="contract")
        if not has_basic_pdf_envelope(pdf_bytes) or not compare_digest(
            sha256(pdf_bytes).hexdigest(), scan_sha256
        ):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        scan_id = uuid4()
        storage_path = f"titansign/paper_scans/{self._tenant_id}/{request_id}/{scan_id}.pdf"
        self._pdf_store.write_immutable(storage_path, pdf_bytes)
        stored = StoredPaperScan(
            scan_id=scan_id,
            request_id=request_id,
            storage_path=storage_path,
            scan_sha256=scan_sha256,
            scan_size_bytes=scan_size_bytes,
            uploader_actor_id=getattr(actor, "pk", None),
        )
        self._pending_scans[scan_id] = stored
        return UploadedPaperScanDTO(
            scan_id=scan_id,
            scan_sha256=scan_sha256,
            scan_size_bytes=scan_size_bytes,
            status="pending_review",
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
        from apps.audit.models import AuditEvent

        _require_paper_scan_reviewer_actor(actor)
        stored = self._pending_scans.get(scan_id)
        if stored is None or stored.request_id != request_id:
            raise SignatureLifecycleError("signature_operational_target_invalid")
        enforce_independent_paper_scan_reviewer(
            uploader_actor_id=stored.uploader_actor_id,
            reviewer_actor_id=getattr(actor, "pk", None),
        )
        # Re-read real private file from storage and verify digest before recording review
        raw = self._pdf_store.read_bytes(stored.storage_path)
        if not compare_digest(sha256(raw).hexdigest(), stored.scan_sha256):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        review_id = uuid4()
        with transaction.atomic(using=self._using):
            AuditEvent.objects.using(self._using).create(
                actor=actor,
                action="titansign.paper_scan_review_recorded",
                target_type="signature_request",
                target_id=str(request_id),
                metadata={
                    "scan_id": str(scan_id),
                    "review_id": str(review_id),
                    "scan_sha256": stored.scan_sha256,
                    "decision": decision,
                    "note": note,
                    "uploader_actor_id": str(stored.uploader_actor_id),
                },
            )
        return PaperScanReviewDTO(
            request_id=request_id,
            review_id=review_id,
            decision=decision,
            projection_status="unprojected",
        )

    def dossier_history(
        self, *, actor: object, activity: str, dossier_id: UUID
    ) -> list[dict[str, object]]:
        _require_private_document_read_actor(actor)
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
        _require_private_document_read_actor(actor)
        if self._resolve_signed_pdf_path is None:
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        orig_path, signed_path, expected_orig_sha, rev_id = self._resolve_signed_pdf_path(
            request_id
        )
        orig_bytes = self._pdf_store.read_bytes(orig_path)
        signed_bytes = self._pdf_store.read_bytes(signed_path)
        orig_sha = sha256(orig_bytes).hexdigest()
        signed_sha = sha256(signed_bytes).hexdigest()
        if not compare_digest(orig_sha, expected_orig_sha):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        if self._trust_roots_pem is not None:
            pades = verify_pdf_pades_strict(signed_bytes, trust_roots_pem=self._trust_roots_pem)
            pades_ok, pades_reason = pades.verified, pades.reason
        else:
            pades_ok, pades_reason = False, "no_trust_root_configured"
        return VerifiedPDFMetadataDTO(
            request_id=request_id,
            revision_id=rev_id,
            original_pdf_sha256=orig_sha,
            signed_pdf_sha256=signed_sha,
            pades_verified=pades_ok,
            pades_reason=pades_reason,
        )

    def read_authorized_pdf(
        self, *, actor: object, request_id: UUID, kind: str
    ) -> AuthorizedPDFDownloadDTO:
        _require_private_document_read_actor(actor)
        if kind not in {"original", "signed"} or self._resolve_signed_pdf_path is None:
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        orig_path, signed_path, expected_orig_sha, _ = self._resolve_signed_pdf_path(request_id)
        path = orig_path if kind == "original" else signed_path
        raw = self._pdf_store.read_bytes(path)
        digest = sha256(raw).hexdigest()
        if kind == "original" and not compare_digest(digest, expected_orig_sha):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        if not has_basic_pdf_envelope(raw):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        return AuthorizedPDFDownloadDTO(
            pdf_bytes=raw,
            sha256_hex=digest,
            filename=f"titansign-{kind}-{str(request_id)[:8]}.pdf",
        )
