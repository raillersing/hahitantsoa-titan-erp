"""Live Django ERP runtime gateways for TitanSign (LOT D + LOT E).

Wires the real `DjangoCommercialSignatureGateway`, Django `default_storage`
private PDF store, real ERP-SYNC provenance & amendment services, and real
employee visual capture staging under `/api/v1/signatures/`.

All operations remain fail-closed when `settings.TITANSIGN_ENABLED` is `False`
(the default), never call live external KMS/SMTP/SaaS providers, and preserve
every existing ERP workflow untouched when disabled.
"""

from __future__ import annotations

import hmac
import io
import json
import re
from collections.abc import Mapping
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
    FinalizeRequestDTO,
    IssuedRequestDTO,
    PaperScanReviewDTO,
    UploadedPaperScanDTO,
    VerifiedPDFMetadataDTO,
)
from apps.signatures.challenge import ChallengeScope
from apps.signatures.config import (
    is_pades_seal_enabled,
    is_pades_seal_required,
    is_pades_test_pki,
)
from apps.signatures.consent import ConsentAcceptance
from apps.signatures.employee_authorization import require_employee_operator
from apps.signatures.employee_capture_http import (
    ALLOWED_CLIENT_SIGNER_CAPACITIES,
    CaptureChallengeResponse,
    VisualSubmissionFinalizationSummary,
    VisualSubmissionOutcome,
)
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
from apps.signatures.local_keyring import (
    VersionedLocalEvidenceKeyProvider,
    build_runtime_evidence_key_provider,
)
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule
from apps.signatures.request_issuance import ParticipantIdentity
from apps.signatures.saas_protocols import (
    ErgonStaticPolicyResolver,
    SingleTenantErgonResolver,
)
from apps.signatures.session_issuance import issue_native_session
from apps.signatures.trust.signer_provider import load_runtime_trust_roots_pem
from apps.signatures.trust.verification_service import build_independent_verification_report

_SAFE_REL_PATH = re.compile(r"^[A-Za-z0-9._/-]{1,512}$")
_SIGNABLE_DOCUMENT_TYPES = (
    "contract",
    "material_contract",
    "amendment",
    "material_amendment",
    "contract_amendment",
    "delivery_note",
    "return_note",
)
_CONSENT_TEXT_V1 = (
    "Je confirme la vérification visuelle interne Ergon de ce document commercial "
    "et la conservation de cette preuve de capture dans le coffre TitanSign."
)
_CONSENT_TEXT_SHA256 = sha256(_CONSENT_TEXT_V1.encode("utf-8")).hexdigest()
_CLIENT_CONSENT_TEXT_V1 = (
    "En qualité de signataire client sur le poste Ergon, j'ai consulté ce document "
    "commercial et j'accepte son contenu ainsi que l'enregistrement de ma signature "
    "visuelle interne dans le coffre TitanSign."
)
_CLIENT_CONSENT_TEXT_SHA256 = sha256(_CLIENT_CONSENT_TEXT_V1.encode("utf-8")).hexdigest()


def consent_for_role(role: str, *, consent_version: str = "v1") -> tuple[str, str]:
    """Return the server-owned immutable `(consent_text, sha256)` strictly per role & version."""
    if consent_version != "v1":
        raise SignatureLifecycleError("signature_consent_required")
    if role == "operator":
        return _CONSENT_TEXT_V1, _CONSENT_TEXT_SHA256
    if role == "client":
        return _CLIENT_CONSENT_TEXT_V1, _CLIENT_CONSENT_TEXT_SHA256
    raise SignatureLifecycleError("signature_consent_required")


def expected_consent_sha_by_role_for_policy(policy: SignaturePolicySnapshot) -> dict[str, str]:
    """Build the authoritative role -> expected consent text SHA-256 map for a frozen policy."""
    return {
        rule.role: consent_for_role(rule.role, consent_version=policy.consent_version)[1]
        for rule in policy.ordered_roles
    }


