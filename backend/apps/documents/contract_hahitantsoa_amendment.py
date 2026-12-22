"""Prepare and apply the exact signed Hahitantsoa amendment candidate."""

from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.documents.contract_amendment_common import (
    assert_effective_amendment_base,
    effective_amendment_receipt,
    persist_amendment_lines,
    revise_proforma_after_amendment,
    validate_amendment_finance,
)
from apps.documents.contract_revision_application import inspect_application_candidate
from apps.documents.contract_revision_binding import _generate_bound_proposal, _verify_bound_chain
from apps.documents.contract_revision_proposals import read_proposal_chain
from apps.documents.contract_revision_render import _json_value
from apps.documents.contract_revision_snapshot import capture_locked_business_snapshot
from apps.documents.contract_scan_review import resolve_approved_paper_scan
from apps.documents.models import (
    ContractRevisionApplication,
    ContractRevisionProposal,
    DocumentInstance,
)
from apps.documents.runtime import _build_hahitantsoa_contract_runtime_context
from apps.documents.services import (
    create_document_instance_from_hahitantsoa_event_draft,
    revise_hahitantsoa_preparation_document_for_amendment,
)
from apps.hahitantsoa.contract_amendment_candidate import (
    APPLICATION_FIELDS,
    plan_hahitantsoa_amendment,
)
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftAmendmentRequest
from apps.hahitantsoa.services import _replace_hahitantsoa_availability_blocks
from apps.identity.authorization import require_reservation_sensitive_actor

SCOPE = "hahitantsoa"


@transaction.atomic
def prepare_hahitantsoa_signed_amendment(
    *, dossier_id, request_id, actor, corrective: bool = False, preparation_operation=None
):
    require_reservation_sensitive_actor(actor=actor)
    draft = HahitantsoaEventDraft.objects.select_for_update().get(pk=dossier_id)
    receipt = effective_amendment_receipt(scope=SCOPE, draft=draft)
    _, root_id, period = _verify_bound_chain(
        scope=SCOPE,
        draft=draft,
        owner_field="hahitantsoa_event_draft_id",
        proposal=receipt.proposal,
    )
    if period != (draft.start_at, draft.end_at):
        raise ValueError("The dossier period differs from the effective contract.")
    candidate = plan_hahitantsoa_amendment(
        draft=draft, request_id=request_id, corrective=corrective
    )
    assert_effective_amendment_base(scope=SCOPE, draft=draft, receipt=receipt, candidate=candidate)
    if receipt.revision_number >= 32767:
        raise ValueError("Amendment sequence limit reached.")
    document = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract_amendment.v1",
        actor=actor,
        notes=f"Avenant : {candidate.request['reason']}. {candidate.request['notes']}".strip(),
        amendment_sequence=receipt.revision_number,
        amendment_source_document_id=root_id,
    )
    document.document_reference = f"{document.document_reference}-{document.pk.hex[:8]}"
    document.save(update_fields=["document_reference", "updated_at"])
    return _generate_bound_proposal(
        scope=SCOPE,
        draft=draft,
        document=document,
        actor=actor,
        predecessor=receipt.proposal,
        candidate=candidate,
        preparation_operation=preparation_operation,
    )


def prepare_hahitantsoa_corrective_amendment(*, dossier_id, request_id, actor):
    """Explicit post-billing/post-dispatch corrective amendment preparation for Hahitantsoa."""
    return prepare_hahitantsoa_signed_amendment(
        dossier_id=dossier_id, request_id=request_id, actor=actor, corrective=True
    )


@transaction.atomic
def apply_hahitantsoa_approved_amendment(
    *,
    dossier_id,
    proposal_id,
    review_id,
    operation_id,
    actor,
):
    require_reservation_sensitive_actor(actor=actor)
    draft = HahitantsoaEventDraft.objects.select_for_update().get(pk=dossier_id)
    proposal = ContractRevisionProposal.objects.get(pk=proposal_id, hahitantsoa_event_draft=draft)
    if proposal.revision_number <= 1:
        raise ValueError("An amendment proposal is required.")
    claims, signed_bytes = resolve_approved_paper_scan(
        scope=SCOPE, dossier_id=draft.pk, proposal_id=proposal.pk, review_id=review_id, actor=actor
    )
    return apply_hahitantsoa_verified_amendment(
        dossier_id=dossier_id,
        proposal_id=proposal_id,
        verified_claims=claims,
        signed_pdf_bytes=signed_bytes,
        operation_id=operation_id,
        actor=actor,
    )


