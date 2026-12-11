"""Paper signature review over existing private uploads.

Human review attests comparison and acceptance, not cryptographic signature validity.
No endpoint, signature marker or operational state is changed by these primitives.
"""

from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.billing.amendment_projection import project_amendment_finance
from apps.documents.contract_revision_binding import (
    can_replace_unsigned_initial,
    get_bound_signature_target,
)
from apps.documents.contract_revision_proposals import _scope_model, read_proposal_chain
from apps.documents.contract_revision_render import (
    read_contract_artifact,
    verify_contract_pdf_bytes,
)
from apps.documents.models import (
    ContractRevisionApplication,
    ContractRevisionProposal,
    ContractScanReview,
    DocumentInstance,
    UploadedAttachment,
)
from apps.identity.authorization import (
    is_financial_operation_actor,
    require_reservation_sensitive_actor,
)

PAPER_SCAN_PROVIDER = "manual_paper_scan"


def _current_actor(actor):
    if actor is None or getattr(actor, "pk", None) is None:
        raise PermissionError("An active reviewer is required.")
    current = get_user_model().objects.get(pk=actor.pk)
    require_reservation_sensitive_actor(actor=current)
    return current


def _attachment_bytes(attachment, draft, owner_field, target):
    other_field = (
        "hahitantsoa_event_draft_id"
        if owner_field == "reservation_draft_id"
        else "reservation_draft_id"
    )
    if (
        attachment.is_deleted
        or getattr(attachment, owner_field) != draft.pk
        or getattr(attachment, other_field) is not None
        or attachment.customer_id not in (None, draft.customer_id)
        or attachment.created_by_id is None
        or attachment.content_type != "application/pdf"
        or not attachment.file.name.startswith("private_attachments/")
    ):
        raise ValueError("Expected a private PDF upload belonging to this dossier.")
    content = read_contract_artifact(storage=attachment.file.storage, path=attachment.file.name)
    fingerprint = verify_contract_pdf_bytes(content)
    if (
        fingerprint["sha256"] != attachment.sha256
        or fingerprint["size_bytes"] != attachment.size_bytes
    ):
        raise ValueError("Uploaded scan no longer matches its recorded bytes.")
    if fingerprint["sha256"] == target["unsigned_pdf_sha256"]:
        raise ValueError("The unsigned original is not a signed scan.")
    return content


def _candidate_is_current(*, draft, owner_field, target, effective):
    """Check action eligibility, not proof validity; historical reads remain available."""
    document = DocumentInstance.objects.select_for_update().get(
        pk=target["document_id"], **{owner_field: draft.pk}
    )
    if document.valid_until is not None and document.valid_until <= timezone.now():
        return False
    if target["revision"] == 1:
        return (
            effective is None
            and draft.status == "draft"
            and draft.contract_signed_at is None
            and draft.contract_signed_by_id is None
            and draft.required_deposit_received_at is None
            and draft.required_deposit_received_by_id is None
            and not draft.payments.exists()
        )
    return (
        effective is not None
        and effective.proposal.content_sha256 == target["predecessor_sha256"]
        and draft.contract_signed_at is not None
        and draft.contract_signed_by_id is not None
        and (draft.status == "confirmed" or owner_field == "reservation_draft_id")
    )


def _effective_receipt(draft, owner_field):
    return (
        ContractRevisionApplication.objects.filter(**{owner_field: draft.pk})
        .select_related("proposal")
        .order_by("-revision_number")
        .first()
    )


