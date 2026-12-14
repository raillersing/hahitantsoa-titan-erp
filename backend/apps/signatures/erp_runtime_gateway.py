"""Live Django ERP runtime gateways for TitanSign (LOT D + LOT E).

Wires the real `DjangoCommercialSignatureGateway`, Django `default_storage`
private PDF store, real ERP-SYNC provenance & amendment services, and real
employee visual capture staging under `/api/v1/signatures/`.

All operations remain fail-closed when `settings.TITANSIGN_ENABLED` is `False`
(the default), never call live external KMS/SMTP/SaaS providers, and preserve
every existing ERP workflow untouched when disabled.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import re
from contextlib import contextmanager
from datetime import UTC
from hashlib import sha256
from types import MappingProxyType
from uuid import UUID, uuid4

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import DatabaseError, connections, transaction
from django.utils import timezone

from apps.signatures.api_views import (
    AuthorizedPDFDownloadDTO,
    IssuedRequestDTO,
    PaperScanReviewDTO,
    UploadedPaperScanDTO,
    VerifiedPDFMetadataDTO,
)
from apps.signatures.challenge import ChallengeScope
from apps.signatures.consent import ConsentAcceptance
from apps.signatures.employee_authorization import require_employee_operator
from apps.signatures.employee_capture_http import CaptureChallengeResponse
from apps.signatures.erp_sync_adapter import (
    DjangoCommercialSignatureGateway,
    _default_erp_sync_provenance_resolver,
    _lock_document_orm,
    _lock_dossier_orm,
    _persisted_capabilities,
    _require_dossier_write_actor,
    _require_private_document_read_actor,
    _validated_schema,
    _verify_stored_document_pdf,
)
from apps.signatures.fields import SignatureField
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule
from apps.signatures.request_issuance import ParticipantIdentity
from apps.signatures.session_issuance import issue_native_session

_SAFE_REL_PATH = re.compile(r"^[A-Za-z0-9._/-]{1,512}$")
_SIGNABLE_DOCUMENT_TYPES = (
    "contract",
    "material_contract",
    "amendment",
    "delivery_note",
    "return_note",
)
_CONSENT_TEXT_V1 = (
    "Je confirme la vérification visuelle interne Ergon de ce document commercial "
    "et la conservation de cette preuve de capture dans le coffre TitanSign."
)
_CONSENT_TEXT_SHA256 = sha256(_CONSENT_TEXT_V1.encode("utf-8")).hexdigest()

APPROVED_TEMPLATE_POLICIES: MappingProxyType[str, str] = MappingProxyType(
    {
        "titan.material_contract.v1": "erp_titan_material_contract_v1",
        "hahitantsoa.contract.v1": "erp_hahitantsoa_contract_v1",
        "titan.material_amendment.v1": "erp_titan_material_amendment_v1",
        "hahitantsoa.contract_amendment.v1": "erp_hahitantsoa_contract_amendment_v1",
        "titan.delivery_note.v1": "erp_titan_delivery_note_v1",
        "hahitantsoa.delivery_note.v1": "erp_hahitantsoa_delivery_note_v1",
        "shared.return_note.v1": "erp_shared_return_note_v1",
    }
)


def _runtime_schema() -> str:
    return _validated_schema(getattr(settings, "TITANSIGN_SCHEMA", ""))


def _runtime_tenant_id() -> UUID:
    raw = getattr(settings, "TITANSIGN_SINGLE_TENANT_ID", "")
    try:
        parsed = UUID(raw) if isinstance(raw, str) else raw
    except ValueError:
        raise SignatureLifecycleError("signature_erp_sync_provenance_unavailable") from None
    if not isinstance(parsed, UUID) or not parsed.int:
        raise SignatureLifecycleError("signature_erp_sync_provenance_unavailable")
    return parsed


@contextmanager
def _titansign_search_path(*, schema: str, using: str = "default"):
    """Scope PostgreSQL `search_path` to `"<schema>", public` inside the active transaction."""
    s = _validated_schema(schema)
    db = connections[using]
    if db.vendor != "postgresql":
        raise SignatureLifecycleError("signature_erp_sync_provenance_unavailable")
    with transaction.atomic(using=using):
        with db.cursor() as cursor:
            cursor.execute("SHOW search_path")
            previous_path = cursor.fetchone()[0]
            cursor.execute(f'SET LOCAL search_path TO "{s}", public')
        # If the body fails, PostgreSQL restores the setting with the savepoint.
        yield
        if not db.needs_rollback:
            with db.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_catalog.set_config('search_path', %s, true)", [previous_path]
                )


def _validate_private_storage_path(storage_path: str) -> str:
    if (
        not isinstance(storage_path, str)
        or not _SAFE_REL_PATH.fullmatch(storage_path)
        or storage_path.startswith("/")
        or ".." in storage_path.split("/")
    ):
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    return storage_path


class DjangoDefaultStoragePDFStore:
    """Private immutable PDF store backed by Django `default_storage` (`MEDIA_ROOT`)."""

    def read_bytes(self, storage_path: str) -> bytes:
        clean = _validate_private_storage_path(storage_path)
        if not default_storage.exists(clean):
            raise FileNotFoundError(clean)
        with default_storage.open(clean, "rb") as handle:
            data = handle.read()
        if type(data) is not bytes or not data:
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        return data

    def write_immutable(self, storage_path: str, pdf_bytes: bytes) -> None:
        clean = _validate_private_storage_path(storage_path)
        if default_storage.exists(clean):
            raise FileExistsError(clean)
        default_storage.save(clean, ContentFile(pdf_bytes))


def build_default_erp_policies(
    tenant_id: UUID,
) -> dict[tuple[UUID, str, str], SignaturePolicySnapshot]:
    """Build deterministic server-owned policy snapshots for all 7 signable ERP templates."""
    policies: dict[tuple[UUID, str, str], SignaturePolicySnapshot] = {}
    allowed_methods = frozenset({"native", "paper_scan"})
    for template_key, policy_key in APPROVED_TEMPLATE_POLICIES.items():
        activity = (
            "titan"
            if template_key.startswith("titan.")
            else "hahitantsoa"
            if template_key.startswith("hahitantsoa.")
            else None
        )
        activities = (activity,) if activity is not None else ("titan", "hahitantsoa")
        snapshot = SignaturePolicySnapshot(
            policy_key=policy_key,
            version=1,
            consent_version="v1",
            ttl_seconds=7 * 24 * 3600,
            ordered_roles=(
                SignatureRoleRule(role="operator", allowed_methods=allowed_methods),
                SignatureRoleRule(role="client", allowed_methods=allowed_methods),
            ),
            fields=(
                SignatureField(
                    page_number=1,
                    x=80_000,
                    y=760_000,
                    width=360_000,
                    height=120_000,
                    role="operator",
                ),
                SignatureField(
                    page_number=1,
                    x=540_000,
                    y=760_000,
                    width=360_000,
                    height=120_000,
                    role="client",
                ),
            ),
        )
        for act in activities:
            policies[(tenant_id, act, policy_key)] = snapshot
    return policies


def read_pdf_page_count_pypdf(pdf_bytes: bytes) -> int:
    """Read real PDF page count using `pypdf` (zero silent fallback)."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes), strict=False)
        count = len(reader.pages)
    except Exception:
        raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
    if count < 1:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    return count


