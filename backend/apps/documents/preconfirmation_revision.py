"""Record an immutable proposed correction before a new signature is obtained."""

from uuid import UUID

from django.core.files.storage import default_storage
from django.db import transaction

from apps.documents.contract_revision_application import require_bound_initial_application
from apps.documents.contract_revision_binding import INITIAL_KEYS
from apps.documents.contract_revision_proposals import _scope_model
from apps.documents.contract_revision_render import (
    read_contract_artifact,
    verify_contract_pdf_bytes,
)
from apps.documents.models import (
    DocumentInstance,
    DocumentInstanceStatus,
    PreconfirmationContractRevision,
    PreconfirmationRevisionClosure,
)
from apps.documents.preconfirmation_commercial import calculate_preconfirmation_terms
from apps.identity.authorization import require_reservation_sensitive_actor
from apps.inventory.models import InventoryItem
from apps.inventory.stock_selectors import inventory_stock_summaries
from apps.reservations.validation import assert_reservable_inventory_item_kind


@transaction.atomic
def propose_preconfirmation_revision(
    *,
    scope,
    dossier_id,
    previous_document_id,
    operation_id,
    reason,
    quantities,
    actor,
    replaces_id=None,
):
    """Snapshot an unpaid signed draft and record requested quantities, under its lock."""
    require_reservation_sensitive_actor(actor=actor)
    if not isinstance(operation_id, UUID):
        raise ValueError("Une identité d’opération est requise.")
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 1000:
        raise ValueError("Un motif de révision est requis.")
    reason = reason.strip()
    if not isinstance(quantities, dict) or not quantities:
        raise ValueError("La révision doit contenir des articles.")
    if any(not isinstance(item_id, UUID) for item_id in quantities) or any(
        type(quantity) is not int or not 1 <= quantity <= 2_147_483_647
        for quantity in quantities.values()
    ):
        raise ValueError("Articles ou quantités invalides.")
    requested = {str(item_id): quantity for item_id, quantity in quantities.items()}

    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id, is_deleted=False)
    owner = {owner_field: draft.pk}
    existing = (
        PreconfirmationContractRevision.objects.select_related("predecessor_document")
        .filter(pk=operation_id)
        .first()
    )
    if existing:
        replacement = PreconfirmationRevisionClosure.objects.filter(replacement=existing).first()
        if (
            existing.predecessor_document_id == previous_document_id
            and getattr(existing.predecessor_document, owner_field) == draft.pk
            and existing.predecessor_document.template_key == INITIAL_KEYS[scope]
            and existing.requested_by_id == actor.pk
            and existing.reason == reason
            and existing.requested_lines == requested
            and (replacement.proposal_id if replacement else None) == replaces_id
        ):
            return existing
        raise ValueError("Cette identité d’opération est déjà utilisée.")

    previous_document = (
        DocumentInstance.objects.select_for_update()
        .filter(
            **owner,
            template_key=INITIAL_KEYS[scope],
            status__in=(DocumentInstanceStatus.GENERATED, DocumentInstanceStatus.ISSUED),
        )
        .order_by("-created_at", "-pk")
        .first()
    )
    if previous_document is None or previous_document.pk != previous_document_id:
        raise ValueError("Le contrat de référence a changé.")

    active = PreconfirmationContractRevision.objects.filter(
        **{f"predecessor_document__{owner_field}": draft.pk}, closure__isnull=True
    ).first()
    if active and active.predecessor_document_id != previous_document.pk:
        raise ValueError("Abandonnez la proposition liée au contrat précédent.")
    if (active.pk if active else None) != replaces_id:
        raise ValueError("Une révision existe déjà ou la proposition à remplacer a changé.")

    if (
        draft.is_deleted
        or draft.status != "draft"
        or not draft.contract_signed_at
        or not draft.contract_signed_by_id
        or draft.required_deposit_received_at
        or draft.payments.exists()
        or draft.billing_invoices.exists()
        or draft.logistics_events.exists()
        or draft.return_operations.exists()
    ):
        raise ValueError("La révision exige un dossier signé, non confirmé et sans opération.")
    if not (
        previous_document.pdf_generated_at
        and previous_document.pdf_generated_at <= draft.contract_signed_at
        and previous_document.pdf_storage_path
        and previous_document.pdf_content_checksum
    ):
        raise ValueError("Le PDF de référence doit correspondre au contrat signé.")

    require_bound_initial_application(scope=scope, draft=draft, document=previous_document)
    try:
        pdf = read_contract_artifact(
            storage=default_storage, path=previous_document.pdf_storage_path
        )
    except OSError as error:
        raise ValueError("Le PDF du contrat signé est inaccessible.") from error
    if verify_contract_pdf_bytes(pdf)["sha256"] != previous_document.pdf_content_checksum:
        raise ValueError("L’empreinte du PDF du contrat signé diverge.")

    current_lines = list(draft.lines.select_for_update().filter(is_deleted=False).order_by("pk"))
    items = list(
        InventoryItem.objects.select_for_update()
        .filter(pk__in=quantities, is_active=True, is_deleted=False)
        .order_by("pk")
    )
    if len(items) != len(quantities):
        raise ValueError("Chaque article demandé doit être actif.")
    for item in items:
        assert_reservable_inventory_item_kind(item.kind)
    summary = inventory_stock_summaries(items, start_at=draft.start_at, end_at=draft.end_at)
    for item in items:
        stock = summary[item.pk]
        if stock["availability_blocked"] or quantities[item.pk] > stock["available_stock"]:
            raise ValueError(
                f"Stock insuffisant pour {item.name}. Disponible : {stock['available_stock']}."
            )

    proposed_terms, preview_html = calculate_preconfirmation_terms(
        scope=scope,
        draft=draft,
        current_lines=current_lines,
        items=items,
        quantities=quantities,
        template_key=previous_document.template_key,
    )

    proposal = PreconfirmationContractRevision.objects.create(
        id=operation_id,
        predecessor_document=previous_document,
        requested_by=actor,
        reason=reason,
        requested_lines=requested,
        proposed_terms=proposed_terms,
        preview_html=preview_html,
        previous_terms={
            "signed_at": draft.contract_signed_at.isoformat(),
            "signed_by": str(draft.contract_signed_by_id),
            "pdf_sha256": previous_document.pdf_content_checksum,
            "total_amount": str(draft.total_amount),
            "required_deposit_amount": str(draft.required_deposit_amount),
            "lines": [
                {
                    "inventory_item_id": str(line.inventory_item_id),
                    "quantity": line.quantity,
                    "unit_rental_price": str(line.unit_rental_price),
                    "notes": line.notes,
                }
                for line in current_lines
            ],
        },
    )

    if active:
        PreconfirmationRevisionClosure.objects.create(
            proposal=active, replacement=proposal, actor=actor, reason=reason
        )
    return proposal


@transaction.atomic
def abandon_preconfirmation_revision(*, scope, dossier_id, proposal_id, reason, actor):
    """Close a proposal without changing the signed dossier or its artifacts."""
    require_reservation_sensitive_actor(actor=actor)
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 1000:
        raise ValueError("Un motif d’abandon est requis.")
    reason = reason.strip()
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id, is_deleted=False)
    proposal = PreconfirmationContractRevision.objects.get(
        pk=proposal_id, **{f"predecessor_document__{owner_field}": draft.pk}
    )
    existing = PreconfirmationRevisionClosure.objects.filter(proposal=proposal).first()
    if existing:
        if (
            existing.replacement_id is None
            and existing.actor_id == actor.pk
            and existing.reason == reason
        ):
            return existing
        raise ValueError("Cette proposition est déjà close.")
    return PreconfirmationRevisionClosure.objects.create(
        proposal=proposal, actor=actor, reason=reason
    )


def has_active_preconfirmation_revision(*, scope, dossier_id):
    """Check for a pending transition while the caller holds the dossier lock."""
    _, owner_field = _scope_model(scope)
    return PreconfirmationContractRevision.objects.filter(
        **{f"predecessor_document__{owner_field}": dossier_id},
        closure__isnull=True,
    ).exists()