@transaction.atomic
def review_paper_contract_scan(
    *,
    scope,
    dossier_id,
    proposal_id,
    attachment_id,
    expected_scan_sha256,
    expected_proposal_sha256,
    approved,
    compared_all_pages,
    signer_identity_checked,
    review_note,
    actor,
):
    """Record a separate authorized human's decision on the exact uploaded PDF."""
    actor = _current_actor(actor)
    if type(approved) is not bool or not isinstance(review_note, str):
        raise ValueError("Explicit review decision and note are required.")
    note = review_note.strip()
    if not note or len(note) > 2000:
        raise ValueError("A bounded review note is required.")
    if approved and (compared_all_pages is not True or signer_identity_checked is not True):
        raise ValueError("Approval requires page comparison and signer identity review.")
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    proposal = ContractRevisionProposal.objects.get(pk=proposal_id, **{owner_field: draft.pk})
    target = get_bound_signature_target(
        scope=scope, dossier_id=draft.pk, proposal_id=proposal.pk, actor=actor
    )
    attachment = UploadedAttachment.objects.select_for_update().get(pk=attachment_id)
    _attachment_bytes(attachment, draft, owner_field, target)
    if (
        expected_scan_sha256 != attachment.sha256
        or expected_proposal_sha256 != target["content_sha256"]
    ):
        raise ValueError("The reviewed scan or proposal differs from the displayed version.")
    if attachment.created_by_id == actor.pk:
        raise PermissionError("The uploader cannot review their own scan.")
    if ContractScanReview.objects.filter(attachment=attachment).exists():
        raise ValueError("This upload has already been reviewed; submit a new upload.")
    if not _candidate_is_current(
        draft=draft,
        owner_field=owner_field,
        target=target,
        effective=_effective_receipt(draft, owner_field),
    ):
        raise ValueError("The contract proposal is expired or no longer current.")
    if approved:
        duplicate = ContractScanReview.objects.filter(
            scan_sha256=attachment.sha256, approved=True
        ).exists()
        if duplicate:
            raise ValueError("This scanned PDF has already been approved.")
    review = ContractScanReview.objects.create(
        proposal=proposal,
        attachment=attachment,
        scan_sha256=attachment.sha256,
        approved=approved,
        review_note=note,
        reviewed_by=actor,
        uploaded_by_id=attachment.created_by_id,
    )
    AuditEvent.objects.create(
        actor=actor,
        action="contract_scan.reviewed",
        target_type="contract_scan_review",
        target_id=str(review.pk),
        metadata={
            "scope": scope,
            "dossier_id": str(draft.pk),
            "proposal_id": str(proposal.pk),
            "approved": approved,
            "scan_sha256": review.scan_sha256,
        },
    )
    return review