def _resolve_erp_participants(
    draft: object, document: object, using: str, *, actor_pk: int
) -> tuple[ParticipantIdentity, ...]:
    customer_id = getattr(draft, "customer_id", None)
    client_ref = (
        f"customer-{customer_id}" if customer_id else f"dossier-{getattr(draft, 'pk', 'unknown')}"
    )
    return (
        ParticipantIdentity(role="operator", signer_ref=f"employee-{actor_pk}"),
        ParticipantIdentity(role="client", signer_ref=client_ref),
    )


def _resolve_erp_amendment_context(
    draft: object, document: object, finalized_scan: object, using: str
) -> dict[str, object] | None:
    """Resolve real `ContractRevisionProposal` & matching `ContractScanReview` for amendments."""
    if getattr(document, "document_type", None) != "amendment":
        return None
    from apps.documents.models import ContractRevisionProposal, ContractScanReview

    proposals = list(
        ContractRevisionProposal.objects.using(using)
        .filter(
            reservation_draft_id=draft.pk
            if getattr(document, "reservation_draft_id", None)
            else None,
            hahitantsoa_event_draft_id=draft.pk
            if getattr(document, "hahitantsoa_event_draft_id", None)
            else None,
            revision_number__gt=1,
        )
        .order_by("-revision_number", "-created_at")
    )
    doc_id_str = str(document.pk)
    matched_proposal = None
    for prop in proposals:
        try:
            payload = json.loads(bytes(prop.canonical_content).decode("utf-8"))
        except Exception:
            continue
        identity = payload.get("artifacts", {}).get("identity", {})
        if identity.get("document_id") == doc_id_str:
            matched_proposal = prop
            break
    if matched_proposal is None:
        return None
    review = (
        ContractScanReview.objects.using(using)
        .filter(
            proposal=matched_proposal,
            approved=True,
            scan_sha256=finalized_scan.scan_sha256,
        )
        .order_by("-reviewed_at", "pk")
        .first()
    )
    return {
        "proposal_id": matched_proposal.pk,
        "review_id": review.pk if review is not None else None,
    }