def expected_consent_sha_by_role_for_version(consent_version: str = "v1") -> dict[str, str]:
    """Return the authoritative consent SHA-256 map for all supported internal signing roles."""
    return {
        "operator": consent_for_role("operator", consent_version=consent_version)[1],
        "client": consent_for_role("client", consent_version=consent_version)[1],
    }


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
    return SingleTenantErgonResolver().resolve_tenant_id()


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
            pades_seal_required=is_pades_seal_required(),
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
    if getattr(document, "document_type", None) not in {
        "amendment",
        "material_amendment",
        "contract_amendment",
    }:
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
        body = payload.get("content") if isinstance(payload.get("content"), dict) else payload
        identity = body.get("artifacts", {}).get("identity", {})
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
    """Resolve original `DocumentInstance.pdf_storage_path` and signed PDF path (scan or native)."""
    from apps.documents.models import DocumentInstance

    s = _validated_schema(schema)
    receipt_table = f'"{s}"."titansign_operational_projection_receipt"'
    scan_table = f'"{s}"."titansign_paper_scan_submission"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT document_id, revision_id, signed_pdf_sha256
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
        document_id, revision_id, signed_sha = rrow
        cursor.execute(
            f"""
            SELECT storage_path
            FROM {scan_table}
            WHERE tenant_id = %s AND request_id = %s AND revision_id = %s
              AND scan_sha256 = %s AND review_status = 'approved'
            ORDER BY created_at DESC
            LIMIT 1
            """,
            [tenant_id, request_id, revision_id, signed_sha],
        )
        srow = cursor.fetchone()
    doc = DocumentInstance.objects.using(using).filter(pk=document_id).first()
    if doc is None or not doc.pdf_storage_path:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    if srow is not None:
        signed_path = srow[0]
    else:
        # Canonical native visual final PDF path from `final_document_readback.pdf_artifact_key`.
        signed_path = f"titansign/{tenant_id}/{revision_id}/{request_id}/final/{signed_sha}.pdf"
        if not default_storage.exists(signed_path):
            raise SignatureLifecycleError("signature_pdf_readback_invalid")
    return doc.pdf_storage_path, signed_path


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