@transaction.atomic
def resolve_approved_paper_scan(*, scope, dossier_id, proposal_id, review_id, actor):
    """Read persisted review and recheck bytes; do not accept client-supplied claims."""
    actor = _current_actor(actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    target = get_bound_signature_target(
        scope=scope, dossier_id=draft.pk, proposal_id=proposal_id, actor=actor
    )
    review = ContractScanReview.objects.get(pk=review_id, proposal_id=proposal_id)
    if not review.approved:
        raise ValueError("The paper signature scan was not approved.")
    attachment = UploadedAttachment.objects.select_for_update().get(pk=review.attachment_id)
    content = _attachment_bytes(attachment, draft, owner_field, target)
    if attachment.sha256 != review.scan_sha256 or attachment.created_by_id != review.uploaded_by_id:
        raise ValueError("The approved scan has changed.")
    return {
        **target,
        "provider": PAPER_SCAN_PROVIDER,
        "proof_id": str(review.pk),
        "signed_pdf_sha256": review.scan_sha256,
    }, content


@transaction.atomic
def inspect_paper_scan_for_review(*, scope, dossier_id, proposal_id, attachment_id, actor):
    """Return the scoped comparison target and exact scan metadata, never file bytes."""
    actor = _current_actor(actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    target = get_bound_signature_target(
        scope=scope, dossier_id=draft.pk, proposal_id=proposal_id, actor=actor
    )
    attachment = UploadedAttachment.objects.select_for_update().get(pk=attachment_id)
    _attachment_bytes(attachment, draft, owner_field, target)
    review = ContractScanReview.objects.filter(attachment=attachment).first()
    if review is not None and str(review.proposal_id) != str(proposal_id):
        raise ValueError("Scan already reviewed for a different proposal.")
    receipt = ContractRevisionApplication.objects.filter(proposal_id=proposal_id).first()
    current = _candidate_is_current(
        draft=draft,
        owner_field=owner_field,
        target=target,
        effective=_effective_receipt(draft, owner_field),
    )
    approved_pending = current and review is not None and review.approved and receipt is None
    can_apply_initial = (
        getattr(settings, "CONTRACT_INITIAL_APPLICATION_API_ENABLED", False) is True
        and target["revision"] == 1
        and approved_pending
    )
    can_apply_amendment = (
        getattr(settings, "CONTRACT_AMENDMENT_API_ENABLED", False) is True
        and target["revision"] > 1
        and approved_pending
    )
    financial_projection = None
    if current and target["revision"] > 1 and is_financial_operation_actor(actor=actor):
        proposal = ContractRevisionProposal.objects.get(pk=proposal_id, **{owner_field: draft.pk})
        chain = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=proposal)
        proposed_total = Decimal(chain[-1]["content"]["business_snapshot"]["total_amount"])
        financial_projection = project_amendment_finance(draft=draft, proposed_total=proposed_total)
        effective_total = Decimal(chain[-2]["content"]["business_snapshot"]["total_amount"])
        financial_projection["effective_contract_total"] = effective_total
        if effective_total != draft.total_amount:
            financial_projection.update(
                requires_review=True, projected_overpayment=None, projected_remaining_due=None
            )
    return {
        "proposal_id": str(proposal_id),
        "revision": target["revision"],
        "proposal_sha256": target["content_sha256"],
        "unsigned_document_id": target["document_id"],
        "unsigned_pdf_sha256": target["unsigned_pdf_sha256"],
        "attachment_id": str(attachment.pk),
        "scan_sha256": attachment.sha256,
        "scan_size_bytes": attachment.size_bytes,
        "can_review": current and review is None and attachment.created_by_id != actor.pk,
        "review_id": str(review.pk) if review else None,
        "review_status": ("approved" if review.approved else "rejected") if review else "pending",
        "can_apply_initial": can_apply_initial,
        "can_apply_amendment": can_apply_amendment,
        "application_receipt_id": str(receipt.pk) if receipt else None,
        "financial_projection": (
            {
                key: str(value) if isinstance(value, Decimal) else value
                for key, value in financial_projection.items()
            }
            if financial_projection is not None
            else None
        ),
    }


@transaction.atomic
def list_paper_scan_targets(*, scope, dossier_id, actor):
    """List candidate revisions, not signature or effectiveness assertions."""
    actor = _current_actor(actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    if draft.is_deleted or draft.status not in {"draft", "confirmed"}:
        return []
    owner = {owner_field: draft.pk}
    proposals = ContractRevisionProposal.objects.filter(**owner)
    items = []
    for proposal in proposals.order_by("-revision_number", "-created_at")[:50]:
        try:
            chain = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=proposal)
            identity = chain[-1]["content"]["artifacts"]["identity"]
            if identity["scope"] != scope or identity["dossier_id"] != str(draft.pk):
                continue
            reference = identity["document_reference"]
            if not isinstance(reference, str):
                continue
            if not draft.document_instances.filter(
                pk=identity["document_id"], status__in=("generated", "issued")
            ).exists():
                continue
        except KeyError, TypeError, ValueError:
            continue
        item = {
            "proposal_id": str(proposal.pk),
            "revision": proposal.revision_number,
            "document_reference": reference,
        }
        if (
            getattr(settings, "CONTRACT_INITIAL_APPLICATION_API_ENABLED", False) is True
            and proposal.revision_number == 1
            and can_replace_unsigned_initial(draft=draft, owner=owner, proposal=proposal)
        ):
            item["can_request_initial_replacement"] = True
        items.append(item)
    return items
