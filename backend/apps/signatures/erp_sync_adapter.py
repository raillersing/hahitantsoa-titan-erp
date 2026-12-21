"""Hardened Django ORM adapter wiring TitanSign to real ERP-SYNC services (F01–F05, R01–R03).

Lives strictly inside `backend/apps/signatures/` without mutating any ERP-SYNC
module. Enforces every P0 invariant and integration reserve:
- F01 / R01: Durable PostgreSQL persistence (`titansign_paper_scan_submission`)
  for paper-scan uploads and independent reviews, storage<->PostgreSQL crash
  recovery, AND complete `review_paper_scan` -> `FinalizationBinding` ->
  `titansign_finalization_outbox` -> `consume_operational_outbox_projection_pg`
  -> real ERP-SYNC projection pipeline inside ONE PostgreSQL transaction.
- F02 / R02: Strictly server-side resolution of canonical frozen revision,
  current document, ERP-SYNC provenance (`apps.documents.operational_revision`,
  zero `ImportError` fallback, exact `application_id` equality refusing `None`
  when an effective application exists, enforced on issue/invalidate/upload/
  review/projection), document-family scoped invalidation, and `LogisticsEvent`
  binding.
- F03: Delegates request creation exclusively to the canonical TitanSign issuer
  (`issue_erp_request` -> `issue_signature_request` + `store_request_policy`).
- F04 / R01: Delegates ERP business transitions exclusively to real DEC-009,
  ERP-SYNC amendment (`apply_titan_approved_amendment` /
  `apply_hahitantsoa_approved_amendment`), and logistics handover
  (`update_logistics_event_signature`) services inside the exact same
  PostgreSQL transaction (`using == "default"`).
- F05 / R02 / R03: Fresh DB-persisted RBAC (`capabilities_for_persisted_actor`)
  with object-level document-type scoping, non-noop server-side PDF structural
  & cryptographic verifier (`verify_signed_pdf_strict_bytes`), and immutable
  PostgreSQL `original_pdf_sha256` / `signed_pdf_sha256` verification on reads.
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from hmac import compare_digest
from importlib import import_module
from types import MappingProxyType
from typing import Protocol
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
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
from apps.signatures.finalization_manifest import (
    FinalizationBinding,
    finalization_manifest,
)
from apps.signatures.lifecycle import (
    RequestState,
    SignatureLifecycleError,
    require_request_transition,
)
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    ProjectionStatus,
    consume_operational_outbox_projection_pg,
)
from apps.signatures.operational_issuance import OperationalTarget
from apps.signatures.operational_revision_store import OperationalRevision
from apps.signatures.outbox_store import OutboxCandidate, stage_outbox_candidate
from apps.signatures.paper_finalization_binding import (
    PAPER_SCAN_OUTBOX_NS,
    build_paper_finalization_binding,
    paper_review_outbox_event_id,
)
from apps.signatures.paper_scan_store import (
    MAX_PAPER_SCAN_BYTES,
    finalize_paper_scan_review_pg,
    lock_paper_scan_submission_pg,
    record_paper_scan_upload_pg,
)
from apps.signatures.paper_sealed_artifact import PAPER_SEALED_PROVIDER
from apps.signatures.paper_sealed_runtime import (
    prepare_reviewed_paper_artifact,
    verify_paper_projection,
)
from apps.signatures.pdf_limits import PDFLimitError, has_basic_pdf_envelope, resolve_pdf_limit
from apps.signatures.policies import SignaturePolicySnapshot
from apps.signatures.request_issuance import ParticipantIdentity
from apps.signatures.trust.pyhanko_verifier import verify_pdf_pades_strict

_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_PAPER_SCAN_OUTBOX_NS = PAPER_SCAN_OUTBOX_NS
_CONTRACT_DOCUMENT_TYPES = frozenset({"contract", "material_contract"})
_AMENDMENT_DOCUMENT_TYPES = frozenset({"amendment", "material_amendment", "contract_amendment"})
_LOGISTICS_DOCUMENT_TYPES = frozenset({"delivery_note", "return_note"})
_FORBIDDEN_SIGNATURE_TYPES = frozenset({"proforma"})
_OPEN_UPLOAD_STATES = frozenset({"ready", "in_progress", "partially_signed"})

# Canonical document-family classification by exact template key (R02).
# Proforma templates are deliberately excluded (forbidden for signature).
_DOCUMENT_FAMILY_BY_TEMPLATE = MappingProxyType(
    {
        "titan.material_contract.v1": "contract",
        "hahitantsoa.contract.v1": "contract",
        "titan.material_amendment.v1": "amendment",
        "hahitantsoa.contract_amendment.v1": "amendment",
        "titan.delivery_note.v1": "delivery_note",
        "hahitantsoa.delivery_note.v1": "delivery_note",
        "shared.return_note.v1": "return_note",
        "shared.preparation_sheet.v1": "preparation_sheet",
        "hahitantsoa.preparation_sheet.v1": "preparation_sheet",
        "titan.invoice.v1": "invoice",
        "hahitantsoa.invoice.v1": "invoice",
        "titan.payment_receipt.v1": "payment_receipt",
        "hahitantsoa.payment_receipt.v1": "payment_receipt",
        "shared.payment_refund_receipt.v1": "payment_refund_receipt",
        "titan.breakage_repair_invoice.v1": "breakage_repair_invoice",
        "hahitantsoa.breakage_repair_invoice.v1": "breakage_repair_invoice",
        "hahitantsoa.liability_release.v1": "liability_release",
    }
)

# Templates that MUST carry a non-None effective ERP-SYNC contract application (R02).
_PROVENANCE_REQUIRED_TEMPLATES = frozenset(
    {
        "titan.material_amendment.v1",
        "hahitantsoa.contract_amendment.v1",
        "titan.delivery_note.v1",
        "hahitantsoa.delivery_note.v1",
        "shared.return_note.v1",
        "shared.preparation_sheet.v1",
        "hahitantsoa.preparation_sheet.v1",
        "titan.invoice.v1",
        "hahitantsoa.invoice.v1",
    }
)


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


def _document_family_for_template(template_key: str) -> str:
    family = _DOCUMENT_FAMILY_BY_TEMPLATE.get(template_key)
    if family is None:
        raise SignatureLifecycleError("signature_invalidation_invalid_scope")
    return family


def _templates_for_family(family: str) -> tuple[str, ...]:
    return tuple(k for k, v in _DOCUMENT_FAMILY_BY_TEMPLATE.items() if v == family)


def verify_signed_pdf_strict_bytes(
    original_bytes: bytes,
    signed_bytes: bytes,
    revision: OperationalRevision,
    binding: FinalizationBinding,
    *,
    trust_roots_pem: tuple[bytes, ...] | None = None,
    tenant_max_pdf_bytes: int | None = None,
) -> None:
    """Non-noop server-side PDF structural, digest, and optional PAdES verifier (R03)."""
    try:
        limit = resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
    except PDFLimitError:
        raise SignatureLifecycleError("signature_pdf_limit_invalid") from None

    for raw, expected_sha in (
        (original_bytes, revision.pdf_sha256),
        (signed_bytes, binding.final_sha256),
    ):
        if (
            type(raw) is not bytes
            or not 0 < len(raw) <= limit
            or not has_basic_pdf_envelope(raw)
            or b"obj" not in raw
            or b"endobj" not in raw
            or not compare_digest(sha256(raw).hexdigest(), expected_sha)
        ):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")

    if compare_digest(revision.pdf_sha256, binding.final_sha256) or original_bytes == signed_bytes:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")

    try:
        from pypdf import PdfReader
    except ImportError:
        PdfReader = None

    if PdfReader is not None:
        for raw in (original_bytes, signed_bytes):
            try:
                reader = PdfReader(io.BytesIO(raw), strict=False)
                if len(reader.pages) < 1:
                    raise SignatureLifecycleError("signature_pdf_readback_invalid")
            except SignatureLifecycleError:
                raise
            except Exception:
                raise SignatureLifecycleError("signature_pdf_readback_invalid") from None

    if trust_roots_pem is not None:
        pades = verify_pdf_pades_strict(
            signed_bytes,
            trust_roots_pem=trust_roots_pem,
            tenant_max_pdf_bytes=tenant_max_pdf_bytes,
        )
        if not pades.verified:
            raise SignatureLifecycleError("signature_pdf_pades_verification_failed")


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
    if effective is not None:
        return effective.pk
    # Amendments and return notes resolve provenance from the latest ContractRevisionApplication.
    if (
        getattr(document, "document_type", None) in _AMENDMENT_DOCUMENT_TYPES
        or getattr(document, "template_key", None) == "shared.return_note.v1"
    ):
        try:
            common = import_module("apps.documents.contract_amendment_common")
        except ImportError:
            raise SignatureLifecycleError("signature_erp_sync_provenance_unavailable") from None
        scope = (
            "titan"
            if getattr(document, "reservation_draft_id", None) is not None
            else "hahitantsoa"
        )
        try:
            latest = common.effective_amendment_receipt(scope=scope, draft=draft)
        except ValueError:
            return None
        return latest.pk if latest is not None else None
    return None


_DOCUMENT_INSTANCE_PROVENANCE_TEMPLATES = frozenset(
    {
        "titan.invoice.v1",
        "hahitantsoa.invoice.v1",
        "titan.delivery_note.v1",
        "hahitantsoa.delivery_note.v1",
        "shared.preparation_sheet.v1",
        "hahitantsoa.preparation_sheet.v1",
    }
)


def _assert_provenance_matches(
    *,
    template_key: str,
    effective_app_id: UUID | None,
    bound_app_id: UUID | None,
    document: object | None = None,
) -> None:
    """Strict provenance binding (R02): never tolerate `None` when an effective app exists."""
    if template_key in _PROVENANCE_REQUIRED_TEMPLATES and effective_app_id is None:
        raise SignatureLifecycleError("signature_revision_obsolete")
    if bound_app_id != effective_app_id:
        raise SignatureLifecycleError("signature_revision_obsolete")
    if document is not None and hasattr(document, "effective_contract_application_id"):
        doc_app_id = document.effective_contract_application_id
        if (
            template_key in _DOCUMENT_INSTANCE_PROVENANCE_TEMPLATES or doc_app_id is not None
        ) and doc_app_id != effective_app_id:
            raise SignatureLifecycleError("signature_revision_obsolete")


def _find_bound_proposal_for_document(
    *, draft: object, document: object, revision_number: int | None, using: str
):
    """Locate the exact persisted `ContractRevisionProposal` bound to `document.pk`."""
    import json

    try:
        doc_models = import_module("apps.documents.models")
        proposal_model = getattr(doc_models, "ContractRevisionProposal", None)
    except ImportError:
        return None
    if proposal_model is None:
        return None

    owner_filter = (
        {"reservation_draft_id": draft.pk, "hahitantsoa_event_draft__isnull": True}
        if getattr(document, "reservation_draft_id", None)
        else {"hahitantsoa_event_draft_id": draft.pk, "reservation_draft__isnull": True}
    )
    qs = proposal_model.objects.using(using).filter(**owner_filter)
    if revision_number is not None:
        qs = qs.filter(revision_number=revision_number)
    else:
        qs = qs.filter(revision_number__gt=1)
    doc_id_str = str(document.pk)
    for prop in qs.order_by("-revision_number", "-created_at"):
        try:
            payload = json.loads(bytes(prop.canonical_content).decode("utf-8"))
        except Exception:
            continue
        body = payload.get("content") if isinstance(payload.get("content"), dict) else payload
        identity = body.get("artifacts", {}).get("identity", {})
        if identity.get("document_id") == doc_id_str:
            return prop
    return None


def _default_erp_sync_amendment_service(
    *,
    draft: object,
    document: object,
    receipt: OperationalFinalizationReceipt,
    actor: object,
    using: str,
    amendment_context: Mapping[str, object] | None = None,
    signed_pdf_bytes: bytes | None = None,
    signature_provider: str = "",
    sealed_paper_scan: tuple[bytes, str] | None = None,
) -> None:
    """Invoke the REAL ERP-SYNC signed amendment application service (R01/LOT F, fail-closed)."""
    if receipt.activity == "titan":
        module_name = "apps.documents.contract_titan_amendment"
        approved_fn_name = "apply_titan_approved_amendment"
        verified_fn_name = "apply_titan_verified_amendment"
    elif receipt.activity == "hahitantsoa":
        module_name = "apps.documents.contract_hahitantsoa_amendment"
        approved_fn_name = "apply_hahitantsoa_approved_amendment"
        verified_fn_name = "apply_hahitantsoa_verified_amendment"
    else:
        raise SignatureLifecycleError("signature_operational_target_invalid")

    try:
        amendment_mod = import_module(module_name)
        apply_approved_fn = getattr(amendment_mod, approved_fn_name)
        apply_verified_fn = getattr(amendment_mod, verified_fn_name, None)
        doc_models = import_module("apps.documents.models")
        binding = import_module("apps.documents.contract_revision_binding")
        resolve_target = binding.get_bound_signature_target
        review_model = doc_models.ContractScanReview
    except ImportError, AttributeError:
        raise SignatureLifecycleError("signature_amendment_service_unavailable") from None

    # The ERP amendment services and signing target use the default ERP transaction.
    if using != "default":
        raise SignatureLifecycleError("signature_amendment_service_unavailable")

    ctx = amendment_context or {}
    proposal_id = ctx.get("proposal_id")
    if proposal_id is None:
        matched_proposal = _find_bound_proposal_for_document(
            draft=draft, document=document, revision_number=None, using=using
        )
        proposal_id = matched_proposal.pk if matched_proposal is not None else None
    if proposal_id is None:
        raise SignatureLifecycleError("signature_amendment_proposal_required")

    try:
        target = resolve_target(
            scope=receipt.activity, dossier_id=draft.pk, proposal_id=proposal_id, actor=actor
        )
    except ObjectDoesNotExist, ValueError:
        raise SignatureLifecycleError("signature_operational_target_invalid") from None
    if (
        target["revision"] <= 1
        or target["document_id"] != str(document.pk)
        or not compare_digest(target["unsigned_pdf_sha256"], receipt.original_pdf_sha256)
    ):
        raise SignatureLifecycleError("signature_operational_target_invalid")

    raw_op_id = ctx.get("operation_id") or receipt.outbox_event_id
    op_uuid = raw_op_id if isinstance(raw_op_id, UUID) else UUID(str(raw_op_id))

    reviewed_sha = (
        sealed_paper_scan[1] if sealed_paper_scan is not None else receipt.signed_pdf_sha256
    )
    reviews = review_model.objects.using(using).filter(
        proposal_id=proposal_id, approved=True, scan_sha256=reviewed_sha
    )
    explicit_review_id = ctx.get("review_id")
    if explicit_review_id is not None:
        reviews = reviews.filter(pk=explicit_review_id)
    review = reviews.order_by("-reviewed_at", "pk").first()
    if signature_provider == PAPER_SEALED_PROVIDER:
        # Preserve ERP-SYNC's independent approval of the *original* paper scan.
        # The derived PDF must have been verified by the server projection bridge.
        if (
            sealed_paper_scan is None
            or review is None
            or apply_verified_fn is None
            or type(signed_pdf_bytes) is not bytes
            or not compare_digest(sha256(signed_pdf_bytes).hexdigest(), receipt.signed_pdf_sha256)
            or reviews.count() != 1
            or op_uuid != receipt.outbox_event_id
        ):
            raise SignatureLifecycleError("signature_amendment_review_required")
        from apps.documents.contract_scan_review import resolve_approved_paper_scan

        try:
            reviewed_claims, reviewed_bytes = resolve_approved_paper_scan(
                scope=receipt.activity,
                dossier_id=draft.pk,
                proposal_id=proposal_id,
                review_id=review.pk,
                actor=actor,
            )
            if (
                reviewed_bytes != sealed_paper_scan[0]
                or reviewed_claims.get("signed_pdf_sha256") != reviewed_sha
            ):
                raise SignatureLifecycleError("signature_pdf_readback_invalid")
            apply_verified_fn(
                dossier_id=draft.pk,
                proposal_id=proposal_id,
                verified_claims={
                    **target,
                    "provider": PAPER_SEALED_PROVIDER,
                    "proof_id": str(receipt.outbox_event_id),
                    "signed_pdf_sha256": receipt.signed_pdf_sha256,
                },
                signed_pdf_bytes=signed_pdf_bytes,
                operation_id=op_uuid,
                actor=actor,
            )
        except SignatureLifecycleError:
            raise
        except ValueError, ObjectDoesNotExist:
            raise SignatureLifecycleError("signature_operational_target_invalid") from None
        return
    if review is not None:
        try:
            apply_approved_fn(
                dossier_id=draft.pk,
                proposal_id=proposal_id,
                review_id=review.pk,
                operation_id=op_uuid,
                actor=actor,
            )
        except ValueError, ObjectDoesNotExist:
            raise SignatureLifecycleError("signature_operational_target_invalid") from None
        return

    # Fail closed if caller explicitly requested a review_id that does not exist/match.
    if explicit_review_id is not None:
        raise SignatureLifecycleError("signature_amendment_review_required")

    # Verified TitanSign autonomous internal visual proof ONLY; paper-scan amendments MUST
    # satisfy the #1005 ERP-SYNC ContractScanReview contract above (zero silent bypass).
    if (
        apply_verified_fn is not None
        and type(signed_pdf_bytes) is bytes
        and signed_pdf_bytes
        and signature_provider == "titansign_native_visual"
        and compare_digest(sha256(signed_pdf_bytes).hexdigest(), receipt.signed_pdf_sha256)
    ):
        verified_claims = {
            **target,
            "provider": signature_provider,
            "proof_id": str(receipt.outbox_event_id),
            "signed_pdf_sha256": receipt.signed_pdf_sha256,
        }
        try:
            apply_verified_fn(
                dossier_id=draft.pk,
                proposal_id=proposal_id,
                verified_claims=verified_claims,
                signed_pdf_bytes=signed_pdf_bytes,
                operation_id=op_uuid,
                actor=actor,
            )
        except ValueError:
            raise SignatureLifecycleError("signature_operational_finalization_conflict") from None
        return

    raise SignatureLifecycleError("signature_amendment_review_required")


def _persisted_capabilities(actor: object) -> tuple[int, dict[str, bool]]:
    """Load fresh DB-persisted capabilities so deactivated/demoted actors fail closed (R02)."""
    from apps.identity.authorization import (
        capabilities_for_persisted_actor,
        is_authenticated_active_actor,
    )

    if not is_authenticated_active_actor(actor=actor):
        raise SignatureLifecycleError("signature_employee_access_denied")
    actor_pk = getattr(actor, "pk", None)
    if type(actor_pk) is not int or actor_pk <= 0:
        raise SignatureLifecycleError("signature_employee_access_denied")
    caps = capabilities_for_persisted_actor(actor=actor)
    if not any(caps.values()):
        raise SignatureLifecycleError("signature_employee_access_denied")
    return actor_pk, caps


def _require_authenticated_actor(actor: object) -> int:
    actor_pk, _ = _persisted_capabilities(actor)
    return actor_pk


def _require_dossier_write_actor(actor: object, *, document_type: str) -> int:
    actor_pk, caps = _persisted_capabilities(actor)
    if document_type in _LOGISTICS_DOCUMENT_TYPES:
        if not (caps.get("canOperateLogistics") or caps.get("canSensitiveWrite")):
            raise SignatureLifecycleError("signature_employee_access_denied")
    elif not caps.get("canSensitiveWrite"):
        raise SignatureLifecycleError("signature_employee_access_denied")
    return actor_pk


def _require_private_document_read_actor(actor: object, *, document_type: str | None = None) -> int:
    """Enforce real ERP private-document & object-level document-type access (R02)."""
    actor_pk, caps = _persisted_capabilities(actor)
    has_commercial_or_finance = bool(caps.get("canSensitiveWrite") or caps.get("canManageFinance"))
    has_logistics = bool(caps.get("canOperateLogistics"))
    if not (has_commercial_or_finance or has_logistics):
        raise SignatureLifecycleError("signature_employee_access_denied")
    # Logistics-only operators (storekeeper/delivery/logistics_manager) may read
    # delivery/return handovers, never confidential commercial contracts/amendments.
    if (
        document_type is not None
        and document_type not in _LOGISTICS_DOCUMENT_TYPES
        and not has_commercial_or_finance
    ):
        raise SignatureLifecycleError("signature_employee_access_denied")
    return actor_pk


def _require_paper_scan_reviewer_actor(actor: object) -> int:
    actor_pk, caps = _persisted_capabilities(actor)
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


def _load_operational_revision_with_bytes(
    *, schema: str, tenant_id: UUID, revision_id: UUID, using: str
) -> OperationalRevision:
    s = _validated_schema(schema)
    table = f'"{s}"."titansign_operational_revision"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT revision_id, tenant_id, activity, dossier_id, document_id,
                   event_id, template_key, application_id, pdf_sha256, pdf_bytes
            FROM {table}
            WHERE tenant_id = %s AND revision_id = %s
            """,
            [tenant_id, revision_id],
        )
        row = cursor.fetchone()
    if row is None:
        raise SignatureLifecycleError("signature_revision_scope_mismatch")
    rev_id, t_id, activity, dossier_id, doc_id, event_id, tpl_key, app_id, pdf_sha, raw = row
    pdf_bytes = bytes(raw) if isinstance(raw, memoryview) else raw
    if type(pdf_bytes) is not bytes or not compare_digest(sha256(pdf_bytes).hexdigest(), pdf_sha):
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    return OperationalRevision(
        target=OperationalTarget(
            tenant_id=t_id,
            activity=activity,
            dossier_id=dossier_id,
            document_id=doc_id,
            revision_id=rev_id,
            event_id=event_id,
        ),
        template_key=tpl_key,
        application_id=app_id,
        pdf_sha256=pdf_sha,
        pdf_bytes=pdf_bytes,
    )


