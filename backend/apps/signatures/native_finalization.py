"""Autonomous internal visual signature finalization & durable outbox projection (LOT C & D).

Connects existing TitanSign Core components into one atomic, idempotent pipeline:
  frozen policy -> all required participants' consumed sessions & receipts ->
  decrypted verified `SignatureEvidenceEnvelope`s -> `render_visual_signed_pdf` ->
  immutable private storage (`pdf_artifact_key`) -> `FinalizationBinding` &
  `finalization_manifest` -> `stage_outbox_candidate` -> `COMPLETED` ->
  `consume_operational_outbox_projection_pg` -> `project_erp_signed_document_atomic`
  -> durable receipt + `AuditEvent`.

Strict invariants:
- Never reconstructs policy from live catalogue; always reads frozen `load_request_policy`.
- Never finalizes unless EVERY role required by `frozen_policy.ordered_roles` has a
  consumed session, valid consent receipt, and decryptable verified visual envelope.
- Idempotent under retry and concurrent finalization attempts (`FOR UPDATE` lock +
  deterministic `outbox_event_id`).
- Never declares `PROJECTED` unless the real ERP-SYNC projection committed cleanly.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from hmac import compare_digest
from uuid import UUID, uuid5

from django.db import connections, transaction
from django.utils import timezone

from apps.documents.revision_integrity import ArtifactFingerprint
from apps.signatures.challenge import ChallengeScope
from apps.signatures.consent import ConsentAcceptance, consent_fingerprint
from apps.signatures.erp_sync_adapter import (
    PrivatePDFStore,
    _assert_provenance_matches,
    _default_erp_sync_provenance_resolver,
    _load_operational_revision_with_bytes,
    _lock_document_orm,
    _lock_dossier_orm,
    _lock_logistics_handover_event_orm,
    _mark_outbox_delivered_in_tx,
    _persisted_capabilities,
    _require_dossier_write_actor,
    _transition_request_to_completed,
    _validated_schema,
    project_erp_signed_document_atomic,
    verify_signed_pdf_strict_bytes,
)
from apps.signatures.evidence_keys import EvidenceKeyProvider
from apps.signatures.evidence_storage import read_staged_evidence
from apps.signatures.final_document_readback import PDFArtifactRef, pdf_artifact_key
from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
)
from apps.signatures.idempotency import completion_fingerprint
from apps.signatures.lifecycle import (
    RequestState,
    SessionState,
    SignatureLifecycleError,
)
from apps.signatures.models import SignatureRequest
from apps.signatures.native_visual_submission import parse_visual_submission
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    consume_operational_outbox_projection_pg,
)
from apps.signatures.outbox_store import OutboxCandidate, stage_outbox_candidate
from apps.signatures.pdf_visual_stamper import RoleVisualCapture, render_visual_signed_pdf
from apps.signatures.policy_repository import load_request_policy
from apps.signatures.trust.pades_signer import (
    assert_pdf_has_no_embedded_signatures,
    seal_pdf_pades_bb,
)
from apps.signatures.trust.pyhanko_verifier import make_strict_pyhanko_callback
from apps.signatures.trust.signer_provider import (
    PDFSignerProvider,
    build_runtime_pdf_signer_provider,
    load_runtime_trust_roots_pem,
)

_NATIVE_FINALIZATION_OUTBOX_NS = UUID("6f8d04ab-f5c9-4e1a-a2a5-549c2427d031")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
CLIENT_IDENTIFICATION_LEVEL = "counter_operator_verified_reference"
REMOTE_CLIENT_IDENTIFICATION_LEVEL = "remote_invitation_otp_verified"
ALLOWED_CLIENT_IDENTIFICATION_LEVELS = frozenset(
    {CLIENT_IDENTIFICATION_LEVEL, REMOTE_CLIENT_IDENTIFICATION_LEVEL}
)
CLIENT_SIGNER_CAPACITY_LABELS: dict[str, str] = {
    "client_signatory": "Signataire client",
    "authorized_representative": "Représentant autorisé",
    "legal_representative": "Représentant légal",
}
_OPEN_FINALIZE_STATES = frozenset(
    {
        RequestState.IN_PROGRESS.value,
        RequestState.PARTIALLY_SIGNED.value,
    }
)


@dataclass(frozen=True, slots=True)
class VerifiedClientCounterIdentity:
    """Server-verified counter-assisted client signer identity (never independent auth/QES)."""

    request_id: UUID
    revision_id: UUID
    participant_id: UUID
    session_id: UUID
    customer_id: str
    customer_display_name: str
    signer_name: str
    signer_capacity: str
    assisted_by_actor_ref: str
    identification_level: str
    counter_identity_sha256: str


def compute_counter_identity_sha256(
    *,
    request_id: str,
    revision_id: str,
    participant_id: str,
    session_id: str,
    customer_id: str,
    customer_display_name: str,
    signer_name: str,
    signer_capacity: str,
    assisted_by_actor_ref: str,
    identification_level: str = CLIENT_IDENTIFICATION_LEVEL,
) -> str:
    payload = json.dumps(
        [
            "titansign-counter-identity-v1",
            request_id,
            revision_id,
            participant_id,
            session_id,
            customer_id,
            customer_display_name,
            signer_name,
            signer_capacity,
            assisted_by_actor_ref,
            identification_level,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256(payload).hexdigest()


def load_and_verify_client_counter_identity(
    *,
    session_id: UUID,
    request_id: UUID,
    revision_id: UUID,
    participant_id: UUID,
    expected_signer_ref: str,
    expected_customer_id: str,
    using: str = "default",
) -> VerifiedClientCounterIdentity:
    """Load and cryptographically verify durable counter-assisted client identity for a session."""
    from apps.audit.models import AuditEvent

    event = (
        AuditEvent.objects.using(using)
        .filter(
            action__in=(
                "titansign.client_counter_session_issued",
                "titansign.client_remote_session_issued",
            ),
            target_type="signature_session",
            target_id=str(session_id),
        )
        .order_by("-created_at", "-id")
        .first()
    )
    if event is None or not isinstance(event.metadata, dict):
        raise SignatureLifecycleError("signature_employee_access_denied")
    meta = event.metadata
    signer_name = meta.get("client_signer_name")
    signer_capacity = meta.get("client_signer_capacity")
    assisted_by = meta.get("assisted_by_actor_ref")
    ident_level = meta.get("identification_level")
    stored_sha = meta.get("counter_identity_sha256")
    recorded_cust_name = meta.get("client_customer_display_name")
    if (
        meta.get("request_id") != str(request_id)
        or meta.get("revision_id") != str(revision_id)
        or meta.get("participant_id") != str(participant_id)
        or meta.get("client_signer_ref") != expected_signer_ref
        or meta.get("client_customer_id") != expected_customer_id
        or not isinstance(recorded_cust_name, str)
        or not recorded_cust_name.strip()
        or not isinstance(signer_name, str)
        or not 2 <= len(signer_name.strip()) <= 160
        or signer_capacity not in CLIENT_SIGNER_CAPACITY_LABELS
        or not isinstance(assisted_by, str)
        or not assisted_by.startswith("employee-")
        or ident_level not in ALLOWED_CLIENT_IDENTIFICATION_LEVELS
        or not isinstance(stored_sha, str)
        or not _HEX64.fullmatch(stored_sha)
    ):
        raise SignatureLifecycleError("signature_employee_access_denied")

    expected_sha = compute_counter_identity_sha256(
        request_id=str(request_id),
        revision_id=str(revision_id),
        participant_id=str(participant_id),
        session_id=str(session_id),
        customer_id=expected_customer_id,
        customer_display_name=recorded_cust_name,
        signer_name=signer_name,
        signer_capacity=signer_capacity,
        assisted_by_actor_ref=assisted_by,
        identification_level=ident_level,
    )
    if not compare_digest(expected_sha, stored_sha):
        raise SignatureLifecycleError("signature_employee_access_denied")

    return VerifiedClientCounterIdentity(
        request_id=request_id,
        revision_id=revision_id,
        participant_id=participant_id,
        session_id=session_id,
        customer_id=expected_customer_id,
        customer_display_name=recorded_cust_name,
        signer_name=signer_name,
        signer_capacity=signer_capacity,
        assisted_by_actor_ref=assisted_by,
        identification_level=ident_level,
        counter_identity_sha256=stored_sha,
    )


def _verify_session_consent_evidence(
    *,
    req,
    participant,
    session,
    receipt,
    scope: ChallengeScope,
    submission_sha256: str,
    consent_version: str,
    expected_consent_sha: str,
    expected_counter_identity_sha256: str | None,
    expected_assisted_by_actor_ref: str | None = None,
    using: str,
) -> dict[str, object]:
    """Cryptographically recompute and verify immutable consent & consumption receipt digests."""
    from apps.audit.models import AuditEvent

    if not isinstance(expected_consent_sha, str) or not _HEX64.fullmatch(expected_consent_sha):
        raise SignatureLifecycleError("signature_consent_required")
    if (
        not isinstance(receipt.consent_sha256, str)
        or not _HEX64.fullmatch(receipt.consent_sha256)
        or not isinstance(receipt.fingerprint, str)
        or not _HEX64.fullmatch(receipt.fingerprint)
    ):
        raise SignatureLifecycleError("signature_consent_required")

    consent_event = (
        AuditEvent.objects.using(using)
        .filter(
            action="titansign.session_consent_recorded",
            target_type="signature_session",
            target_id=str(session.pk),
        )
        .order_by("-created_at", "-id")
        .first()
    )
    if consent_event is None or not isinstance(consent_event.metadata, dict):
        raise SignatureLifecycleError("signature_consent_required")
    meta = consent_event.metadata
    actor_ref = meta.get("actor_ref")
    locale = meta.get("consent_locale")
    recorded_text_sha = meta.get("consent_text_sha256")
    recorded_receipt_consent = meta.get("receipt_consent_sha256")
    accepted_at_raw = meta.get("accepted_at_iso")

    if (
        meta.get("request_id") != str(req.pk)
        or meta.get("revision_id") != str(req.revision_id)
        or meta.get("participant_id") != str(participant.pk)
        or meta.get("role") != participant.role
        or meta.get("signer_ref") != participant.signer_ref
        or meta.get("consent_version") != consent_version
        or not isinstance(locale, str)
        or not locale
        or not isinstance(actor_ref, str)
        or not actor_ref
        or not isinstance(recorded_text_sha, str)
        or not compare_digest(recorded_text_sha, expected_consent_sha)
        or not isinstance(recorded_receipt_consent, str)
        or not compare_digest(recorded_receipt_consent, receipt.consent_sha256)
        or not isinstance(accepted_at_raw, str)
    ):
        raise SignatureLifecycleError("signature_consent_required")

    if expected_counter_identity_sha256 is not None:
        recorded_ci_sha = meta.get("counter_identity_sha256")
        if not isinstance(recorded_ci_sha, str) or not compare_digest(
            recorded_ci_sha, expected_counter_identity_sha256
        ):
            raise SignatureLifecycleError("signature_employee_access_denied")
    if expected_assisted_by_actor_ref is not None and not compare_digest(
        actor_ref, expected_assisted_by_actor_ref
    ):
        raise SignatureLifecycleError("signature_employee_access_denied")

    try:
        accepted_at = datetime.fromisoformat(accepted_at_raw)
    except ValueError:
        raise SignatureLifecycleError("signature_consent_required") from None

    acceptance = ConsentAcceptance(
        scope=scope,
        policy_sha256=req.policy_sha256,
        version=consent_version,
        text_sha256=expected_consent_sha,
        locale=locale,
        actor_ref=actor_ref,
        signer_ref=participant.signer_ref,
        accepted_at=accepted_at,
        accepted=True,
    )
    recomputed_consent_digest = consent_fingerprint(
        acceptance,
        scope=scope,
        policy_sha256=req.policy_sha256,
        version=consent_version,
        text_sha256=expected_consent_sha,
        locale=locale,
        signer_ref=participant.signer_ref,
        starts_at=session.created_at,
        ends_at=session.consumed_at,
    )
    if not compare_digest(recomputed_consent_digest, receipt.consent_sha256):
        raise SignatureLifecycleError("signature_consent_required")

    submission_fp = completion_fingerprint(scope, submission_sha256)
    expected_receipt_fp = sha256(
        f"titansign-consumption-v2:{submission_fp}:{recomputed_consent_digest}".encode("ascii")
    ).hexdigest()
    if not compare_digest(expected_receipt_fp, receipt.fingerprint):
        raise SignatureLifecycleError("signature_consent_required")

    return meta


@dataclass(frozen=True, slots=True)
class NativeFinalizationResult:
    request_id: UUID
    revision_id: UUID
    original_pdf_sha256: str
    signed_pdf_sha256: str
    signed_pdf_storage_path: str
    manifest_sha256: str
    outbox_event_id: UUID
    projection_status: str
    signature_mode: str = "internal_visual"
    pades_seal_applied: bool = False
    pades_cert_sha256: str | None = None
    pades_cert_subject: str | None = None


def _load_existing_completed_result(
    *, schema: str, request: SignatureRequest, pdf_store: PrivatePDFStore, using: str
) -> NativeFinalizationResult | None:
    tenant_id, request_id = request.tenant_id, request.pk
    s = _validated_schema(schema)
    table = f'"{s}"."titansign_operational_projection_receipt"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT revision_id, original_pdf_sha256, signed_pdf_sha256,
                   manifest_sha256, outbox_event_id, projection_status
            FROM {table}
            WHERE tenant_id = %s AND request_id = %s
            ORDER BY created_at DESC
            LIMIT 1
            """,
            [tenant_id, request_id],
        )
        row = cursor.fetchone()
    if row is None:
        return None
    revision_id, orig_sha, signed_sha, manifest_sha, outbox_event_id, proj_status = row
    storage_path = f"titansign/{tenant_id}/{revision_id}/{request_id}/final/{signed_sha}.pdf"
    from apps.audit.models import AuditEvent

    audit_ev = (
        AuditEvent.objects.using(using)
        .filter(
            action="titansign.native_finalization_completed",
            target_type="signature_request",
            target_id=str(request_id),
        )
        .order_by("-created_at")
        .first()
    )
    meta = audit_ev.metadata if audit_ev and isinstance(audit_ev.metadata, dict) else {}
    sig_mode = str(meta.get("signature_mode") or "internal_visual")
    pades_meta = meta.get("pades_seal") if isinstance(meta.get("pades_seal"), dict) else {}
    if revision_id != request.revision_id or not compare_digest(orig_sha, request.document_sha256):
        raise SignatureLifecycleError("signature_operational_finalization_conflict")
    original = _load_operational_revision_with_bytes(
        schema=schema, tenant_id=tenant_id, revision_id=revision_id, using=using
    )
    try:
        signed_bytes = pdf_store.read_bytes(storage_path)
    except Exception:
        raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
    if (
        not compare_digest(original.pdf_sha256, orig_sha)
        or type(signed_bytes) is not bytes
        or not compare_digest(sha256(signed_bytes).hexdigest(), signed_sha)
    ):
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    policy, _ = load_request_policy(tenant_id=tenant_id, request_id=request_id, using=using)
    if policy.pades_seal_required or sig_mode == "internal_visual_pades_b_b":
        verify = make_strict_pyhanko_callback(trust_roots_pem=load_runtime_trust_roots_pem())
        verify(original.pdf_bytes, signed_bytes, original, None)

    return NativeFinalizationResult(
        request_id=request_id,
        revision_id=revision_id,
        original_pdf_sha256=orig_sha,
        signed_pdf_sha256=signed_sha,
        signed_pdf_storage_path=storage_path,
        manifest_sha256=manifest_sha,
        outbox_event_id=outbox_event_id,
        projection_status=proj_status,
        signature_mode=sig_mode,
        pades_seal_applied=(sig_mode == "internal_visual_pades_b_b"),
        pades_cert_sha256=pades_meta.get("cert_sha256"),
        pades_cert_subject=pades_meta.get("cert_subject"),
    )