def _resolve_erp_pdf_storage_paths(
    *, schema: str, tenant_id: UUID, request_id: UUID, using: str
) -> tuple[str, str]:
    """Resolve original `DocumentInstance.pdf_storage_path` and signed paper-scan `storage_path`."""
    from apps.documents.models import DocumentInstance

    s = _validated_schema(schema)
    receipt_table = f'"{s}"."titansign_operational_projection_receipt"'
    scan_table = f'"{s}"."titansign_paper_scan_submission"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT document_id, signed_pdf_sha256
            FROM {receipt_table}
            WHERE tenant_id = %s AND request_id = %s
            ORDER BY created_at DESC
            LIMIT 1
            """,
            [tenant_id, request_id],
        )
        rrow = cursor.fetchone()
        if rrow is None:
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
        document_id, signed_sha = rrow
        cursor.execute(
            f"""
            SELECT storage_path
            FROM {scan_table}
            WHERE tenant_id = %s AND request_id = %s AND scan_sha256 = %s
            ORDER BY created_at DESC
            LIMIT 1
            """,
            [tenant_id, request_id, signed_sha],
        )
        srow = cursor.fetchone()
    if srow is None:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    doc = DocumentInstance.objects.using(using).filter(pk=document_id).first()
    if doc is None or not doc.pdf_storage_path:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    return doc.pdf_storage_path, srow[0]


def ensure_operational_revision_for_document(
    *,
    schema: str,
    tenant_id: UUID,
    activity: str,
    draft: object,
    document: object,
    event_id: UUID | None = None,
    pdf_store: DjangoDefaultStoragePDFStore | None = None,
    using: str = "default",
) -> UUID:
    """Idempotently freeze or fetch `titansign_operational_revision.revision_id` for a document."""
    s = _validated_schema(schema)
    store = pdf_store or DjangoDefaultStoragePDFStore()
    pdf_bytes = _verify_stored_document_pdf(document=document, pdf_store=store)
    effective_app_id = _default_erp_sync_provenance_resolver(
        draft=draft, document=document, using=using
    )
    table = f'"{s}"."titansign_operational_revision"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT revision_id
            FROM {table}
            WHERE tenant_id = %s AND document_id = %s AND pdf_sha256 = %s
            """,
            [tenant_id, document.pk, document.pdf_content_checksum],
        )
        existing = cursor.fetchone()
        if existing is not None:
            return existing[0]
        revision_id = uuid4()
        cursor.execute(
            f"""
            INSERT INTO {table} (
                revision_id, tenant_id, activity, dossier_id, document_id,
                event_id, template_key, application_id, pdf_sha256, pdf_size, pdf_bytes
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, document_id, pdf_sha256) DO NOTHING
            """,
            [
                revision_id,
                tenant_id,
                activity,
                draft.pk,
                document.pk,
                event_id,
                document.template_key,
                effective_app_id,
                document.pdf_content_checksum,
                len(pdf_bytes),
                pdf_bytes,
            ],
        )
        cursor.execute(
            f"""
            SELECT revision_id
            FROM {table}
            WHERE tenant_id = %s AND document_id = %s AND pdf_sha256 = %s
            """,
            [tenant_id, document.pk, document.pdf_content_checksum],
        )
        row = cursor.fetchone()
    if row is None:
        raise SignatureLifecycleError("signature_operational_revision_invalid")
    return row[0]


