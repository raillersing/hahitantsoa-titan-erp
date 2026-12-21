"""Internal qualification path for applying an initial, approved paper contract.

No public endpoint invokes this service. It marks the exact initial contract and
records its immutable application receipt in one transaction. Payment and stock
confirmation remain separate existing lifecycle operations. Amendments are not
supported here; they need an isolated candidate editor and atomic business apply.
"""

from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.documents.contract_revision_application import inspect_application_candidate
from apps.documents.contract_revision_binding import INITIAL_KEYS
from apps.documents.contract_revision_proposals import _scope_model, read_proposal_chain
from apps.documents.contract_revision_render import _json_value
from apps.documents.contract_revision_snapshot import (
    capture_locked_business_snapshot,
    lock_contract_business_lines,
)
from apps.documents.contract_scan_review import resolve_approved_paper_scan
from apps.documents.models import ContractRevisionApplication, ContractRevisionProposal
from apps.documents.runtime import _build_hahitantsoa_contract_runtime_context
from apps.hahitantsoa.services import mark_hahitantsoa_event_draft_contract_signed
from apps.identity.authorization import require_reservation_sensitive_actor
from apps.reservations.confirmation import mark_reservation_draft_contract_signed


@transaction.atomic
def apply_initial_approved_paper_contract(
    *, scope, dossier_id, proposal_id, review_id, operation_id, actor
):
    """Apply only V1 of a newly issued contract from persisted human review."""
    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    owner = {owner_field: draft.pk}
    proposal = ContractRevisionProposal.objects.get(pk=proposal_id, **owner)
    if proposal.revision_number != 1:
        raise ValueError("Only the initial contract can use this application service.")
    claims, signed_bytes = resolve_approved_paper_scan(
        scope=scope, dossier_id=draft.pk, proposal_id=proposal.pk, review_id=review_id, actor=actor
    )
    return apply_initial_verified_contract(
        scope=scope,
        dossier_id=dossier_id,
        proposal_id=proposal_id,
        verified_claims=claims,
        signed_pdf_bytes=signed_bytes,
        operation_id=operation_id,
        actor=actor,
    )


@transaction.atomic
def apply_initial_verified_contract(
    *, scope, dossier_id, proposal_id, verified_claims, signed_pdf_bytes, operation_id, actor
):
    """Apply V1 of a bound contract from server-verified signature claims and PDF bytes."""
    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    owner = {owner_field: draft.pk}
    proposal = ContractRevisionProposal.objects.get(pk=proposal_id, **owner)
    if proposal.revision_number != 1:
        raise ValueError("Only the initial contract can use this application service.")
    claims = verified_claims
    signed_bytes = signed_pdf_bytes
    preflight = inspect_application_candidate(
        scope=scope,
        dossier_id=draft.pk,
        proposal_id=proposal.pk,
        operation_id=operation_id,
        verified_claims=claims,
        signed_pdf_bytes=signed_bytes,
        actor=actor,
    )
    if preflight["disposition"] == "recorded_replay":
        if draft.contract_signed_at is None or draft.contract_signed_by_id is None:
            raise ValueError("Recorded application has no operational signature marker.")
        return ContractRevisionApplication.objects.get(pk=preflight["receipt_id"], **owner)
    if (
        draft.status != "draft"
        or draft.is_deleted
        or draft.contract_signed_at is not None
        or draft.contract_signed_by_id is not None
        or draft.required_deposit_received_at is not None
        or draft.required_deposit_received_by_id is not None
        or draft.payments.exists()
    ):
        raise ValueError("Initial application requires a new unsigned, unpaid draft.")
    customer = Customer.objects.select_for_update().get(pk=draft.customer_id)
    if customer.is_deleted or not customer.is_active:
        raise ValueError("Contract customer must be active.")
    docs = list(
        draft.document_instances.select_for_update()
        .filter(template_key=INITIAL_KEYS[scope], status__in=("generated", "issued"))
        .order_by("pk")
    )
    if len(docs) != 1 or str(docs[0].pk) != claims["document_id"]:
        raise ValueError("The signed proposal must identify the sole current initial contract.")
    document = docs[0]
    if (
        document.customer_id != draft.customer_id
        or document.reservation_public_reference != draft.public_reference
        or (document.valid_until is not None and document.valid_until <= timezone.now())
    ):
        raise ValueError("Initial contract identity or validity has changed.")
    content = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=proposal)[0]["content"]
    capture = content["render_capture"]
    lines = lock_contract_business_lines(draft=draft)
    live = capture_locked_business_snapshot(
        scope=scope,
        draft=draft,
        lines=lines,
        capture=capture,
        revision=1,
        predecessor_sha256=None,
    )
    if live != content.get("business_snapshot"):
        raise ValueError("Business data differs from the signed proposal.")
    if draft.total_amount <= 0 or any(
        line.inventory_item.is_deleted or not line.inventory_item.is_active for line in lines
    ):
        raise ValueError("Contract requires valid positive commercial data.")
    if scope == "titan":
        from apps.reservations.commercial import reservation_amounts

        subtotal, _, _ = reservation_amounts(draft=draft, lines=lines)
        if not lines or draft.subtotal_amount != subtotal:
            raise ValueError("Contract material composition or subtotal is invalid.")
        draft.full_clean()
        rendered = capture["context"]["context"]["reservation_draft"]
        if Decimal(rendered["total_amount"]) != draft.total_amount:
            raise ValueError("Rendered contract total differs from the dossier.")
    else:
        rendered = capture["context"]["context"]["event_draft"]
        if Decimal(rendered["invoice_amount_decimal"]) != draft.total_amount:
            raise ValueError("Rendered contract total differs from the dossier.")
        if draft.rental_type == "logistics" and not lines:
            raise ValueError("Logistics contract requires material composition.")
        live_context = _build_hahitantsoa_contract_runtime_context(document_instance=document)
        current = _json_value(live_context)
        for field in ("access_schedule", "article_3_access_text", "contract_validity_days"):
            if current["event_draft"][field] != rendered[field]:
                raise ValueError("Selected contractual terms have changed.")
        draft.full_clean()
    receipt = ContractRevisionApplication.objects.create(
        **owner,
        proposal=proposal,
        revision_number=1,
        operation_id=operation_id,
        provider=claims["provider"],
        proof_id=claims["proof_id"],
        signed_pdf_sha256=claims["signed_pdf_sha256"],
        applied_by=actor,
    )
    if scope == "titan":
        mark_reservation_draft_contract_signed(reservation_draft=draft, actor=actor)
    else:
        mark_hahitantsoa_event_draft_contract_signed(event_draft=draft, actor=actor)
    AuditEvent.objects.create(
        actor=actor,
        action="contract_revision_application.created",
        target_type="contract_revision_application",
        target_id=str(receipt.pk),
        metadata={
            "scope": scope,
            "dossier_id": str(draft.pk),
            "proposal_id": str(proposal.pk),
            "revision": 1,
            "provider": claims["provider"],
            "content_sha256": proposal.content_sha256,
        },
    )
    return receipt