def all_required_participants_staged(
    *, tenant_id: UUID, request_id: UUID, using: str = "default"
) -> bool:
    """Check whether EVERY required role in the frozen policy has a consumed session & envelope."""
    from apps.signatures.models import (
        SignatureEvidenceEnvelope,
        SignatureParticipant,
        SignatureRequest,
    )

    req = SignatureRequest.objects.using(using).filter(pk=request_id, tenant_id=tenant_id).first()
    if req is None:
        return False
    policy, _ = load_request_policy(tenant_id=tenant_id, request_id=req.pk, using=using)
    required_roles = [rule.role for rule in policy.ordered_roles]
    participants = list(
        SignatureParticipant.objects.using(using).filter(request=req).order_by("position")
    )
    if [p.role for p in participants] != required_roles:
        return False
    for participant in participants:
        has_envelope = (
            SignatureEvidenceEnvelope.objects.using(using)
            .filter(
                record__receipt__session__participant=participant,
                record__receipt__session__state=SessionState.CONSUMED.value,
                record__receipt__session__consumed_at__isnull=False,
            )
            .exists()
        )
        if not has_envelope:
            return False
    return True


def finalize_native_signature_request(
    *,
    schema: str,
    tenant_id: UUID,
    request_id: UUID,
    actor: object,
    key_provider: EvidenceKeyProvider,
    pdf_store: PrivatePDFStore,
    auto_project: bool = True,
    expected_consent_sha_by_role: Mapping[str, str] | None = None,
    resolve_provenance: Callable[..., UUID | None] | None = None,
    apply_amendment_service: Callable[..., None] | None = None,
    signer_provider: PDFSignerProvider | None = None,
    using: str = "default",
) -> NativeFinalizationResult:
    """Atomically finalize a complete internal visual signature request and project to ERP-SYNC.

    Caller MUST have configured PostgreSQL `search_path` to `"<schema>", public` inside
    the active atomic transaction (or this function runs inside `transaction.atomic`).
    """
    from apps.audit.models import AuditEvent
    from apps.signatures.models import (
        SignatureEvidenceEnvelope,
        SignatureParticipant,
        SignatureRequest,
    )

    s = _validated_schema(schema)
    _, caps = _persisted_capabilities(actor)
    if not (caps.get("canSensitiveWrite") or caps.get("canOperateLogistics")):
        raise SignatureLifecycleError("signature_employee_access_denied")

    with transaction.atomic(using=using):
        # Resolve target coordinates non-lockingly so we enforce canonical lock order
        # (Draft -> Document -> SignatureRequest) and object-level RBAC BEFORE any
        # state inspection or idempotent completed-result disclosure.
        req_meta = (
            SignatureRequest.objects.using(using)
            .filter(pk=request_id, tenant_id=tenant_id)
            .values("revision_id")
            .first()
        )
        if req_meta is None:
            raise SignatureLifecycleError("signature_operational_target_invalid")

        op_revision = _load_operational_revision_with_bytes(
            schema=s, tenant_id=tenant_id, revision_id=req_meta["revision_id"], using=using
        )
        target = op_revision.target
        draft = _lock_dossier_orm(
            activity=target.activity, dossier_id=target.dossier_id, using=using
        )
        doc = _lock_document_orm(
            activity=target.activity,
            dossier_id=target.dossier_id,
            document_id=target.document_id,
            using=using,
        )
        _require_dossier_write_actor(actor, document_type=doc.document_type)

        req = (
            SignatureRequest.objects.using(using)
            .select_for_update()
            .filter(pk=request_id, tenant_id=tenant_id)
            .first()
        )
        if req is None:
            raise SignatureLifecycleError("signature_operational_target_invalid")

        # Idempotent replay if already completed (strictly after object-level RBAC)
        if req.state == RequestState.COMPLETED.value:
            existing = _load_existing_completed_result(
                schema=s, request=req, pdf_store=pdf_store, using=using
            )
            if existing is None:
                raise SignatureLifecycleError("signature_operational_finalization_conflict")
            return existing

        now = timezone.now()
        if req.state not in _OPEN_FINALIZE_STATES or req.expires_at <= now:
            raise SignatureLifecycleError("signature_request_not_open")

        policy, page_count = load_request_policy(
            tenant_id=tenant_id, request_id=req.pk, using=using
        )
        if not compare_digest(op_revision.pdf_sha256, req.document_sha256):
            raise SignatureLifecycleError("signature_operational_target_invalid")
        if doc.valid_until is not None and doc.valid_until.astimezone(UTC) <= now.astimezone(UTC):
            raise SignatureLifecycleError("signature_revision_obsolete")
        if not isinstance(doc.pdf_content_checksum, str) or not compare_digest(
            doc.pdf_content_checksum, op_revision.pdf_sha256
        ):
            raise SignatureLifecycleError("signature_revision_obsolete")

        provenance_fn = resolve_provenance or _default_erp_sync_provenance_resolver
        effective_app_id = provenance_fn(draft=draft, document=doc, using=using)
        _assert_provenance_matches(
            template_key=doc.template_key,
            effective_app_id=effective_app_id,
            bound_app_id=op_revision.application_id,
            document=doc,
        )
        if doc.document_type in ("delivery_note", "return_note"):
            if draft.status != "confirmed" or target.event_id is None:
                raise SignatureLifecycleError("signature_operational_target_invalid")
            event = _lock_logistics_handover_event_orm(
                activity=target.activity,
                dossier_id=target.dossier_id,
                document_id=target.document_id,
                document_type=doc.document_type,
                event_id=target.event_id,
                using=using,
            )
            if event.signature_received is not False or event.signature_status != "pending":
                raise SignatureLifecycleError("signature_operational_target_invalid")

        # Validate EVERY required role has a consumed session, consent, and decryptable envelope
        participants = list(
            SignatureParticipant.objects.using(using)
            .select_for_update()
            .filter(request=req)
            .order_by("position")
        )
        required_roles = [rule.role for rule in policy.ordered_roles]
        if [p.role for p in participants] != required_roles:
            raise SignatureLifecycleError("signature_finalization_incomplete")

        if not isinstance(expected_consent_sha_by_role, Mapping):
            raise SignatureLifecycleError("signature_consent_required")
        for req_role in required_roles:
            expected_sha = expected_consent_sha_by_role.get(req_role)
            if not isinstance(expected_sha, str) or not _HEX64.fullmatch(expected_sha):
                raise SignatureLifecycleError("signature_consent_required")

        role_evidence_items: list[ExpectedRoleEvidence] = []
        visual_captures: list[RoleVisualCapture] = []
        evidence_audit_entries: list[dict[str, object]] = []
        verified_client_signer_name = ""

        for participant in participants:
            envelope = (
                SignatureEvidenceEnvelope.objects.using(using)
                .select_related("record__receipt__session")
                .filter(
                    record__receipt__session__participant=participant,
                    record__receipt__session__state=SessionState.CONSUMED.value,
                    record__receipt__session__consumed_at__isnull=False,
                )
                .order_by("-created_at")
                .first()
            )
            if envelope is None:
                raise SignatureLifecycleError("signature_finalization_incomplete")
            record = envelope.record
            receipt = record.receipt
            session = receipt.session
            scope = ChallengeScope(
                session_id=session.pk,
                tenant_id=str(tenant_id),
                request_id=str(req.pk),
                revision_id=str(req.revision_id),
                participant_id=str(participant.pk),
                provider=session.provider,
                capabilities_sha256=session.capabilities_sha256,
                document_sha256=req.document_sha256,
            )
            decrypted_visual = read_staged_evidence(
                expected_scope=scope,
                expected_evidence_id=record.evidence_id,
                expected_policy_sha256=req.policy_sha256,
                expected_key_ref=envelope.key_ref,
                key_provider=key_provider,
                using=using,
            )
            # Re-verify canonical visual payload against exact session & document scope
            parsed_visual = parse_visual_submission(decrypted_visual, scope=scope)
            if not compare_digest(parsed_visual.submission_sha256, record.artifact_sha256):
                raise SignatureLifecycleError("signature_evidence_integrity_failed")

            # F02: Verify durable counter-assisted client identity BEFORE consent & PDF rendering
            counter_identity: VerifiedClientCounterIdentity | None = None
            if participant.role == "client":
                customer = getattr(draft, "customer", None)
                if customer is None:
                    raise SignatureLifecycleError("signature_employee_access_denied")
                counter_identity = load_and_verify_client_counter_identity(
                    session_id=session.pk,
                    request_id=req.pk,
                    revision_id=req.revision_id,
                    participant_id=participant.pk,
                    expected_signer_ref=participant.signer_ref,
                    expected_customer_id=str(customer.pk),
                    using=using,
                )
                verified_client_signer_name = counter_identity.signer_name

            # F01: Cryptographically re-verify role consent text SHA, frozen policy consent
            # version, consent_fingerprint, and SignatureConsumptionReceipt.fingerprint.
            expected_consent = expected_consent_sha_by_role[participant.role]
            consent_meta = _verify_session_consent_evidence(
                req=req,
                participant=participant,
                session=session,
                receipt=receipt,
                scope=scope,
                submission_sha256=parsed_visual.submission_sha256,
                consent_version=policy.consent_version,
                expected_consent_sha=expected_consent,
                expected_counter_identity_sha256=(
                    counter_identity.counter_identity_sha256
                    if counter_identity is not None
                    else None
                ),
                expected_assisted_by_actor_ref=(
                    counter_identity.assisted_by_actor_ref if counter_identity is not None else None
                ),
                using=using,
            )

            role_evidence_items.append(
                ExpectedRoleEvidence(
                    participant_id=participant.pk,
                    role=participant.role,
                    evidence_id=record.evidence_id,
                    manifest_sha256=record.manifest_sha256,
                    key_ref=envelope.key_ref,
                )
            )
            signer_label = participant.signer_ref
            caption_detail = ""
            if counter_identity is not None:
                cap_label = CLIENT_SIGNER_CAPACITY_LABELS[counter_identity.signer_capacity]
                signer_label = f"{counter_identity.signer_name} ({cap_label})"
                bounded_company = counter_identity.customer_display_name.strip()
                if len(bounded_company) > 48:
                    bounded_company = bounded_company[:45].rstrip() + "..."
                mode_caption = (
                    "Signé à distance (OTP vérifié — émis par "
                    f"{counter_identity.assisted_by_actor_ref})"
                    if counter_identity.identification_level == REMOTE_CLIENT_IDENTIFICATION_LEVEL
                    else f"Assisté au comptoir ({counter_identity.assisted_by_actor_ref})"
                )
                if (
                    counter_identity.signer_name.strip().casefold()
                    != counter_identity.customer_display_name.strip().casefold()
                ):
                    caption_detail = (
                        f"Pour {bounded_company} ({participant.signer_ref}) - {mode_caption}"
                    )
                else:
                    caption_detail = f"Client {participant.signer_ref} - {mode_caption}"
            visual_captures.append(
                RoleVisualCapture(
                    role=participant.role,
                    signer_label=signer_label,
                    signed_at_iso=session.consumed_at.astimezone(UTC).isoformat(),
                    visual_payload_bytes=parsed_visual.canonical_bytes,
                    caption_detail=caption_detail,
                )
            )
            audit_entry: dict[str, object] = {
                "role": participant.role,
                "participant_id": str(participant.pk),
                "session_id": str(session.pk),
                "actor_ref": consent_meta["actor_ref"],
                "signer_ref": participant.signer_ref,
                "evidence_id": str(record.evidence_id),
                "consent_version": policy.consent_version,
                "consent_text_sha256": expected_consent,
                "consent_sha256": receipt.consent_sha256,
                "key_ref": envelope.key_ref,
            }
            if counter_identity is not None:
                audit_entry.update(
                    {
                        "client_customer_id": counter_identity.customer_id,
                        "client_customer_display_name": counter_identity.customer_display_name,
                        "client_signer_name": counter_identity.signer_name,
                        "client_signer_capacity": counter_identity.signer_capacity,
                        "assisted_by_actor_ref": counter_identity.assisted_by_actor_ref,
                        "identification_level": counter_identity.identification_level,
                        "counter_identity_sha256": counter_identity.counter_identity_sha256,
                    }
                )
            evidence_audit_entries.append(audit_entry)

        # Refuse silently altering or re-stamping an already cryptographically signed PDF.
        assert_pdf_has_no_embedded_signatures(op_revision.pdf_bytes)

        # Render final visual PDF from frozen original bytes & verified decrypted strokes
        visual_pdf_bytes = render_visual_signed_pdf(
            original_pdf_bytes=op_revision.pdf_bytes,
            frozen_policy=policy,
            role_captures=visual_captures,
        )

        # LOT D/E: Optional or policy-required PAdES B-B organizational cryptographic seal.
        active_signer = None
        if policy.pades_seal_required:
            active_signer = signer_provider or build_runtime_pdf_signer_provider()
        if policy.pades_seal_required and active_signer is None:
            raise SignatureLifecycleError("signature_pades_signer_unavailable")

        pades_seal_applied = False
        pades_audit_meta: dict[str, object] | None = None
        signature_mode = "internal_visual"
        projection_provider_name = "titansign_native_visual"
        verify_cb = verify_signed_pdf_strict_bytes
        final_pdf_bytes = visual_pdf_bytes

        if active_signer is not None:
            seal_result = seal_pdf_pades_bb(
                visual_pdf_bytes,
                signer_provider=active_signer,
                tenant_id=str(tenant_id),
                reason=(
                    f"Scellement cryptographique organisationnel Ergon "
                    f"(PAdES B-B — {doc.template_key})"
                ),
            )
            final_pdf_bytes = seal_result.signed_pdf_bytes
            pades_seal_applied = True
            signature_mode = "internal_visual_pades_b_b"
            trust_roots = active_signer.trust_roots_for_tenant(tenant_id=str(tenant_id))
            pades_verify_cb = make_strict_pyhanko_callback(trust_roots_pem=trust_roots)

            def _verify_visual_and_pades(
                orig_bytes: bytes,
                signed_bytes: bytes,
                rev_obj: object,
                bind_obj: object,
            ) -> None:
                verify_signed_pdf_strict_bytes(orig_bytes, signed_bytes, rev_obj, bind_obj)
                pades_verify_cb(orig_bytes, signed_bytes, rev_obj, bind_obj)

            verify_cb = _verify_visual_and_pades
            pades_audit_meta = {
                "profile": "PAdES-B-B",
                "seal_scope": seal_result.metadata.seal_scope,
                "provider_kind": seal_result.metadata.provider_kind,
                "field_name": seal_result.field_name,
                "org_name": seal_result.metadata.org_name,
                "cert_subject": seal_result.metadata.cert_subject,
                "cert_issuer": seal_result.metadata.cert_issuer,
                "cert_serial_hex": seal_result.metadata.cert_serial_hex,
                "cert_sha256": seal_result.metadata.cert_sha256,
                "is_test_pki": seal_result.metadata.is_test_pki,
                "is_self_signed": seal_result.metadata.is_self_signed,
            }

        final_sha256 = sha256(final_pdf_bytes).hexdigest()
        artifact_ref = PDFArtifactRef(
            tenant_id=tenant_id,
            request_id=req.pk,
            revision_id=req.revision_id,
            kind="final",
            fingerprint=ArtifactFingerprint(
                sha256_hex=final_sha256, size_bytes=len(final_pdf_bytes)
            ),
        )
        final_storage_path = pdf_artifact_key(artifact_ref)

        # Write final PDF immutably to private storage with crash/retry idempotency check
        try:
            pdf_store.write_immutable(final_storage_path, final_pdf_bytes)
        except FileExistsError:
            try:
                existing_bytes = pdf_store.read_bytes(final_storage_path)
            except Exception:
                raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
            if (
                type(existing_bytes) is not bytes
                or len(existing_bytes) != len(final_pdf_bytes)
                or not compare_digest(sha256(existing_bytes).hexdigest(), final_sha256)
            ):
                raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
        except SignatureLifecycleError:
            raise
        except Exception:
            raise SignatureLifecycleError("signature_pdf_storage_unavailable") from None

        binding = FinalizationBinding(
            tenant_id=tenant_id,
            request_id=req.pk,
            revision_id=req.revision_id,
            original_sha256=op_revision.pdf_sha256,
            policy_sha256=req.policy_sha256,
            final_sha256=final_sha256,
            roles=tuple(role_evidence_items),
        )
        manifest_sha = finalization_manifest(binding)
        outbox_event_id = uuid5(
            _NATIVE_FINALIZATION_OUTBOX_NS, f"{tenant_id}:{req.pk}:{manifest_sha}"
        )
        candidate = OutboxCandidate(
            event_id=outbox_event_id,
            tenant_id=tenant_id,
            request_id=req.pk,
            revision_id=req.revision_id,
            original_sha256=op_revision.pdf_sha256,
            final_sha256=final_sha256,
            manifest_sha256=manifest_sha,
        )
        stage_outbox_candidate(candidate, schema=s, using=using)
        _transition_request_to_completed(req, using=using)

        apply_cb = None
        if auto_project:

            def _apply_projection(proj_receipt: OperationalFinalizationReceipt, alias: str) -> None:
                project_erp_signed_document_atomic(
                    schema=s,
                    receipt=proj_receipt,
                    actor=actor,
                    resolve_provenance=resolve_provenance,
                    apply_amendment_service=apply_amendment_service,
                    signed_document_storage_path=final_storage_path,
                    signed_pdf_bytes=final_pdf_bytes,
                    signature_provider=projection_provider_name,
                    signed_by_client_name=verified_client_signer_name,
                    using=alias,
                )
                _mark_outbox_delivered_in_tx(
                    schema=s,
                    event_id=candidate.event_id,
                    using=alias,
                )

            apply_cb = _apply_projection

        proj_rec = consume_operational_outbox_projection_pg(
            schema=s,
            revision=op_revision,
            binding=binding,
            candidate=candidate,
            signed_pdf_bytes=final_pdf_bytes,
            verify_signed_pdf=verify_cb,
            apply_erp_projection=apply_cb,
            using=using,
        )

        audit_meta: dict[str, object] = {
            "activity": target.activity,
            "dossier_id": str(target.dossier_id),
            "document_id": str(target.document_id),
            "revision_id": str(req.revision_id),
            "original_pdf_sha256": op_revision.pdf_sha256,
            "signed_pdf_sha256": final_sha256,
            "signed_pdf_storage_path": final_storage_path,
            "manifest_sha256": manifest_sha,
            "outbox_event_id": str(candidate.event_id),
            "projection_status": proj_rec.projection_status.value,
            "signature_mode": signature_mode,
            "participants": evidence_audit_entries,
        }
        if pades_audit_meta is not None:
            audit_meta["pades_seal"] = pades_audit_meta

        AuditEvent.objects.using(using).create(
            actor=actor,
            action="titansign.native_finalization_completed",
            target_type="signature_request",
            target_id=str(req.pk),
            metadata=audit_meta,
        )
        return NativeFinalizationResult(
            request_id=req.pk,
            revision_id=req.revision_id,
            original_pdf_sha256=op_revision.pdf_sha256,
            signed_pdf_sha256=final_sha256,
            signed_pdf_storage_path=final_storage_path,
            manifest_sha256=manifest_sha,
            outbox_event_id=candidate.event_id,
            projection_status=proj_rec.projection_status.value,
            signature_mode=signature_mode,
            pades_seal_applied=pades_seal_applied,
            pades_cert_sha256=(
                str(pades_audit_meta["cert_sha256"]) if pades_audit_meta is not None else None
            ),
            pades_cert_subject=(
                str(pades_audit_meta["cert_subject"]) if pades_audit_meta is not None else None
            ),
        )