class _LocalDerivedEvidenceKeyProvider:
    """Local deterministic software wrapping key provider (zero external KMS call)."""

    def __init__(self, *, secret_seed: str, key_ref: str = "ergon_local_v1") -> None:
        self._seed = secret_seed.encode("utf-8")
        self._key_ref = key_ref

    def _derive(self, tenant_id: str, key_ref: str) -> bytes:
        return hmac.new(
            self._seed,
            f"titansign-local-kek-v1:{tenant_id}:{key_ref}".encode(),
            hashlib.sha256,
        ).digest()

    def active_key(self, tenant_id: str):
        from apps.signatures.evidence_keys import KeyState, ScopedWrappingKey

        return ScopedWrappingKey(
            tenant_id=tenant_id,
            key_ref=self._key_ref,
            state=KeyState.ACTIVE,
            material=self._derive(tenant_id, self._key_ref),
        )

    def historical_key(self, tenant_id: str, key_ref: str):
        from apps.signatures.evidence_keys import KeyState, ScopedWrappingKey

        return ScopedWrappingKey(
            tenant_id=tenant_id,
            key_ref=key_ref,
            state=KeyState.ACTIVE if key_ref == self._key_ref else KeyState.DECRYPT_ONLY,
            material=self._derive(tenant_id, key_ref),
        )