@transaction.atomic
def apply_hahitantsoa_verified_amendment(
    *,
    dossier_id,
    proposal_id,
    verified_claims,
    signed_pdf_bytes,
    operation_id,
    actor,
):
    """Apply a verified Hahitantsoa amendment from trusted server claims and PDF bytes."""
    require_reservation_sensitive_actor(actor=actor)
    draft = HahitantsoaEventDraft.objects.select_for_update().get(pk=dossier_id)
    proposal = ContractRevisionProposal.objects.get(pk=proposal_id, hahitantsoa_event_draft=draft)
    if proposal.revision_number <= 1:
        raise ValueError("An amendment proposal is required.")
    claims = verified_claims
    signed_bytes = signed_pdf_bytes
    result = inspect_application_candidate(
        scope=SCOPE,
        dossier_id=draft.pk,
        proposal_id=proposal.pk,
        operation_id=operation_id,
        verified_claims=claims,
        signed_pdf_bytes=signed_bytes,
        actor=actor,
    )
    if result["disposition"] == "recorded_replay":
        return ContractRevisionApplication.objects.get(
            pk=result["receipt_id"], hahitantsoa_event_draft=draft
        )
    current = effective_amendment_receipt(scope=SCOPE, draft=draft)
    if current.proposal_id != proposal.predecessor_id:
        raise ValueError("The amendment predecessor is no longer effective.")
    chain = read_proposal_chain(scope=SCOPE, dossier_id=draft.pk, proposal=proposal)
    content = chain[-1]["content"]
    request_data = content.get("amendment_request")
    if not isinstance(request_data, dict) or not request_data.get("request_id"):
        raise ValueError("Amendment lacks a signed candidate request.")
    is_corrective = request_data.get("amendment_mode") == "corrective"
    candidate = plan_hahitantsoa_amendment(
        draft=draft, request_id=request_data["request_id"], corrective=is_corrective
    )
    assert_effective_amendment_base(scope=SCOPE, draft=draft, receipt=current, candidate=candidate)
    base_changed = candidate.base_snapshot != content.get("amendment_base_snapshot")
    if candidate.request != request_data or base_changed:
        raise ValueError("The signed amendment request or its base has changed.")
    capture = content["render_capture"]
    snapshot = capture_locked_business_snapshot(
        scope=SCOPE,
        draft=candidate.draft,
        lines=candidate.lines,
        capture=capture,
        revision=proposal.revision_number,
        predecessor_sha256=current.proposal.content_sha256,
    )
    if snapshot != content.get("business_snapshot"):
        raise ValueError("Current amendment data differs from the signed proposal.")
    validate_amendment_finance(draft, candidate, corrective=is_corrective)
    document = DocumentInstance.objects.select_for_update().get(
        pk=claims["document_id"], hahitantsoa_event_draft=draft
    )
    if document.valid_until is not None and document.valid_until <= timezone.now():
        raise ValueError("The amendment has expired.")
    build_context = _build_hahitantsoa_contract_runtime_context
    context = build_context(document_instance=document, candidate=candidate)
    live_render = _json_value(context)["event_draft"]
    signed_render = capture["context"]["context"]["event_draft"]
    for field in ("access_schedule", "article_3_access_text", "contract_validity_days"):
        if live_render[field] != signed_render[field]:
            raise ValueError("Selected contractual terms have changed.")
    persist_amendment_lines(scope=SCOPE, draft=draft, candidate=candidate, actor=actor)
    for field in APPLICATION_FIELDS:
        setattr(draft, field, getattr(candidate.draft, field))
    draft.updated_by = actor
    draft.full_clean()
    draft.save(update_fields=[*APPLICATION_FIELDS, "updated_by", "updated_at"])
    if draft.status == "confirmed":
        _replace_hahitantsoa_availability_blocks(
            event_draft=draft,
            lines=candidate.lines,
            start_at=draft.start_at,
            end_at=draft.end_at,
            actor=actor,
        )
    request = HahitantsoaEventDraftAmendmentRequest.objects.select_for_update().get(
        pk=request_data["request_id"], event_draft=draft
    )
    request.status = "applied"
    request.amendment_sequence = proposal.revision_number - 1
    request.source_contract_document_id = document.amendment_source_document_id
    request.document_instance_id = document.pk
    request.applied_at = timezone.now()
    request.applied_by = actor
    request.updated_by = actor
    request.save()
    receipt = ContractRevisionApplication.objects.create(
        hahitantsoa_event_draft=draft,
        proposal=proposal,
        predecessor_application=current,
        revision_number=proposal.revision_number,
        operation_id=operation_id,
        provider=claims["provider"],
        proof_id=claims["proof_id"],
        signed_pdf_sha256=claims["signed_pdf_sha256"],
        applied_by=actor,
    )
    from apps.billing.amendment_settlement import sync_amendment_refund_obligation

    sync_amendment_refund_obligation(scope=SCOPE, draft=draft, application=receipt, actor=actor)
    revise_hahitantsoa_preparation_document_for_amendment(
        event_draft=draft,
        actor=actor,
        amendment_sequence=request.amendment_sequence,
        amendment_document_id=document.pk,
    )
    revise_proforma_after_amendment(
        scope=SCOPE, draft=draft, receipt=receipt, document=document, actor=actor
    )
    AuditEvent.objects.create(
        actor=actor,
        action="contract_revision_application.created",
        target_type="contract_revision_application",
        target_id=str(receipt.pk),
        metadata={
            "scope": SCOPE,
            "dossier_id": str(draft.pk),
            "revision": proposal.revision_number,
        },
    )
    return receipt