class _LocalDerivedEvidenceKeyProvider(VersionedLocalEvidenceKeyProvider):
    """Backward-compatible single-seed local key provider (delegates to versioned keyring)."""

    def __init__(self, *, secret_seed: str, key_ref: str = "ergon_local_v1") -> None:
        super().__init__(
            VersionedLocalEvidenceKeyProvider.from_single_seed(
                secret_seed=secret_seed, key_ref=key_ref
            )._entries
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
        policies = ErgonStaticPolicyResolver().resolve_policies(tenant_id=tenant_id)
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
                    draft_obj = (
                        model.objects.using(self._using)
                        .select_related("customer")
                        .filter(pk=dossier_id, is_deleted=False)
                        .first()
                    )
                    if draft_obj is None:
                        raise SignatureLifecycleError("signature_operational_target_invalid")
                    customer_payload = (
                        {
                            "id": str(draft_obj.customer.pk),
                            "display_name": draft_obj.customer.display_name,
                        }
                        if getattr(draft_obj, "customer", None) is not None
                        else None
                    )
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
                    if has_commercial_or_finance:
                        from apps.documents.models import PreconfirmationRevisionIssuance

                        owner_key = (
                            "proposal__predecessor_document__reservation_draft_id"
                            if activity == "titan"
                            else "proposal__predecessor_document__hahitantsoa_event_draft_id"
                        )
                        active_issuance = (
                            PreconfirmationRevisionIssuance.objects.using(self._using)
                            .select_related("issued_document")
                            .filter(
                                **{owner_key: dossier_id},
                                proposal__closure__isnull=True,
                                proposal__application__isnull=True,
                                issued_document__voided_at__isnull=True,
                                issued_document__status__in=("generated", "issued"),
                            )
                            .order_by("-created_at")
                            .first()
                        )
                        if (
                            active_issuance is not None
                            and active_issuance.issued_document.template_key
                            in APPROVED_TEMPLATE_POLICIES
                            and active_issuance.issued_document.pdf_storage_path
                            and active_issuance.issued_document.pdf_content_checksum
                        ):
                            selected_doc = active_issuance.issued_document
                    if selected_doc is None:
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
                                from apps.signatures.models import SignatureEvidenceEnvelope

                                env_by_participant: dict[UUID, tuple[UUID, object]] = {}
                                for env in (
                                    SignatureEvidenceEnvelope.objects.using(self._using)
                                    .select_related("record__receipt__session")
                                    .filter(
                                        record__receipt__session__participant__request=req,
                                        record__receipt__session__state="consumed",
                                        record__receipt__session__consumed_at__isnull=False,
                                    )
                                ):
                                    sess = env.record.receipt.session
                                    env_by_participant[sess.participant_id] = (
                                        env.record.evidence_id,
                                        sess.consumed_at,
                                    )
                                next_turn_assigned = False
                                for p in parts:
                                    signed_info = env_by_participant.get(p.pk)
                                    is_signed = signed_info is not None
                                    is_next = (
                                        not is_signed
                                        and not next_turn_assigned
                                        and req.state
                                        in ("ready", "in_progress", "partially_signed")
                                    )
                                    if is_next:
                                        next_turn_assigned = True
                                    participants_payload.append(
                                        {
                                            "participant_id": str(p.pk),
                                            "role": p.role,
                                            "signer_ref": p.signer_ref,
                                            "position": p.position,
                                            "signed": is_signed,
                                            "consumed_at": signed_info[1]
                                            .astimezone(UTC)
                                            .isoformat()
                                            if signed_info is not None
                                            else None,
                                            "evidence_id": str(signed_info[0])
                                            if signed_info is not None
                                            else None,
                                            "is_next_turn": is_next,
                                        }
                                    )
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
                    workflow_stage = "no_request"
                    if active_request_payload is not None:
                        req_state = active_request_payload["state"]
                        req_id_str = active_request_payload["request_id"]
                        req_history = [h for h in history if h["request_id"] == req_id_str]
                        if req_state == "completed":
                            if any(h["projection_status"] == "projected" for h in req_history):
                                workflow_stage = "projected"
                            else:
                                workflow_stage = "finalized_unprojected"
                        elif req_state in ("cancelled", "expired"):
                            workflow_stage = "expired_or_cancelled"
                        elif (
                            pending_scan_payload is not None
                            and pending_scan_payload["status"] == "rejected"
                        ):
                            workflow_stage = "rejected_scan"
                        elif participants_payload and all(
                            bool(p.get("signed")) for p in participants_payload
                        ):
                            workflow_stage = "ready_to_finalize"
                        else:
                            next_part = next(
                                (p for p in participants_payload if p.get("is_next_turn")), None
                            )
                            if next_part is not None and next_part["role"] == "operator":
                                workflow_stage = "awaiting_operator"
                            elif next_part is not None and next_part["role"] == "client":
                                workflow_stage = "awaiting_client"
                            else:
                                workflow_stage = "request_created"

                    return {
                        "activity": activity,
                        "dossier_id": str(dossier_id),
                        "customer": customer_payload,
                        "document_id": str(selected_doc.pk) if selected_doc else None,
                        "document_type": selected_doc.document_type if selected_doc else None,
                        "template_key": selected_doc.template_key if selected_doc else None,
                        "document_sha256": selected_doc.pdf_content_checksum
                        if selected_doc
                        else None,
                        "revision_id": str(revision_id) if revision_id else None,
                        "event_id": str(event_id) if event_id else None,
                        "workflow_stage": workflow_stage,
                        "active_request": active_request_payload,
                        "participants": participants_payload,
                        "latest_paper_scan": pending_scan_payload,
                        "history": history,
                        "pades_policy": {
                            "seal_enabled": is_pades_seal_enabled(),
                            "seal_required": is_pades_seal_required(),
                            "is_test_pki": is_pades_test_pki(),
                            "profile": "PAdES-B-B",
                        },
                        "capabilities": {
                            "can_issue": bool(caps.get("canSensitiveWrite")),
                            "can_review_scan": bool(
                                caps.get("canSensitiveWrite") and caps.get("canViewAudit")
                            ),
                            "can_capture": bool(caps.get("canSensitiveWrite")),
                            "can_finalize": bool(caps.get("canSensitiveWrite")),
                            "can_verify_report": True,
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

    def verification_report(self, *, actor: object, request_id: UUID) -> dict[str, object]:
        """Return the independent 11-dimension PDF & TitanSign verification report (LOT F)."""
        from apps.audit.models import AuditEvent
        from apps.signatures.erp_sync_adapter import _load_operational_revision_with_bytes
        from apps.signatures.models import SignatureRequest

        schema = _runtime_schema()
        tenant_id = _runtime_tenant_id()
        with transaction.atomic(using=self._using):
            with _titansign_search_path(schema=schema, using=self._using):
                req = (
                    SignatureRequest.objects.using(self._using)
                    .filter(pk=request_id, tenant_id=tenant_id)
                    .first()
                )
                if req is None:
                    raise SignatureLifecycleError("signature_operational_target_invalid")
                op_rev = _load_operational_revision_with_bytes(
                    schema=schema,
                    tenant_id=tenant_id,
                    revision_id=req.revision_id,
                    using=self._using,
                )
                target = op_rev.target
                _lock_dossier_orm(
                    activity=target.activity, dossier_id=target.dossier_id, using=self._using
                )
                doc = _lock_document_orm(
                    activity=target.activity,
                    dossier_id=target.dossier_id,
                    document_id=target.document_id,
                    using=self._using,
                )
                # Object-level RBAC BEFORE disclosing any cryptographic or evidence detail
                _require_private_document_read_actor(actor, document_type=doc.document_type)

                rec_table = f'"{schema}"."titansign_operational_projection_receipt"'
                outbox_table = f'"{schema}"."titansign_finalization_outbox"'
                with connections[self._using].cursor() as cursor:
                    cursor.execute(
                        f"""
                        SELECT r.original_pdf_sha256, r.signed_pdf_sha256, r.projection_status,
                               o.manifest_sha256
                        FROM {rec_table} r
                        LEFT JOIN {outbox_table} o ON o.event_id = r.outbox_event_id
                        WHERE r.tenant_id = %s AND r.request_id = %s
                        ORDER BY r.created_at DESC
                        LIMIT 1
                        """,
                        [tenant_id, req.pk],
                    )
                    rrow = cursor.fetchone()
                if rrow is None:
                    raise SignatureLifecycleError("signature_pdf_readback_invalid")
                orig_sha, expected_signed_sha, projection_status, manifest_sha = rrow
                _, signed_path = _resolve_erp_pdf_storage_paths(
                    schema=schema,
                    tenant_id=tenant_id,
                    request_id=req.pk,
                    using=self._using,
                )
                try:
                    signed_bytes = self._pdf_store.read_bytes(signed_path)
                except FileNotFoundError:
                    raise SignatureLifecycleError("signature_pdf_readback_invalid") from None

                audit_ev = (
                    AuditEvent.objects.using(self._using)
                    .filter(
                        action__in=(
                            "titansign.native_finalization_completed",
                            "titansign.paper_scan_review_recorded",
                        ),
                        target_type="signature_request",
                        target_id=str(req.pk),
                    )
                    .order_by("-created_at")
                    .first()
                )
                audit_meta = (
                    audit_ev.metadata if audit_ev and isinstance(audit_ev.metadata, dict) else {}
                )
                if audit_ev and audit_ev.action == "titansign.paper_scan_review_recorded":
                    if (
                        audit_meta.get("decision") != "approved"
                        or audit_meta.get("signed_pdf_sha256", audit_meta.get("scan_sha256"))
                        != expected_signed_sha
                    ):
                        raise SignatureLifecycleError("signature_pdf_readback_invalid")
                    signature_mode = str(audit_meta.get("signature_mode") or "paper_scan_review")
                else:
                    signature_mode = str(audit_meta.get("signature_mode") or "internal_visual")
                participants_evidence = (
                    audit_meta.get("participants")
                    if isinstance(audit_meta.get("participants"), list)
                    else []
                )
                pades_meta = (
                    audit_meta.get("pades_seal")
                    if isinstance(audit_meta.get("pades_seal"), dict)
                    else None
                )
                trust_roots = load_runtime_trust_roots_pem()
                return build_independent_verification_report(
                    request_id=req.pk,
                    revision_id=req.revision_id,
                    original_pdf_sha256=str(orig_sha),
                    expected_signed_pdf_sha256=str(expected_signed_sha),
                    signed_pdf_bytes=signed_bytes,
                    manifest_sha256=str(manifest_sha) if manifest_sha else None,
                    projection_status=str(projection_status) if projection_status else None,
                    signature_mode=signature_mode,
                    participants_evidence=participants_evidence,
                    trust_roots_pem=trust_roots,
                    seal_metadata=pades_meta,
                )

    def finalize_request(self, *, actor: object, request_id: UUID) -> FinalizeRequestDTO:
        from apps.signatures.native_finalization import finalize_native_signature_request
        from apps.signatures.policy_repository import load_request_policy

        schema = _runtime_schema()
        tenant_id = _runtime_tenant_id()
        key_provider = build_runtime_evidence_key_provider()
        with transaction.atomic(using=self._using):
            with _titansign_search_path(schema=schema, using=self._using):
                try:
                    frozen_policy, _ = load_request_policy(
                        tenant_id=tenant_id, request_id=request_id, using=self._using
                    )
                    expected_consents = expected_consent_sha_by_role_for_policy(frozen_policy)
                except SignatureLifecycleError:
                    # Preserve RBAC/target-error precedence inside finalize_native_signature_request
                    expected_consents = expected_consent_sha_by_role_for_version("v1")
                result = finalize_native_signature_request(
                    schema=schema,
                    tenant_id=tenant_id,
                    request_id=request_id,
                    actor=actor,
                    key_provider=key_provider,
                    pdf_store=self._pdf_store,
                    auto_project=True,
                    expected_consent_sha_by_role=expected_consents,
                    using=self._using,
                )
        return FinalizeRequestDTO(
            request_id=result.request_id,
            revision_id=result.revision_id,
            original_pdf_sha256=result.original_pdf_sha256,
            signed_pdf_sha256=result.signed_pdf_sha256,
            manifest_sha256=result.manifest_sha256,
            outbox_event_id=result.outbox_event_id,
            projection_status=result.projection_status,
            signature_mode=result.signature_mode,
        )

    def read_authorized_pdf(
        self, *, actor: object, request_id: UUID, kind: str
    ) -> AuthorizedPDFDownloadDTO:
        schema, tenant_id, gw = self._build_gateway()
        with _titansign_search_path(schema=schema, using=self._using):
            try:
                return gw.read_authorized_pdf(actor=actor, request_id=request_id, kind=kind)
            except SignatureLifecycleError as exc:
                if kind != "original" or exc.code != "signature_pdf_readback_invalid":
                    raise
                # Allow authorized preview of the exact frozen original PDF before finalization.
                from apps.signatures.erp_sync_adapter import _load_operational_revision_with_bytes
                from apps.signatures.models import SignatureRequest
                from apps.signatures.pdf_limits import has_basic_pdf_envelope

                req = (
                    SignatureRequest.objects.using(self._using)
                    .filter(pk=request_id, tenant_id=tenant_id)
                    .first()
                )
                if req is None:
                    raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
                op_rev = _load_operational_revision_with_bytes(
                    schema=schema,
                    tenant_id=tenant_id,
                    revision_id=req.revision_id,
                    using=self._using,
                )
                op_target = op_rev.target
                with transaction.atomic(using=self._using):
                    _lock_dossier_orm(
                        activity=op_target.activity,
                        dossier_id=op_target.dossier_id,
                        using=self._using,
                    )
                    doc = _lock_document_orm(
                        activity=op_target.activity,
                        dossier_id=op_target.dossier_id,
                        document_id=op_target.document_id,
                        using=self._using,
                    )
                    _require_private_document_read_actor(actor, document_type=doc.document_type)
                digest = sha256(op_rev.pdf_bytes).hexdigest()
                if not hmac.compare_digest(
                    digest, req.document_sha256
                ) or not has_basic_pdf_envelope(op_rev.pdf_bytes):
                    raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
                return AuthorizedPDFDownloadDTO(
                    pdf_bytes=op_rev.pdf_bytes,
                    sha256_hex=digest,
                    filename=f"titansign-original-{str(request_id)[:8]}.pdf",
                )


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

    def _authorize_capture_participant(
        self,
        *,
        schema: str,
        tenant_id: UUID,
        actor: object,
        req,
        participant,
        rev=None,
        draft=None,
        doc=None,
        client_confirmation: Mapping[str, str] | None = None,
        require_client_confirmation: bool = False,
    ) -> tuple[str, str, object, object]:
        """Authorize operator or counter-assisted client capture strictly server-side."""
        from apps.signatures.erp_sync_adapter import (
            _assert_provenance_matches,
            _load_canonical_revision_by_id,
        )

        if rev is None:
            rev = _load_canonical_revision_by_id(
                schema=schema,
                tenant_id=tenant_id,
                revision_id=req.revision_id,
                using=self._using,
            )
        if draft is None:
            draft = _lock_dossier_orm(
                activity=rev.activity, dossier_id=rev.dossier_id, using=self._using
            )
        if doc is None:
            doc = _lock_document_orm(
                activity=rev.activity,
                dossier_id=rev.dossier_id,
                document_id=rev.document_id,
                using=self._using,
            )
        now = timezone.now()
        if doc.valid_until is not None and doc.valid_until.astimezone(UTC) <= now.astimezone(UTC):
            raise SignatureLifecycleError("signature_revision_obsolete")
        if not isinstance(doc.pdf_content_checksum, str) or not hmac.compare_digest(
            doc.pdf_content_checksum, req.document_sha256
        ):
            raise SignatureLifecycleError("signature_revision_obsolete")
        effective_app_id = _default_erp_sync_provenance_resolver(
            draft=draft, document=doc, using=self._using
        )
        _assert_provenance_matches(
            template_key=doc.template_key,
            effective_app_id=effective_app_id,
            bound_app_id=rev.application_id,
            document=doc,
        )

        if participant.role == "operator":
            if client_confirmation is not None:
                raise SignatureLifecycleError("signature_employee_access_denied")
            employee_ref = require_employee_operator(
                actor=actor,
                tenant_id=tenant_id,
                role=participant.role,
                signer_ref=participant.signer_ref,
            )
            return employee_ref, employee_ref, draft, doc

        if participant.role == "client":
            actor_pk = _require_dossier_write_actor(actor, document_type=doc.document_type)
            customer = getattr(draft, "customer", None)
            if (
                customer is None
                or getattr(customer, "is_deleted", False)
                or not getattr(customer, "is_active", True)
            ):
                raise SignatureLifecycleError("signature_employee_access_denied")
            expected_signer_ref = f"customer-{customer.pk}"
            if participant.signer_ref != expected_signer_ref:
                raise SignatureLifecycleError("signature_employee_access_denied")
            if require_client_confirmation:
                if not isinstance(client_confirmation, Mapping):
                    raise SignatureLifecycleError("signature_employee_access_denied")
                if (
                    client_confirmation.get("customer_id") != str(customer.pk)
                    or client_confirmation.get("signer_capacity")
                    not in ALLOWED_CLIENT_SIGNER_CAPACITIES
                    or not isinstance(client_confirmation.get("signer_name"), str)
                    or not 2 <= len(client_confirmation["signer_name"].strip()) <= 160
                ):
                    raise SignatureLifecycleError("signature_employee_access_denied")
            return f"employee-{actor_pk}", expected_signer_ref, draft, doc

        raise SignatureLifecycleError("signature_employee_access_denied")

    def issue(
        self,
        *,
        actor: object,
        request_id: UUID,
        participant_id: UUID,
        document_sha256: str,
        client_confirmation: Mapping[str, str] | None = None,
    ) -> CaptureChallengeResponse:
        from apps.audit.models import AuditEvent
        from apps.signatures.erp_sync_adapter import _load_canonical_revision_by_id
        from apps.signatures.models import SignatureParticipant, SignatureRequest
        from apps.signatures.native_finalization import (
            CLIENT_IDENTIFICATION_LEVEL,
            compute_counter_identity_sha256,
        )

        schema = _runtime_schema()
        tenant_id = _runtime_tenant_id()
        with transaction.atomic(using=self._using):
            with _titansign_search_path(schema=schema, using=self._using):
                # F03 canonical global lock order:
                # Draft -> DocumentInstance -> SignatureRequest -> SignatureParticipant
                req_meta = (
                    SignatureRequest.objects.using(self._using)
                    .filter(
                        pk=request_id,
                        tenant_id=tenant_id,
                        document_sha256=document_sha256,
                    )
                    .values("revision_id")
                    .first()
                )
                if req_meta is None:
                    raise SignatureLifecycleError("signature_employee_access_denied")
                rev = _load_canonical_revision_by_id(
                    schema=schema,
                    tenant_id=tenant_id,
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
                actor_ref, signer_ref, draft, doc = self._authorize_capture_participant(
                    schema=schema,
                    tenant_id=tenant_id,
                    actor=actor,
                    req=req,
                    participant=participant,
                    rev=rev,
                    draft=draft,
                    doc=doc,
                    client_confirmation=client_confirmation,
                    require_client_confirmation=(participant.role == "client"),
                )
                policy, page_count = self._resolve_request_policy_and_pages(
                    schema=schema, tenant_id=tenant_id, req=req
                )
                consent_text, consent_sha256 = consent_for_role(
                    participant.role, consent_version=policy.consent_version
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
                if participant.role == "client" and client_confirmation is not None:
                    normalized_signer_name = " ".join(client_confirmation["signer_name"].split())
                    customer_display_name = getattr(draft.customer, "display_name", "")
                    counter_identity_sha = compute_counter_identity_sha256(
                        request_id=str(req.pk),
                        revision_id=str(req.revision_id),
                        participant_id=str(participant.pk),
                        session_id=str(issued.scope.session_id),
                        customer_id=client_confirmation["customer_id"],
                        customer_display_name=customer_display_name,
                        signer_name=normalized_signer_name,
                        signer_capacity=client_confirmation["signer_capacity"],
                        assisted_by_actor_ref=actor_ref,
                        identification_level=CLIENT_IDENTIFICATION_LEVEL,
                    )
                    AuditEvent.objects.using(self._using).create(
                        actor=actor,
                        action="titansign.client_counter_session_issued",
                        target_type="signature_session",
                        target_id=str(issued.scope.session_id),
                        metadata={
                            "request_id": str(req.pk),
                            "revision_id": str(req.revision_id),
                            "participant_id": str(participant.pk),
                            "session_id": str(issued.scope.session_id),
                            "document_id": str(doc.pk),
                            "dossier_id": str(draft.pk),
                            "assisted_by_actor_ref": actor_ref,
                            "client_signer_ref": signer_ref,
                            "client_customer_id": client_confirmation["customer_id"],
                            "client_customer_display_name": customer_display_name,
                            "client_signer_name": normalized_signer_name,
                            "client_signer_capacity": client_confirmation["signer_capacity"],
                            "identification_level": CLIENT_IDENTIFICATION_LEVEL,
                            "counter_identity_sha256": counter_identity_sha,
                            "consent_version": policy.consent_version,
                            "consent_sha256": consent_sha256,
                        },
                    )
                return CaptureChallengeResponse(
                    session_id=issued.scope.session_id,
                    document_sha256=issued.scope.document_sha256,
                    challenge=issued.token,
                    consent_text=consent_text,
                    consent_version=policy.consent_version,
                    consent_sha256=consent_sha256,
                    participant_role=participant.role,
                    signer_ref=signer_ref,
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
    ) -> VisualSubmissionOutcome:
        from apps.audit.models import AuditEvent
        from apps.signatures.erp_sync_adapter import _load_canonical_revision_by_id
        from apps.signatures.lifecycle import RequestState, require_request_transition
        from apps.signatures.models import (
            SignatureConsumptionReceipt,
            SignatureParticipant,
            SignatureRecord,
            SignatureRequest,
            SignatureSession,
        )
        from apps.signatures.native_finalization import (
            _load_existing_completed_result,
            all_required_participants_staged,
            finalize_native_signature_request,
            load_and_verify_client_counter_identity,
        )
        from apps.signatures.native_visual_record import stage_native_visual_record

        schema = _runtime_schema()
        tenant_id = _runtime_tenant_id()
        key_provider = build_runtime_evidence_key_provider()
        with transaction.atomic(using=self._using):
            with _titansign_search_path(schema=schema, using=self._using):
                # F03 canonical global lock order (matches finalize & ERP-SYNC services):
                # Draft -> DocumentInstance -> SignatureRequest -> SignatureParticipant -> Session
                ids = (
                    SignatureSession.objects.using(self._using)
                    .filter(pk=session_id)
                    .values_list(
                        "participant__request_id",
                        "participant_id",
                        "participant__request__revision_id",
                    )
                    .first()
                )
                if ids is None:
                    raise SignatureLifecycleError("signature_challenge_invalid")
                req_id, participant_id, revision_id = ids
                rev = _load_canonical_revision_by_id(
                    schema=schema,
                    tenant_id=tenant_id,
                    revision_id=revision_id,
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

                actor_ref, signer_ref, draft, doc = self._authorize_capture_participant(
                    schema=schema,
                    tenant_id=tenant_id,
                    actor=actor,
                    req=req,
                    participant=participant,
                    rev=rev,
                    draft=draft,
                    doc=doc,
                    require_client_confirmation=False,
                )
                policy, page_count = self._resolve_request_policy_and_pages(
                    schema=schema, tenant_id=tenant_id, req=req
                )
                _, expected_consent_sha = consent_for_role(
                    participant.role, consent_version=policy.consent_version
                )
                if not isinstance(consent_sha256, str) or not hmac.compare_digest(
                    consent_sha256, expected_consent_sha
                ):
                    raise SignatureLifecycleError("signature_consent_required")

                verified_counter_identity = None
                if participant.role == "client":
                    verified_counter_identity = load_and_verify_client_counter_identity(
                        session_id=session.pk,
                        request_id=req.pk,
                        revision_id=req.revision_id,
                        participant_id=participant.pk,
                        expected_signer_ref=signer_ref,
                        expected_customer_id=str(draft.customer.pk),
                        using=self._using,
                    )
                    if not hmac.compare_digest(
                        actor_ref, verified_counter_identity.assisted_by_actor_ref
                    ):
                        raise SignatureLifecycleError("signature_employee_access_denied")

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

                # Idempotent retry if this exact session was already consumed with the same key.
                if session.state == "consumed":
                    from apps.signatures.challenge import verify_challenge
                    from apps.signatures.native_visual_submission import parse_visual_submission

                    verify_challenge(scope, token, session.challenge_digest)
                    parsed = parse_visual_submission(body, scope=scope)
                    receipt = (
                        SignatureConsumptionReceipt.objects.using(self._using)
                        .filter(session=session, idempotency_key=idempotency_key)
                        .first()
                    )
                    if receipt is None:
                        raise SignatureLifecycleError("signature_session_not_consumable")
                    record = (
                        SignatureRecord.objects.using(self._using).filter(receipt=receipt).first()
                    )
                    if record is None or not hmac.compare_digest(
                        record.artifact_sha256, parsed.submission_sha256
                    ):
                        raise SignatureLifecycleError("signature_session_not_consumable")
                    if req.state == RequestState.COMPLETED.value:
                        existing = _load_existing_completed_result(
                            schema=schema,
                            request=req,
                            pdf_store=self._pdf_store,
                            using=self._using,
                        )
                        if existing is not None:
                            return VisualSubmissionOutcome(
                                evidence_id=record.evidence_id,
                                state="completed",
                                finalization=VisualSubmissionFinalizationSummary(
                                    request_id=existing.request_id,
                                    original_pdf_sha256=existing.original_pdf_sha256,
                                    signed_pdf_sha256=existing.signed_pdf_sha256,
                                    manifest_sha256=existing.manifest_sha256,
                                    outbox_event_id=existing.outbox_event_id,
                                    projection_status=existing.projection_status,
                                    signature_mode=existing.signature_mode,
                                ),
                            )
                    return VisualSubmissionOutcome(evidence_id=record.evidence_id, state="staged")

                now = timezone.now()
                accepted_at = now if now >= session.created_at else session.created_at
                acceptance = ConsentAcceptance(
                    scope=scope,
                    policy_sha256=req.policy_sha256,
                    version=policy.consent_version,
                    text_sha256=expected_consent_sha,
                    locale="fr-MG",
                    actor_ref=actor_ref,
                    signer_ref=signer_ref,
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
                    consent_text_sha256=expected_consent_sha,
                    consent_locale="fr-MG",
                    evidence_id=uuid4(),
                    key_provider=key_provider,
                    using=self._using,
                )

                persisted_receipt = SignatureConsumptionReceipt.objects.using(self._using).get(
                    pk=session.pk
                )
                consent_audit_meta: dict[str, object] = {
                    "request_id": str(req.pk),
                    "revision_id": str(req.revision_id),
                    "participant_id": str(participant.pk),
                    "session_id": str(session.pk),
                    "role": participant.role,
                    "actor_ref": actor_ref,
                    "signer_ref": signer_ref,
                    "evidence_id": str(ref.evidence_id),
                    "consent_version": policy.consent_version,
                    "consent_text_sha256": expected_consent_sha,
                    "consent_locale": "fr-MG",
                    "accepted_at_iso": accepted_at.astimezone(UTC).isoformat(
                        timespec="microseconds"
                    ),
                    "receipt_consent_sha256": persisted_receipt.consent_sha256,
                }
                if verified_counter_identity is not None:
                    consent_audit_meta.update(
                        {
                            "client_customer_id": verified_counter_identity.customer_id,
                            "client_customer_display_name": (
                                verified_counter_identity.customer_display_name
                            ),
                            "client_signer_name": verified_counter_identity.signer_name,
                            "client_signer_capacity": verified_counter_identity.signer_capacity,
                            "assisted_by_actor_ref": (
                                verified_counter_identity.assisted_by_actor_ref
                            ),
                            "identification_level": verified_counter_identity.identification_level,
                            "counter_identity_sha256": (
                                verified_counter_identity.counter_identity_sha256
                            ),
                        }
                    )
                AuditEvent.objects.using(self._using).create(
                    actor=actor,
                    action="titansign.session_consent_recorded",
                    target_type="signature_session",
                    target_id=str(session.pk),
                    metadata=consent_audit_meta,
                )

                # Autonomous finalization when ALL required participants have staged proofs;
                # otherwise mark PARTIALLY_SIGNED and return `staged` (never claim finished early).
                if all_required_participants_staged(
                    tenant_id=tenant_id, request_id=req.pk, using=self._using
                ):
                    finalized = finalize_native_signature_request(
                        schema=schema,
                        tenant_id=tenant_id,
                        request_id=req.pk,
                        actor=actor,
                        key_provider=key_provider,
                        pdf_store=self._pdf_store,
                        auto_project=True,
                        expected_consent_sha_by_role=expected_consent_sha_by_role_for_policy(
                            policy
                        ),
                        using=self._using,
                    )
                    return VisualSubmissionOutcome(
                        evidence_id=ref.evidence_id,
                        state="completed",
                        finalization=VisualSubmissionFinalizationSummary(
                            request_id=finalized.request_id,
                            original_pdf_sha256=finalized.original_pdf_sha256,
                            signed_pdf_sha256=finalized.signed_pdf_sha256,
                            manifest_sha256=finalized.manifest_sha256,
                            outbox_event_id=finalized.outbox_event_id,
                            projection_status=finalized.projection_status,
                            signature_mode=finalized.signature_mode,
                        ),
                    )

                if req.state == RequestState.IN_PROGRESS.value:
                    next_state = require_request_transition(
                        RequestState.IN_PROGRESS, RequestState.PARTIALLY_SIGNED
                    )
                    req.state = next_state.value
                    req.save(using=self._using, update_fields=["state"])

                return VisualSubmissionOutcome(evidence_id=ref.evidence_id, state="staged")