class LazyERPCommercialSignatureGateway:
    """Lazy runtime `CommercialSignatureGateway` bound to real ERP ORM & private storage."""

    def __init__(self, *, using: str = "default") -> None:
        self._using = using
        self._pdf_store = DjangoDefaultStoragePDFStore()

    def _build_gateway(
        self, *, actor_pk: int | None = None
    ) -> tuple[str, UUID, DjangoCommercialSignatureGateway]:
        schema = _runtime_schema()
        tenant_id = _runtime_tenant_id()
        policies = build_default_erp_policies(tenant_id)
        gw = DjangoCommercialSignatureGateway(
            schema=schema,
            tenant_id=tenant_id,
            pdf_store=self._pdf_store,
            policies=policies,
            approved_template_policies=APPROVED_TEMPLATE_POLICIES,
            resolve_participants=lambda draft, doc, alias: _resolve_erp_participants(
                draft, doc, alias, actor_pk=actor_pk or 0
            ),
            read_page_count=read_pdf_page_count_pypdf,
            resolve_pdf_storage_paths=lambda req_id: _resolve_erp_pdf_storage_paths(
                schema=schema, tenant_id=tenant_id, request_id=req_id, using=self._using
            ),
            resolve_amendment_context=_resolve_erp_amendment_context,
            using=self._using,
        )
        return schema, tenant_id, gw

    def dossier_context(
        self, *, actor: object, activity: str, dossier_id: UUID
    ) -> dict[str, object]:
        """Read-only server signature context with object-level RBAC (zero locks/writes)."""
        from apps.documents.models import DocumentInstance
        from apps.hahitantsoa.models import HahitantsoaEventDraft
        from apps.logistics.models import LogisticsEvent
        from apps.reservations.models import ReservationDraft
        from apps.signatures.erp_sync_bridge import load_dossier_evidence_history
        from apps.signatures.models import SignatureParticipant, SignatureRequest

        actor_pk, caps = _persisted_capabilities(actor)
        _require_private_document_read_actor(actor)
        has_commercial_or_finance = bool(
            caps.get("canSensitiveWrite") or caps.get("canManageFinance")
        )
        allowed_doc_types = (
            _SIGNABLE_DOCUMENT_TYPES
            if has_commercial_or_finance
            else ("delivery_note", "return_note")
        )
        schema = _runtime_schema()
        tenant_id = _runtime_tenant_id()
        try:
            with transaction.atomic(using=self._using):
                with _titansign_search_path(schema=schema, using=self._using):
                    model = ReservationDraft if activity == "titan" else HahitantsoaEventDraft
                    if (
                        not model.objects.using(self._using)
                        .filter(pk=dossier_id, is_deleted=False)
                        .exists()
                    ):
                        raise SignatureLifecycleError("signature_operational_target_invalid")
                    owner_filter = (
                        {
                            "reservation_draft_id": dossier_id,
                            "hahitantsoa_event_draft__isnull": True,
                        }
                        if activity == "titan"
                        else {
                            "hahitantsoa_event_draft_id": dossier_id,
                            "reservation_draft__isnull": True,
                        }
                    )
                    docs = list(
                        DocumentInstance.objects.using(self._using)
                        .filter(
                            **owner_filter,
                            voided_at__isnull=True,
                            status__in=("generated", "issued"),
                            document_type__in=allowed_doc_types,
                        )
                        .order_by("-created_at", "-id")
                    )
                    selected_doc = None
                    for candidate_doc in docs:
                        if (
                            candidate_doc.template_key in APPROVED_TEMPLATE_POLICIES
                            and candidate_doc.pdf_storage_path
                            and candidate_doc.pdf_content_checksum
                        ):
                            selected_doc = candidate_doc
                            break

                    event_id: UUID | None = None
                    revision_id: UUID | None = None
                    active_request_payload: dict[str, object] | None = None
                    participants_payload: list[dict[str, object]] = []
                    pending_scan_payload: dict[str, object] | None = None

                    if selected_doc is not None:
                        if selected_doc.document_type in ("delivery_note", "return_note"):
                            ev = (
                                LogisticsEvent.objects.using(self._using)
                                .filter(document_instance_id=selected_doc.pk)
                                .order_by("-created_at")
                                .first()
                            )
                            event_id = ev.pk if ev is not None else None
                        rev_table = f'"{schema}"."titansign_operational_revision"'
                        with connections[self._using].cursor() as cursor:
                            cursor.execute(
                                f"""
                                SELECT revision_id
                                FROM {rev_table}
                                WHERE tenant_id = %s AND document_id = %s AND pdf_sha256 = %s
                                """,
                                [tenant_id, selected_doc.pk, selected_doc.pdf_content_checksum],
                            )
                            rev_row = cursor.fetchone()
                        if rev_row is not None:
                            revision_id = rev_row[0]
                            req = (
                                SignatureRequest.objects.using(self._using)
                                .filter(tenant_id=tenant_id, revision_id=revision_id)
                                .order_by("-created_at")
                                .first()
                            )
                            if req is not None:
                                active_request_payload = {
                                    "request_id": str(req.pk),
                                    "revision_id": str(req.revision_id),
                                    "document_sha256": req.document_sha256,
                                    "policy_sha256": req.policy_sha256,
                                    "state": req.state,
                                    "expires_at": req.expires_at.astimezone(UTC).isoformat(),
                                }
                                parts = list(
                                    SignatureParticipant.objects.using(self._using)
                                    .filter(request=req)
                                    .order_by("position")
                                )
                                participants_payload = [
                                    {
                                        "participant_id": str(p.pk),
                                        "role": p.role,
                                        "signer_ref": p.signer_ref,
                                        "position": p.position,
                                    }
                                    for p in parts
                                ]
                                scan_table = f'"{schema}"."titansign_paper_scan_submission"'
                                with connections[self._using].cursor() as cursor:
                                    cursor.execute(
                                        f"""
                                        SELECT scan_id, scan_sha256, scan_size_bytes,
                                               review_status, uploader_actor_id
                                        FROM {scan_table}
                                        WHERE tenant_id = %s AND request_id = %s
                                        ORDER BY created_at DESC
                                        LIMIT 1
                                        """,
                                        [tenant_id, req.pk],
                                    )
                                    srow = cursor.fetchone()
                                if srow is not None:
                                    pending_scan_payload = {
                                        "scan_id": str(srow[0]),
                                        "scan_sha256": srow[1],
                                        "scan_size_bytes": srow[2],
                                        "status": srow[3],
                                        "uploaded_by_current_actor": srow[4] == actor_pk,
                                    }

                    raw_entries = load_dossier_evidence_history(
                        schema=schema,
                        tenant_id=tenant_id,
                        activity=activity,
                        dossier_id=dossier_id,
                        using=self._using,
                    )
                    if not has_commercial_or_finance:
                        logistics_templates = frozenset(
                            {
                                "titan.delivery_note.v1",
                                "hahitantsoa.delivery_note.v1",
                                "shared.return_note.v1",
                            }
                        )
                        raw_entries = [
                            e for e in raw_entries if e.template_key in logistics_templates
                        ]
                    history = [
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
                            if hasattr(e.created_at, "astimezone")
                            else str(e.created_at),
                        }
                        for e in raw_entries
                    ]
                    return {
                        "activity": activity,
                        "dossier_id": str(dossier_id),
                        "document_id": str(selected_doc.pk) if selected_doc else None,
                        "document_type": selected_doc.document_type if selected_doc else None,
                        "template_key": selected_doc.template_key if selected_doc else None,
                        "document_sha256": selected_doc.pdf_content_checksum
                        if selected_doc
                        else None,
                        "revision_id": str(revision_id) if revision_id else None,
                        "event_id": str(event_id) if event_id else None,
                        "active_request": active_request_payload,
                        "participants": participants_payload,
                        "latest_paper_scan": pending_scan_payload,
                        "history": history,
                        "capabilities": {
                            "can_issue": bool(caps.get("canSensitiveWrite")),
                            "can_review_scan": bool(
                                caps.get("canSensitiveWrite") and caps.get("canViewAudit")
                            ),
                            "can_capture": bool(caps.get("canSensitiveWrite")),
                        },
                    }
        except DatabaseError:
            raise SignatureLifecycleError("signature_erp_sync_provenance_unavailable") from None

    def issue_request(
        self,
        *,
        actor: object,
        activity: str,
        dossier_id: UUID,
        document_id: UUID,
        revision_id: UUID | None,
        event_id: UUID | None,
    ) -> IssuedRequestDTO:
        actor_pk, _ = _persisted_capabilities(actor)
        schema, tenant_id, gw = self._build_gateway(actor_pk=actor_pk)
        with transaction.atomic(using=self._using):
            with _titansign_search_path(schema=schema, using=self._using):
                resolved_revision_id = revision_id
                if resolved_revision_id is None:
                    if getattr(settings, "TITANSIGN_OPERATIONAL_FREEZE_ENABLED", False) is not True:
                        raise SignatureLifecycleError("signature_erp_sync_provenance_unavailable")
                    draft = _lock_dossier_orm(
                        activity=activity, dossier_id=dossier_id, using=self._using
                    )
                    doc = _lock_document_orm(
                        activity=activity,
                        dossier_id=dossier_id,
                        document_id=document_id,
                        using=self._using,
                    )
                    _require_dossier_write_actor(actor, document_type=doc.document_type)
                    if doc.valid_until is not None and doc.valid_until.astimezone(
                        UTC
                    ) <= timezone.now().astimezone(UTC):
                        raise SignatureLifecycleError("signature_revision_obsolete")
                    resolved_revision_id = ensure_operational_revision_for_document(
                        schema=schema,
                        tenant_id=tenant_id,
                        activity=activity,
                        draft=draft,
                        document=doc,
                        event_id=event_id,
                        pdf_store=self._pdf_store,
                        using=self._using,
                    )
                return gw.issue_request(
                    actor=actor,
                    activity=activity,
                    dossier_id=dossier_id,
                    document_id=document_id,
                    revision_id=resolved_revision_id,
                    event_id=event_id,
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
        schema, _, gw = self._build_gateway()
        with _titansign_search_path(schema=schema, using=self._using):
            return gw.invalidate_obsolete(
                actor=actor,
                activity=activity,
                dossier_id=dossier_id,
                current_revision_id=current_revision_id,
                superseded_revision_ids=superseded_revision_ids,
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
        schema, _, gw = self._build_gateway()
        with _titansign_search_path(schema=schema, using=self._using):
            return gw.upload_paper_scan(
                actor=actor,
                request_id=request_id,
                pdf_bytes=pdf_bytes,
                scan_sha256=scan_sha256,
                scan_size_bytes=scan_size_bytes,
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
        schema, _, gw = self._build_gateway()
        with _titansign_search_path(schema=schema, using=self._using):
            return gw.review_paper_scan(
                actor=actor,
                request_id=request_id,
                scan_id=scan_id,
                decision=decision,
                note=note,
            )

    def dossier_history(
        self, *, actor: object, activity: str, dossier_id: UUID
    ) -> list[dict[str, object]]:
        schema, _, gw = self._build_gateway()
        with _titansign_search_path(schema=schema, using=self._using):
            return gw.dossier_history(actor=actor, activity=activity, dossier_id=dossier_id)

    def verified_pdf_metadata(self, *, actor: object, request_id: UUID) -> VerifiedPDFMetadataDTO:
        schema, _, gw = self._build_gateway()
        with _titansign_search_path(schema=schema, using=self._using):
            return gw.verified_pdf_metadata(actor=actor, request_id=request_id)

    def read_authorized_pdf(
        self, *, actor: object, request_id: UUID, kind: str
    ) -> AuthorizedPDFDownloadDTO:
        schema, _, gw = self._build_gateway()
        with _titansign_search_path(schema=schema, using=self._using):
            return gw.read_authorized_pdf(actor=actor, request_id=request_id, kind=kind)


class LazyERPEmployeeCaptureGateway:
    """Lazy runtime `EmployeeCaptureGateway` backed by TitanSign Core + local envelope vault."""

    def __init__(self, *, using: str = "default") -> None:
        self._using = using
        self._pdf_store = DjangoDefaultStoragePDFStore()

    def _capabilities_sha256(self) -> str:
        return sha256(b"titansign-native-web-v1").hexdigest()

    def _resolve_request_policy_and_pages(
        self, *, schema: str, tenant_id: UUID, req
    ) -> tuple[SignaturePolicySnapshot, int]:
        from apps.signatures.erp_sync_adapter import _load_operational_revision_with_bytes
        from apps.signatures.policy_repository import load_request_policy

        policy, page_count = load_request_policy(
            tenant_id=tenant_id, request_id=req.pk, using=self._using
        )
        if policy.consent_version != "v1":
            raise SignatureLifecycleError("signature_policy_unavailable")
        op_rev = _load_operational_revision_with_bytes(
            schema=schema,
            tenant_id=tenant_id,
            revision_id=req.revision_id,
            using=self._using,
        )
        if not hmac.compare_digest(op_rev.pdf_sha256, req.document_sha256):
            raise SignatureLifecycleError("signature_operational_target_invalid")
        if read_pdf_page_count_pypdf(op_rev.pdf_bytes) != page_count:
            raise SignatureLifecycleError("signature_operational_target_invalid")
        return policy, page_count

    def issue(
        self, *, actor: object, request_id: UUID, participant_id: UUID, document_sha256: str
    ) -> CaptureChallengeResponse:
        from apps.signatures.models import SignatureParticipant, SignatureRequest

        schema = _runtime_schema()
        tenant_id = _runtime_tenant_id()
        with transaction.atomic(using=self._using):
            with _titansign_search_path(schema=schema, using=self._using):
                req = (
                    SignatureRequest.objects.using(self._using)
                    .select_for_update()
                    .filter(
                        pk=request_id,
                        tenant_id=tenant_id,
                        document_sha256=document_sha256,
                    )
                    .first()
                )
                if req is None:
                    raise SignatureLifecycleError("signature_employee_access_denied")
                participant = (
                    SignatureParticipant.objects.using(self._using)
                    .select_for_update()
                    .filter(pk=participant_id, request=req)
                    .first()
                )
                if participant is None:
                    raise SignatureLifecycleError("signature_employee_access_denied")
                require_employee_operator(
                    actor=actor,
                    tenant_id=tenant_id,
                    role=participant.role,
                    signer_ref=participant.signer_ref,
                )
                policy, page_count = self._resolve_request_policy_and_pages(
                    schema=schema, tenant_id=tenant_id, req=req
                )
                issued = issue_native_session(
                    tenant_id=tenant_id,
                    request_id=req.pk,
                    revision_id=req.revision_id,
                    participant_id=participant.pk,
                    document_sha256=req.document_sha256,
                    capabilities_sha256=self._capabilities_sha256(),
                    frozen_policy=policy,
                    page_count=page_count,
                    using=self._using,
                )
                return CaptureChallengeResponse(
                    session_id=issued.scope.session_id,
                    document_sha256=issued.scope.document_sha256,
                    challenge=issued.token,
                    consent_text=_CONSENT_TEXT_V1,
                    consent_version=policy.consent_version,
                    consent_sha256=_CONSENT_TEXT_SHA256,
                )

    def submit(
        self,
        *,
        actor: object,
        session_id: UUID,
        body: bytes,
        token: str,
        idempotency_key: UUID,
        consent_sha256: str,
    ) -> UUID:
        from apps.signatures.models import SignatureParticipant, SignatureRequest, SignatureSession
        from apps.signatures.native_visual_record import stage_native_visual_record

        if not isinstance(consent_sha256, str) or not hmac.compare_digest(
            consent_sha256, _CONSENT_TEXT_SHA256
        ):
            raise SignatureLifecycleError("signature_consent_required")
        schema = _runtime_schema()
        tenant_id = _runtime_tenant_id()
        key_seed = getattr(settings, "TITANSIGN_EVIDENCE_WRAPPING_KEY", "")
        if not isinstance(key_seed, str) or len(key_seed.strip()) < 32:
            raise SignatureLifecycleError("signature_evidence_key_unavailable")
        key_provider = _LocalDerivedEvidenceKeyProvider(secret_seed=key_seed)
        with transaction.atomic(using=self._using):
            with _titansign_search_path(schema=schema, using=self._using):
                # Unlocked ID lookup first, then lock in canonical Core order:
                # SignatureRequest -> SignatureParticipant -> SignatureSession (no deadlock).
                ids = (
                    SignatureSession.objects.using(self._using)
                    .filter(pk=session_id)
                    .values_list("participant__request_id", "participant_id")
                    .first()
                )
                if ids is None:
                    raise SignatureLifecycleError("signature_challenge_invalid")
                req_id, participant_id = ids
                req = (
                    SignatureRequest.objects.using(self._using)
                    .select_for_update()
                    .filter(pk=req_id, tenant_id=tenant_id)
                    .first()
                )
                if req is None:
                    raise SignatureLifecycleError("signature_employee_access_denied")
                participant = (
                    SignatureParticipant.objects.using(self._using)
                    .select_for_update()
                    .filter(pk=participant_id, request=req)
                    .first()
                )
                if participant is None:
                    raise SignatureLifecycleError("signature_employee_access_denied")
                session = (
                    SignatureSession.objects.using(self._using)
                    .select_for_update()
                    .filter(pk=session_id, participant=participant)
                    .first()
                )
                if session is None:
                    raise SignatureLifecycleError("signature_challenge_invalid")
                employee_ref = require_employee_operator(
                    actor=actor,
                    tenant_id=tenant_id,
                    role=participant.role,
                    signer_ref=participant.signer_ref,
                )
                policy, page_count = self._resolve_request_policy_and_pages(
                    schema=schema, tenant_id=tenant_id, req=req
                )
                scope = ChallengeScope(
                    tenant_id=str(tenant_id),
                    request_id=str(req.pk),
                    revision_id=str(req.revision_id),
                    participant_id=str(participant.pk),
                    session_id=session.pk,
                    provider=session.provider,
                    document_sha256=req.document_sha256,
                    capabilities_sha256=session.capabilities_sha256,
                )
                now = timezone.now()
                accepted_at = now if now >= session.created_at else session.created_at
                acceptance = ConsentAcceptance(
                    scope=scope,
                    policy_sha256=req.policy_sha256,
                    version=policy.consent_version,
                    text_sha256=_CONSENT_TEXT_SHA256,
                    locale="fr-MG",
                    actor_ref=employee_ref,
                    signer_ref=employee_ref,
                    accepted_at=accepted_at,
                    accepted=True,
                )
                ref = stage_native_visual_record(
                    body=body,
                    expected_scope=scope,
                    expected_policy_sha256=req.policy_sha256,
                    token=token,
                    idempotency_key=idempotency_key,
                    frozen_policy=policy,
                    page_count=page_count,
                    acceptance=acceptance,
                    consent_text_sha256=_CONSENT_TEXT_SHA256,
                    consent_locale="fr-MG",
                    evidence_id=uuid4(),
                    key_provider=key_provider,
                    using=self._using,
                )
                return ref.evidence_id
