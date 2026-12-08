"""Signed Titan amendment preparation and application, qualification only.

A proposal freezes a detached candidate, not the live reservation. Application
replays that candidate under locks and verifies the signed bytes and predecessor
before changing the business data, availability and preparation sheet.
"""

from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.documents.contract_revision_application import inspect_application_candidate
from apps.documents.contract_revision_binding import _generate_bound_proposal, _verify_bound_chain
from apps.documents.contract_revision_proposals import read_proposal_chain
from apps.documents.contract_revision_snapshot import capture_locked_business_snapshot
from apps.documents.contract_scan_review import resolve_approved_paper_scan
from apps.documents.models import (
    ContractRevisionApplication,
    ContractRevisionProposal,
    DocumentInstance,
)
from apps.documents.services import (
    create_document_instance_from_reservation_draft,
    revise_reservation_draft_preparation_document_for_amendment,
)
from apps.identity.authorization import require_reservation_sensitive_actor
from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES, PaymentKind
from apps.reservations.amendments import _replace_reservation_availability_blocks
from apps.reservations.contract_amendment_candidate import plan_titan_amendment
from apps.reservations.models import (
    ReservationDraft,
    ReservationDraftAmendment,
    ReservationDraftLine,
)

SCOPE = "titan"


def _effective(draft):
    receipt = (
        ContractRevisionApplication.objects.filter(reservation_draft=draft)
        .select_related("proposal")
        .order_by("-revision_number")
        .first()
    )
    if receipt is None:
        raise ValueError("An effective initial contract is required.")
    return receipt


def _business_content(snapshot):
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("lines"), list):
        raise ValueError("Effective contract lacks a complete business snapshot.")
    return {
        **{key: value for key, value in snapshot.items() if key not in {"terms", "lines"}},
        "lines": sorted(snapshot["lines"], key=lambda line: line["inventory_item_id"]),
    }


def _assert_effective_base(draft, receipt, candidate):
    chain = read_proposal_chain(scope=SCOPE, dossier_id=draft.pk, proposal=receipt.proposal)
    effective = chain[-1]["content"].get("business_snapshot")
    if _business_content(effective) != _business_content(candidate.base_snapshot):
        raise ValueError("Live business data differs from the effective contract.")


@transaction.atomic
def prepare_titan_signed_amendment(*, dossier_id, request, actor):
    """Persist only the proposed document and snapshot; never mutate live business data."""
    require_reservation_sensitive_actor(actor=actor)
    draft = ReservationDraft.objects.select_for_update().get(pk=dossier_id)
    receipt = _effective(draft)
    _, root_id, period = _verify_bound_chain(
        scope=SCOPE, draft=draft, owner_field="reservation_draft_id", proposal=receipt.proposal
    )
    if period != (draft.start_at, draft.end_at):
        raise ValueError("The dossier period differs from the effective contract.")
    candidate = plan_titan_amendment(draft=draft, request=request)
    _assert_effective_base(draft, receipt, candidate)
    if receipt.revision_number >= 32767:
        raise ValueError("Amendment sequence limit reached.")
    document = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.material_amendment.v1",
        actor=actor,
        notes=f"Avenant : {candidate.request['reason']}. {candidate.request['notes']}".strip(),
        amendment_sequence=receipt.revision_number,
        amendment_source_document_id=root_id,
    )
    # Competing proposals must not have indistinguishable human references.
    document.document_reference = f"{document.document_reference}-{document.pk.hex[:8]}"
    document.save(update_fields=["document_reference", "updated_at"])
    return _generate_bound_proposal(
        scope=SCOPE,
        draft=draft,
        document=document,
        actor=actor,
        predecessor=receipt.proposal,
        candidate=candidate,
    )


def _validate_finance(draft, candidate):
    paid_rows = list(
        draft.payments.select_for_update()
        .filter(payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES)
        .order_by("pk")
    )
    deposit = sum(
        (row.amount for row in paid_rows if row.payment_kind == PaymentKind.DEPOSIT),
        Decimal("0"),
    )
    commercial_kinds = (PaymentKind.DEPOSIT, PaymentKind.DATE_RESERVATION, PaymentKind.BALANCE)
    total = sum(
        (row.amount for row in paid_rows if row.payment_kind in commercial_kinds), Decimal("0")
    )
    if total > candidate.draft.total_amount:
        raise ValueError("Amendment requires a separate overpayment settlement workflow.")
    deposit_required = draft.status == "confirmed" or draft.required_deposit_received_at is not None
    if deposit_required and deposit < candidate.draft.required_deposit_amount:
        raise ValueError("Increased deposit must be settled before amendment application.")