def _load_dossier_family_revision_ids(
    *,
    schema: str,
    tenant_id: UUID,
    activity: str,
    dossier_id: UUID,
    family: str,
    using: str,
) -> frozenset[UUID]:
    """Return ONLY frozen revision IDs belonging to `(tenant, activity, dossier, family)` (R02)."""
    s = _validated_schema(schema)
    table = f'"{s}"."titansign_operational_revision"'
    templates = list(_templates_for_family(family))
    if not templates:
        return frozenset()
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT revision_id
            FROM {table}
            WHERE tenant_id = %s
              AND activity = %s
              AND dossier_id = %s
              AND template_key = ANY(%s)
            """,
            [tenant_id, activity, dossier_id, templates],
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


def _transition_request_to_completed(req, *, using: str) -> None:
    """Validate and apply canonical `RequestState` transitions through FINALIZING -> COMPLETED."""
    current = RequestState(req.state)
    if current is RequestState.READY:
        current = require_request_transition(current, RequestState.IN_PROGRESS)
    if current in (RequestState.IN_PROGRESS, RequestState.PARTIALLY_SIGNED):
        current = require_request_transition(current, RequestState.FINALIZING)
    final_state = require_request_transition(current, RequestState.COMPLETED)
    req.state = final_state.value
    req.save(using=using, update_fields=["state"])


def _mark_outbox_delivered_in_tx(*, schema: str, event_id: UUID, using: str) -> None:
    """Mark a staged `pending` outbox candidate `delivered` inside the active PG transaction."""
    s = _validated_schema(schema)
    table = f'"{s}"."titansign_finalization_outbox"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            UPDATE {table}
            SET state = 'delivered',
                attempts = attempts + 1,
                delivered_at = clock_timestamp()
            WHERE event_id = %s AND state = 'pending'
            """,
            [event_id],
        )
        if cursor.rowcount != 1:
            raise SignatureLifecycleError("signature_operational_finalization_conflict")


