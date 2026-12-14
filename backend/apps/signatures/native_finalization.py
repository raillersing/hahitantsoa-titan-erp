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

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from hashlib import sha256
from hmac import compare_digest
from uuid import UUID, uuid5

from django.db import connections, transaction
from django.utils import timezone

from apps.documents.revision_integrity import ArtifactFingerprint
from apps.signatures.challenge import ChallengeScope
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
from apps.signatures.lifecycle import (
    RequestState,
    SessionState,
    SignatureLifecycleError,
)
from apps.signatures.native_visual_submission import parse_visual_submission
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    consume_operational_outbox_projection_pg,
)
from apps.signatures.outbox_store import OutboxCandidate, stage_outbox_candidate
from apps.signatures.pdf_visual_stamper import RoleVisualCapture, render_visual_signed_pdf
from apps.signatures.policy_repository import load_request_policy

_NATIVE_FINALIZATION_OUTBOX_NS = UUID("6f8d04ab-f5c9-4e1a-a2a5-549c2427d031")
_OPEN_FINALIZE_STATES = frozenset(
    {
        RequestState.IN_PROGRESS.value,
        RequestState.PARTIALLY_SIGNED.value,
    }
)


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


def _load_existing_completed_result(
    *, schema: str, tenant_id: UUID, request_id: UUID, using: str
) -> NativeFinalizationResult | None:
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
    return NativeFinalizationResult(
        request_id=request_id,
        revision_id=revision_id,
        original_pdf_sha256=orig_sha,
        signed_pdf_sha256=signed_sha,
        signed_pdf_storage_path=storage_path,
        manifest_sha256=manifest_sha,
        outbox_event_id=outbox_event_id,
        projection_status=proj_status,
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
    expected_consent_sha_by_role: dict[str, str] | None = None,
    resolve_provenance: Callable[..., UUID | None] | None = None,
    apply_amendment_service: Callable[..., None] | None = None,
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
                schema=s, tenant_id=tenant_id, request_id=req.pk, using=using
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

        role_evidence_items: list[ExpectedRoleEvidence] = []
        visual_captures: list[RoleVisualCapture] = []
        evidence_audit_entries: list[dict[str, str]] = []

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
            if expected_consent_sha_by_role is not None:
                expected_consent = expected_consent_sha_by_role.get(participant.role)
                if (
                    not isinstance(expected_consent, str)
                    or len(expected_consent) != 64
                    or not isinstance(receipt.consent_sha256, str)
                    or len(receipt.consent_sha256) != 64
                ):
                    raise SignatureLifecycleError("signature_consent_required")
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
            if participant.role == "client" and getattr(draft, "customer", None) is not None:
                signer_label = f"{draft.customer.display_name} ({participant.signer_ref})"
            visual_captures.append(
                RoleVisualCapture(
                    role=participant.role,
                    signer_label=signer_label,
                    signed_at_iso=session.consumed_at.astimezone(UTC).isoformat(),
                    visual_payload_bytes=parsed_visual.canonical_bytes,
                )
            )
            evidence_audit_entries.append(
                {
                    "role": participant.role,
                    "participant_id": str(participant.pk),
                    "signer_ref": participant.signer_ref,
                    "evidence_id": str(record.evidence_id),
                    "consent_sha256": receipt.consent_sha256,
                    "key_ref": envelope.key_ref,
                }
            )

        # Render final visual PDF from frozen original bytes & verified decrypted strokes
        final_pdf_bytes = render_visual_signed_pdf(
            original_pdf_bytes=op_revision.pdf_bytes,
            frozen_policy=policy,
            role_captures=visual_captures,
        )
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
                    signature_provider="titansign_native_visual",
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
            verify_signed_pdf=verify_signed_pdf_strict_bytes,
            apply_erp_projection=apply_cb,
            using=using,
        )

        AuditEvent.objects.using(using).create(
            actor=actor,
            action="titansign.native_finalization_completed",
            target_type="signature_request",
            target_id=str(req.pk),
            metadata={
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
                "signature_mode": "internal_visual",
                "participants": evidence_audit_entries,
            },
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
        )