def _write_lines(draft, candidate, actor):
    now = timezone.now()
    requested_ids = [line.inventory_item_id for line in candidate.lines]
    draft.lines.filter(is_deleted=False).exclude(inventory_item_id__in=requested_ids).update(
        is_deleted=True, deleted_at=now, updated_by=actor, updated_at=now
    )
    for line in candidate.lines:
        values = {
            "quantity": line.quantity,
            "notes": line.notes,
            "unit_rental_price": line.unit_rental_price,
            "is_deleted": False,
            "deleted_at": None,
            "updated_by": actor,
        }
        existing = draft.lines.filter(inventory_item_id=line.inventory_item_id).first()
        if existing is None:
            ReservationDraftLine.objects.create(
                reservation_draft=draft,
                inventory_item_id=line.inventory_item_id,
                created_by=actor,
                **values,
            )
        else:
            for key, value in values.items():
                setattr(existing, key, value)
            existing.save(update_fields=[*values, "updated_at"])
    for field in ("subtotal_amount", "total_amount", "required_deposit_amount"):
        setattr(draft, field, getattr(candidate.draft, field))
    draft.updated_by = actor
    draft.full_clean()
    draft.save(
        update_fields=[
            "subtotal_amount",
            "total_amount",
            "required_deposit_amount",
            "updated_by",
            "updated_at",
        ]
    )


@transaction.atomic
def apply_titan_approved_amendment(*, dossier_id, proposal_id, review_id, operation_id, actor):
    """Apply only an independently reviewed, exact Titan candidate after revalidation."""
    require_reservation_sensitive_actor(actor=actor)
    draft = ReservationDraft.objects.select_for_update().get(pk=dossier_id)
    proposal = ContractRevisionProposal.objects.get(pk=proposal_id, reservation_draft=draft)
    if proposal.revision_number <= 1:
        raise ValueError("An amendment proposal is required.")
    claims, signed_bytes = resolve_approved_paper_scan(
        scope=SCOPE, dossier_id=draft.pk, proposal_id=proposal.pk, review_id=review_id, actor=actor
    )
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
            pk=result["receipt_id"], reservation_draft=draft
        )
    current = _effective(draft)
    if current.proposal_id != proposal.predecessor_id:
        raise ValueError("The amendment predecessor is no longer effective.")
    chain = read_proposal_chain(scope=SCOPE, dossier_id=draft.pk, proposal=proposal)
    content = chain[-1]["content"]
    candidate = plan_titan_amendment(draft=draft, request=content.get("amendment_request"))
    _assert_effective_base(draft, current, candidate)
    if candidate.base_snapshot != content.get("amendment_base_snapshot"):
        raise ValueError("The signed amendment base has changed.")
    capture = content["render_capture"]
    target_snapshot = capture_locked_business_snapshot(
        scope=SCOPE,
        draft=candidate.draft,
        lines=candidate.lines,
        capture=capture,
        revision=proposal.revision_number,
        predecessor_sha256=current.proposal.content_sha256,
    )
    if target_snapshot != content.get("business_snapshot"):
        raise ValueError("Current amendment data differs from the signed proposal.")
    _validate_finance(draft, candidate)
    document = DocumentInstance.objects.select_for_update().get(
        pk=claims["document_id"], reservation_draft=draft
    )
    if document.valid_until is not None and document.valid_until <= timezone.now():
        raise ValueError("The amendment has expired.")
    _write_lines(draft, candidate, actor)
    if draft.status == "confirmed":
        _replace_reservation_availability_blocks(
            reservation_draft=draft,
            line_data=[{"inventory_item": line.inventory_item} for line in candidate.lines],
            start_at=draft.start_at,
            end_at=draft.end_at,
            actor=actor,
        )
    amendment = ReservationDraftAmendment.objects.create(
        reservation_draft=draft,
        reason=candidate.request["reason"],
        notes=candidate.request["notes"],
        changed_lines=candidate.request["lines"],
        amendment_sequence=proposal.revision_number - 1,
        source_contract_document_id=document.amendment_source_document_id,
        document_instance_id=document.pk,
        applied_at=timezone.now(),
        applied_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    revise_reservation_draft_preparation_document_for_amendment(
        reservation_draft=draft,
        actor=actor,
        amendment_sequence=amendment.amendment_sequence,
        amendment_document_id=document.pk,
    )
    receipt = ContractRevisionApplication.objects.create(
        reservation_draft=draft,
        proposal=proposal,
        predecessor_application=current,
        revision_number=proposal.revision_number,
        operation_id=operation_id,
        provider=claims["provider"],
        proof_id=claims["proof_id"],
        signed_pdf_sha256=claims["signed_pdf_sha256"],
        applied_by=actor,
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