def project_erp_signed_document_atomic(
    *,
    schema: str,
    receipt: OperationalFinalizationReceipt,
    actor: object,
    resolve_provenance: Callable[..., UUID | None] | None = None,
    apply_amendment_service: Callable[..., None] | None = None,
    amendment_context: Mapping[str, object] | None = None,
    signed_by_client_name: str = "",
    signed_document_storage_path: str = "",
    signed_pdf_bytes: bytes | None = None,
    signature_provider: str = "",
    paper_pdf_store: PrivatePDFStore | None = None,
    using: str = "default",
) -> None:
    """Apply authoritative ERP-SYNC business services inside the caller's PostgreSQL transaction.

    Enforces F04 + R01 + R02:
    - Requires active PostgreSQL transaction on `using == "default"`.
    - Locks and verifies the durable `titansign_operational_projection_receipt`
      row and `DocumentInstance.pdf_content_checksum` + `template_key`.
    - Enforces exact provenance match (`receipt.application_id == effective_app_id`,
      refusing `None` whenever an effective application exists!).
    - Delegates to REAL ERP services:
      * Titan `material_contract` -> `mark_reservation_draft_contract_signed`
      * Hahitantsoa `contract` -> `mark_hahitantsoa_event_draft_contract_signed`
      * `amendment` -> real ERP-SYNC `apply_titan_approved_amendment` /
        `apply_hahitantsoa_approved_amendment` (or explicit bound service;
        fails closed if absent!)
      * Logistics handover -> `update_logistics_event_signature`
    - Records durable `AuditEvent` in the exact same transaction.
    """
    from apps.audit.models import AuditEvent

    db = connections[using]
    if using != "default" or db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    s = _validated_schema(schema)

    receipt_table = f'"{s}"."titansign_operational_projection_receipt"'
    with db.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT document_id, revision_id, request_id, original_pdf_sha256,
                   signed_pdf_sha256, manifest_sha256, template_key, application_id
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
        or rrow[6] != receipt.template_key
        or rrow[7] != receipt.application_id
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
    _require_dossier_write_actor(actor, document_type=doc.document_type)
    if doc.template_key != receipt.template_key:
        raise SignatureLifecycleError("signature_operational_finalization_conflict")
    if not isinstance(doc.pdf_content_checksum, str) or not compare_digest(
        doc.pdf_content_checksum, receipt.original_pdf_sha256
    ):
        raise SignatureLifecycleError("signature_operational_finalization_conflict")

    provenance_fn = resolve_provenance or _default_erp_sync_provenance_resolver
    effective_app_id = provenance_fn(draft=draft, document=doc, using=using)
    _assert_provenance_matches(
        template_key=doc.template_key,
        effective_app_id=effective_app_id,
        bound_app_id=receipt.application_id,
        document=doc,
    )

    sealed_paper_scan = None
    has_derived_paper = any(
        role.key_ref == "paper_scan_review_v1" and role.manifest_sha256 != receipt.signed_pdf_sha256
        for role in receipt.roles
    )
    if has_derived_paper or signature_provider == PAPER_SEALED_PROVIDER:
        if not has_derived_paper or signature_provider != PAPER_SEALED_PROVIDER:
            raise SignatureLifecycleError("signature_operational_finalization_conflict")
        # Local import avoids the runtime gateway -> adapter import cycle.
        from apps.signatures.erp_runtime_gateway import DjangoDefaultStoragePDFStore

        scan, scan_sha, path = verify_paper_projection(
            schema=s,
            receipt=receipt,
            signed_pdf_bytes=signed_pdf_bytes,
            store=paper_pdf_store
            if paper_pdf_store is not None
            else DjangoDefaultStoragePDFStore(),
            using=using,
        )
        if signed_document_storage_path != path:
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        sealed_paper_scan = (scan, scan_sha)
    if doc.document_type in _CONTRACT_DOCUMENT_TYPES:
        from apps.documents.models import PreconfirmationRevisionIssuance

        preconf_issuance = (
            PreconfirmationRevisionIssuance.objects.using(using)
            .select_related("proposal")
            .filter(issued_document_id=doc.pk)
            .first()
        )
        if preconf_issuance is not None:
            from apps.documents.preconfirmation_revision import apply_preconfirmation_revision

            if (
                type(signed_pdf_bytes) is not bytes
                or not signed_pdf_bytes
                or not compare_digest(
                    sha256(signed_pdf_bytes).hexdigest(), receipt.signed_pdf_sha256
                )
            ):
                raise SignatureLifecycleError("signature_operational_finalization_conflict")
            verified_claims = {
                "scope": receipt.activity,
                "dossier_id": str(draft.pk),
                "document_id": str(doc.pk),
                "unsigned_pdf_sha256": receipt.original_pdf_sha256,
                "provider": signature_provider or "titansign_native_visual",
                "proof_id": str(receipt.outbox_event_id),
                "signed_pdf_sha256": receipt.signed_pdf_sha256,
            }
            try:
                apply_preconfirmation_revision(
                    scope=receipt.activity,
                    dossier_id=draft.pk,
                    proposal_id=preconf_issuance.proposal_id,
                    operation_id=receipt.outbox_event_id,
                    verified_claims=verified_claims,
                    signed_pdf_bytes=signed_pdf_bytes,
                    actor=actor,
                    titansign_request_id=receipt.request_id,
                    titansign_outbox_event_id=receipt.outbox_event_id,
                )
            except ValueError:
                raise SignatureLifecycleError(
                    "signature_operational_finalization_conflict"
                ) from None
        elif draft.contract_revision_proposals.using(using).exists():
            from apps.documents.contract_initial_application import apply_initial_verified_contract
            from apps.documents.contract_revision_binding import get_bound_signature_target

            v1_proposal = _find_bound_proposal_for_document(
                draft=draft, document=doc, revision_number=1, using=using
            )
            if (
                v1_proposal is None
                or type(signed_pdf_bytes) is not bytes
                or not signed_pdf_bytes
                or not compare_digest(
                    sha256(signed_pdf_bytes).hexdigest(), receipt.signed_pdf_sha256
                )
            ):
                raise SignatureLifecycleError("signature_operational_finalization_conflict")
            try:
                target = get_bound_signature_target(
                    scope=receipt.activity,
                    dossier_id=draft.pk,
                    proposal_id=v1_proposal.pk,
                    actor=actor,
                )
            except ObjectDoesNotExist, ValueError:
                raise SignatureLifecycleError("signature_operational_target_invalid") from None
            verified_claims = {
                **target,
                "provider": signature_provider or "titansign_native_visual",
                "proof_id": str(receipt.outbox_event_id),
                "signed_pdf_sha256": receipt.signed_pdf_sha256,
            }
            try:
                apply_initial_verified_contract(
                    scope=receipt.activity,
                    dossier_id=draft.pk,
                    proposal_id=v1_proposal.pk,
                    verified_claims=verified_claims,
                    signed_pdf_bytes=signed_pdf_bytes,
                    operation_id=receipt.outbox_event_id,
                    actor=actor,
                )
            except ValueError:
                raise SignatureLifecycleError(
                    "signature_operational_finalization_conflict"
                ) from None
        elif receipt.activity == "titan":
            from apps.reservations.confirmation import mark_reservation_draft_contract_signed

            mark_reservation_draft_contract_signed(reservation_draft=draft, actor=actor)
        else:
            from apps.hahitantsoa.services import mark_hahitantsoa_event_draft_contract_signed

            mark_hahitantsoa_event_draft_contract_signed(event_draft=draft, actor=actor)
    elif doc.document_type in _AMENDMENT_DOCUMENT_TYPES:
        if sealed_paper_scan is not None and callable(apply_amendment_service):
            raise SignatureLifecycleError("signature_amendment_service_unavailable")
        if callable(apply_amendment_service):
            apply_amendment_service(
                draft=draft, document=doc, receipt=receipt, actor=actor, using=using
            )
        else:
            _default_erp_sync_amendment_service(
                draft=draft,
                document=doc,
                receipt=receipt,
                actor=actor,
                using=using,
                amendment_context=amendment_context,
                signed_pdf_bytes=signed_pdf_bytes,
                signature_provider=signature_provider,
                sealed_paper_scan=sealed_paper_scan,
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
            "application_id": str(receipt.application_id) if receipt.application_id else None,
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
        verify_signed_pdf: Callable[[bytes, bytes, OperationalRevision, FinalizationBinding], None]
        | None = None,
        auto_project_approved_scan: bool = True,
        apply_amendment_service: Callable[..., None] | None = None,
        resolve_amendment_context: Callable[..., Mapping[str, object] | None] | None = None,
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
        self._verify_signed_pdf = verify_signed_pdf or (
            lambda orig, signed, rev, bind: verify_signed_pdf_strict_bytes(
                orig, signed, rev, bind, trust_roots_pem=self._trust_roots_pem
            )
        )
        self._auto_project_approved_scan = auto_project_approved_scan
        self._apply_amendment_service = apply_amendment_service
        self._resolve_amendment_context = resolve_amendment_context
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
            if (
                canonical_rev.revision_id != revision_id
                or canonical_rev.event_id != event_id
                or canonical_rev.template_key != doc.template_key
            ):
                raise SignatureLifecycleError("signature_revision_scope_mismatch")

            effective_app_id = self._resolve_provenance(
                draft=draft, document=doc, using=self._using
            )
            _assert_provenance_matches(
                template_key=doc.template_key,
                effective_app_id=effective_app_id,
                bound_app_id=canonical_rev.application_id,
                document=doc,
            )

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

            effective_policies = self._policies
            if doc.valid_until is not None:
                key = (self._tenant_id, activity, policy_key)
                base_policy = self._policies.get(key)
                if base_policy is not None:
                    delta = doc.valid_until.astimezone(UTC) - timezone.now().astimezone(UTC)
                    # Leave a 1s margin so issue_erp_request's own clock read never overshoots.
                    remaining_seconds = int(delta.total_seconds()) - 1
                    if remaining_seconds < 1:
                        raise SignatureLifecycleError("signature_revision_obsolete")
                    if remaining_seconds < base_policy.ttl_seconds:
                        effective_policies = {
                            **self._policies,
                            key: replace(base_policy, ttl_seconds=remaining_seconds),
                        }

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
                policies=effective_policies,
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
        """Derive invalidation from the TRUE current revision & document family (R02)."""
        with transaction.atomic(using=self._using):
            draft = _lock_dossier_orm(activity=activity, dossier_id=dossier_id, using=self._using)
            try:
                current_rev = _load_canonical_revision_by_id(
                    schema=self._schema,
                    tenant_id=self._tenant_id,
                    revision_id=current_revision_id,
                    using=self._using,
                )
            except SignatureLifecycleError:
                raise SignatureLifecycleError("signature_invalidation_invalid_scope") from None

            if current_rev.activity != activity or current_rev.dossier_id != dossier_id:
                raise SignatureLifecycleError("signature_invalidation_invalid_scope")

            current_doc = _lock_document_orm(
                activity=activity,
                dossier_id=dossier_id,
                document_id=current_rev.document_id,
                using=self._using,
            )
            _require_dossier_write_actor(actor, document_type=current_doc.document_type)
            if (
                current_doc.template_key != current_rev.template_key
                or not isinstance(current_doc.pdf_content_checksum, str)
                or not compare_digest(current_doc.pdf_content_checksum, current_rev.pdf_sha256)
            ):
                raise SignatureLifecycleError("signature_invalidation_invalid_scope")

            now = timezone.now()
            if current_doc.valid_until is not None and current_doc.valid_until.astimezone(
                UTC
            ) <= now.astimezone(UTC):
                raise SignatureLifecycleError("signature_revision_obsolete")

            effective_app_id = self._resolve_provenance(
                draft=draft, document=current_doc, using=self._using
            )
            _assert_provenance_matches(
                template_key=current_doc.template_key,
                effective_app_id=effective_app_id,
                bound_app_id=current_rev.application_id,
                document=current_doc,
            )

            family = _document_family_for_template(current_rev.template_key)
            family_revs = _load_dossier_family_revision_ids(
                schema=self._schema,
                tenant_id=self._tenant_id,
                activity=activity,
                dossier_id=dossier_id,
                family=family,
                using=self._using,
            )
            if current_revision_id not in family_revs:
                raise SignatureLifecycleError("signature_invalidation_invalid_scope")

            if superseded_revision_ids:
                if any(
                    rid == current_revision_id or rid not in family_revs
                    for rid in superseded_revision_ids
                ):
                    raise SignatureLifecycleError("signature_invalidation_invalid_scope")
                scoped_superseded = superseded_revision_ids
            else:
                scoped_superseded = tuple(
                    sorted(rid for rid in family_revs if rid != current_revision_id)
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
        """Persist verified real PDF scan durably with provenance & crash resilience (F01/R02)."""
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
            # F03 canonical global lock order:
            # Draft -> DocumentInstance -> SignatureRequest -> [LogisticsEvent] -> PaperScan
            req_meta = (
                SignatureRequest.objects.using(self._using)
                .filter(pk=request_id, tenant_id=self._tenant_id)
                .values("revision_id")
                .first()
            )
            if req_meta is None:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            rev = _load_canonical_revision_by_id(
                schema=self._schema,
                tenant_id=self._tenant_id,
                revision_id=req_meta["revision_id"],
                using=self._using,
            )
            draft = _lock_dossier_orm(
                activity=rev.activity, dossier_id=rev.dossier_id, using=self._using
            )
            doc = _lock_document_orm(
                activity=rev.activity,
                dossier_id=rev.dossier_id,
                document_id=rev.document_id,
                using=self._using,
            )
            req = (
                SignatureRequest.objects.using(self._using)
                .select_for_update()
                .filter(pk=request_id, tenant_id=self._tenant_id)
                .first()
            )
            if req is None:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            now = timezone.now()
            if req.state not in _OPEN_UPLOAD_STATES or req.expires_at <= now:
                raise SignatureLifecycleError("signature_request_not_open")
            if doc.document_type in _FORBIDDEN_SIGNATURE_TYPES:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            actor_pk = _require_dossier_write_actor(actor, document_type=doc.document_type)

            # R02: Strict current-document, expiry, original-PDF, and provenance checks on upload
            if doc.valid_until is not None and doc.valid_until.astimezone(UTC) <= now.astimezone(
                UTC
            ):
                raise SignatureLifecycleError("signature_revision_obsolete")
            if not isinstance(doc.pdf_content_checksum, str) or not compare_digest(
                doc.pdf_content_checksum, rev.pdf_sha256
            ):
                raise SignatureLifecycleError("signature_revision_obsolete")
            if compare_digest(scan_sha256, doc.pdf_content_checksum):
                raise SignatureLifecycleError("signature_pdf_readback_invalid")
            effective_app_id = self._resolve_provenance(
                draft=draft, document=doc, using=self._using
            )
            _assert_provenance_matches(
                template_key=doc.template_key,
                effective_app_id=effective_app_id,
                bound_app_id=rev.application_id,
                document=doc,
            )
            if doc.document_type in _LOGISTICS_DOCUMENT_TYPES:
                if draft.status != "confirmed" or rev.event_id is None:
                    raise SignatureLifecycleError("signature_operational_target_invalid")
                event = _lock_logistics_handover_event_orm(
                    activity=rev.activity,
                    dossier_id=rev.dossier_id,
                    document_id=rev.document_id,
                    document_type=doc.document_type,
                    event_id=rev.event_id,
                    using=self._using,
                )
                if event.signature_received is not False or event.signature_status != "pending":
                    raise SignatureLifecycleError("signature_operational_target_invalid")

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
                # Crash resilience between immutable private storage and PG transaction:
                # - Storage write failure rolls back the PG transaction cleanly.
                # - If a prior attempt wrote this content-addressed blob and then
                #   rolled back PG, verify exact byte & SHA-256 identity before resuming.
                try:
                    self._pdf_store.write_immutable(record.storage_path, pdf_bytes)
                except FileExistsError:
                    try:
                        existing = self._pdf_store.read_bytes(record.storage_path)
                    except Exception:
                        raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
                    if (
                        type(existing) is not bytes
                        or len(existing) != scan_size_bytes
                        or not compare_digest(sha256(existing).hexdigest(), scan_sha256)
                    ):
                        raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
                except SignatureLifecycleError:
                    raise
                except Exception:
                    raise SignatureLifecycleError("signature_pdf_storage_unavailable") from None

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
        """Atomically review a paper scan AND run finalization -> outbox -> projection (R01/R02)."""
        from apps.audit.models import AuditEvent
        from apps.signatures.models import SignatureParticipant, SignatureRequest

        reviewer_pk = _require_paper_scan_reviewer_actor(actor)
        with transaction.atomic(using=self._using):
            # F03 canonical global lock order (eliminates both AB-BA deadlock cycles):
            # Draft -> DocumentInstance -> SignatureRequest -> [LogisticsEvent] -> PaperScan
            req_meta = (
                SignatureRequest.objects.using(self._using)
                .filter(pk=request_id, tenant_id=self._tenant_id)
                .values("revision_id")
                .first()
            )
            if req_meta is None:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            rev = _load_canonical_revision_by_id(
                schema=self._schema,
                tenant_id=self._tenant_id,
                revision_id=req_meta["revision_id"],
                using=self._using,
            )
            draft = _lock_dossier_orm(
                activity=rev.activity,
                dossier_id=rev.dossier_id,
                using=self._using,
            )
            doc = _lock_document_orm(
                activity=rev.activity,
                dossier_id=rev.dossier_id,
                document_id=rev.document_id,
                using=self._using,
            )
            req = (
                SignatureRequest.objects.using(self._using)
                .select_for_update()
                .filter(pk=request_id, tenant_id=self._tenant_id)
                .first()
            )
            if req is None:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            locked_scan = lock_paper_scan_submission_pg(
                schema=self._schema,
                tenant_id=self._tenant_id,
                request_id=request_id,
                scan_id=scan_id,
                using=self._using,
            )
            if locked_scan.review_status != "pending_review":
                raise SignatureLifecycleError("signature_paper_scan_already_reviewed")
            if req.revision_id != locked_scan.revision_id:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            now = timezone.now()
            if req.state not in _OPEN_UPLOAD_STATES or req.expires_at <= now:
                raise SignatureLifecycleError("signature_request_not_open")
            if (
                rev.activity != locked_scan.activity
                or rev.dossier_id != locked_scan.dossier_id
                or rev.document_id != locked_scan.document_id
            ):
                raise SignatureLifecycleError("signature_revision_scope_mismatch")
            if doc.document_type in _FORBIDDEN_SIGNATURE_TYPES:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            if doc.valid_until is not None and doc.valid_until.astimezone(UTC) <= now.astimezone(
                UTC
            ):
                raise SignatureLifecycleError("signature_revision_obsolete")
            if not isinstance(doc.pdf_content_checksum, str) or not compare_digest(
                doc.pdf_content_checksum, rev.pdf_sha256
            ):
                raise SignatureLifecycleError("signature_revision_obsolete")

            # R02: Strict ERP-SYNC provenance re-check at review time
            effective_app_id = self._resolve_provenance(
                draft=draft, document=doc, using=self._using
            )
            _assert_provenance_matches(
                template_key=doc.template_key,
                effective_app_id=effective_app_id,
                bound_app_id=rev.application_id,
                document=doc,
            )

            if doc.document_type in _LOGISTICS_DOCUMENT_TYPES:
                if draft.status != "confirmed" or rev.event_id is None:
                    raise SignatureLifecycleError("signature_operational_target_invalid")
                event = _lock_logistics_handover_event_orm(
                    activity=rev.activity,
                    dossier_id=rev.dossier_id,
                    document_id=rev.document_id,
                    document_type=doc.document_type,
                    event_id=rev.event_id,
                    using=self._using,
                )
                if event.signature_received is not False or event.signature_status != "pending":
                    raise SignatureLifecycleError("signature_operational_target_invalid")

            # Re-read real private file from storage and verify size, PDF envelope, & non-original
            try:
                raw = self._pdf_store.read_bytes(locked_scan.storage_path)
            except Exception:
                raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
            if (
                type(raw) is not bytes
                or len(raw) != locked_scan.scan_size_bytes
                or not has_basic_pdf_envelope(raw)
            ):
                raise SignatureLifecycleError("signature_pdf_readback_invalid")
            observed_sha = sha256(raw).hexdigest()
            if compare_digest(observed_sha, doc.pdf_content_checksum):
                raise SignatureLifecycleError("signature_pdf_readback_invalid")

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

            projection_status_value = ProjectionStatus.UNPROJECTED.value
            outbox_event_id_str: str | None = None
            manifest_sha_str: str | None = None

            artifact = None
            if finalized.review_status == "approved":
                participants = tuple(
                    SignatureParticipant.objects.using(self._using)
                    .filter(request=req)
                    .order_by("position")
                )
                if not participants:
                    raise SignatureLifecycleError("signature_operational_finalization_invalid")

                artifact = prepare_reviewed_paper_artifact(
                    tenant_id=self._tenant_id,
                    request_id=req.pk,
                    revision_id=rev.revision_id,
                    finalized=finalized,
                    raw=raw,
                    store=self._pdf_store,
                    using=self._using,
                )
                binding = build_paper_finalization_binding(
                    tenant_id=self._tenant_id,
                    request_id=req.pk,
                    revision_id=rev.revision_id,
                    original_sha256=rev.pdf_sha256,
                    policy_sha256=req.policy_sha256,
                    review_id=finalized.review_id,
                    scan_sha256=finalized.scan_sha256,
                    final_sha256=artifact.digest,
                    participants=tuple((p.pk, p.role) for p in participants),
                )
                manifest_sha = finalization_manifest(binding)
                outbox_event_id = paper_review_outbox_event_id(
                    tenant_id=self._tenant_id, request_id=req.pk, review_id=finalized.review_id
                )
                candidate = OutboxCandidate(
                    event_id=outbox_event_id,
                    tenant_id=self._tenant_id,
                    request_id=req.pk,
                    revision_id=rev.revision_id,
                    original_sha256=rev.pdf_sha256,
                    final_sha256=artifact.digest,
                    manifest_sha256=manifest_sha,
                )
                stage_outbox_candidate(candidate, schema=self._schema, using=self._using)
                _transition_request_to_completed(req, using=self._using)

                op_revision = _load_operational_revision_with_bytes(
                    schema=self._schema,
                    tenant_id=self._tenant_id,
                    revision_id=rev.revision_id,
                    using=self._using,
                )
                apply_cb = None
                if self._auto_project_approved_scan:
                    amend_ctx = (
                        self._resolve_amendment_context(draft, doc, finalized, self._using)
                        if callable(self._resolve_amendment_context)
                        else None
                    )

                    def _apply_projection(
                        proj_receipt: OperationalFinalizationReceipt, alias: str
                    ) -> None:
                        project_erp_signed_document_atomic(
                            schema=self._schema,
                            receipt=proj_receipt,
                            actor=actor,
                            resolve_provenance=self._resolve_provenance,
                            apply_amendment_service=self._apply_amendment_service,
                            amendment_context=amend_ctx,
                            signed_document_storage_path=artifact.path,
                            signed_pdf_bytes=artifact.raw,
                            paper_pdf_store=self._pdf_store,
                            signature_provider=(
                                PAPER_SEALED_PROVIDER
                                if artifact.seal_metadata
                                else "titansign_paper_scan_review"
                            ),
                            using=alias,
                        )
                        _mark_outbox_delivered_in_tx(
                            schema=self._schema,
                            event_id=candidate.event_id,
                            using=alias,
                        )

                    apply_cb = _apply_projection

                proj_rec = consume_operational_outbox_projection_pg(
                    schema=self._schema,
                    revision=op_revision,
                    binding=binding,
                    candidate=candidate,
                    signed_pdf_bytes=artifact.raw,
                    verify_signed_pdf=self._verify_signed_pdf,
                    apply_erp_projection=apply_cb,
                    using=self._using,
                )
                projection_status_value = proj_rec.projection_status.value
                outbox_event_id_str = str(candidate.event_id)
                manifest_sha_str = manifest_sha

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
                    "signature_mode": (
                        "paper_scan_pades_b_b"
                        if artifact is not None and artifact.seal_metadata
                        else "paper_scan_review"
                    ),
                    "pades_seal": (artifact.seal_metadata if artifact is not None else None),
                    "signed_pdf_sha256": (artifact.digest if artifact is not None else None),
                    "decision": finalized.review_status,
                    "note": finalized.review_note,
                    "uploader_actor_id": str(finalized.uploader_actor_id),
                    "outbox_event_id": outbox_event_id_str,
                    "manifest_sha256": manifest_sha_str,
                    "projection_status": projection_status_value,
                },
            )
            return PaperScanReviewDTO(
                request_id=request_id,
                review_id=finalized.review_id,
                decision=finalized.review_status,
                projection_status=projection_status_value,
            )

    def dossier_history(
        self, *, actor: object, activity: str, dossier_id: UUID
    ) -> list[dict[str, object]]:
        """Read chronological evidence history with object-level document-type RBAC (F05)."""
        _, caps = _persisted_capabilities(actor)
        _require_private_document_read_actor(actor)
        has_commercial_or_finance = bool(
            caps.get("canSensitiveWrite") or caps.get("canManageFinance")
        )
        with transaction.atomic(using=self._using):
            _lock_dossier_orm(activity=activity, dossier_id=dossier_id, using=self._using)
        entries = load_dossier_evidence_history(
            schema=self._schema,
            tenant_id=self._tenant_id,
            activity=activity,
            dossier_id=dossier_id,
            using=self._using,
        )
        if not has_commercial_or_finance:
            logistics_templates = frozenset(
                k
                for k, fam in _DOCUMENT_FAMILY_BY_TEMPLATE.items()
                if fam in _LOGISTICS_DOCUMENT_TYPES
            )
            entries = [e for e in entries if e.template_key in logistics_templates]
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
        """Verify original & signed PDFs against immutable PostgreSQL receipt hashes (F05/R02)."""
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
            doc = _lock_document_orm(
                activity=immutable.activity,
                dossier_id=immutable.dossier_id,
                document_id=immutable.document_id,
                using=self._using,
            )
            _require_private_document_read_actor(actor, document_type=doc.document_type)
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
        """Download private PDF ONLY after object-level RBAC & immutable hash check (F05/R02)."""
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
            doc = _lock_document_orm(
                activity=immutable.activity,
                dossier_id=immutable.dossier_id,
                document_id=immutable.document_id,
                using=self._using,
            )
            _require_private_document_read_actor(actor, document_type=doc.document_type)
        orig_path, signed_path = self._resolve_pdf_storage_paths(request_id)
        path = orig_path if kind == "original" else signed_path
        expected_sha = (
            immutable.original_pdf_sha256 if kind == "original" else immutable.signed_pdf_sha256
        )
        raw = self._pdf_store.read_bytes(path)
        digest = sha256(raw).hexdigest()
        if not compare_digest(digest, expected_sha) or not has_basic_pdf_envelope(raw):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        return AuthorizedPDFDownloadDTO(
            pdf_bytes=raw,
            sha256_hex=digest,
            filename=f"titansign-{kind}-{str(request_id)[:8]}.pdf",
        )
