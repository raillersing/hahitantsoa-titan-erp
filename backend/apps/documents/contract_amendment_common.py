"""Shared amendment mechanics; callers own the locked business lifecycle."""

import json
from copy import copy
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from django.utils import timezone

from apps.documents.contract_revision_proposals import _scope_model, read_proposal_chain
from apps.documents.contract_revision_snapshot import freeze_new_dossier_revision
from apps.documents.models import ContractRevisionApplication
from apps.inventory.availability import get_inventory_availability_conflicts
from apps.inventory.models import InventoryItem
from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES, PaymentKind


@dataclass(frozen=True)
class AmendmentCandidate:
    draft: object
    lines: tuple
    request: dict
    base_snapshot: dict


def snapshot_amendment_base(*, scope, draft, lines):
    frozen, _ = freeze_new_dossier_revision(
        scope=scope,
        draft=draft,
        lines=lines,
        terms={"kind": "amendment_base"},
        revision=1,
        predecessor_sha256=None,
    )
    return json.loads(frozen)["content"]


def plan_amendment_lines(*, scope, draft, candidate, rows):
    """Lock rows/items and return detached line models with contractual prices."""
    if type(rows) is not list or len(rows) > 500:
        raise ValueError("Invalid amendment lines.")
    normalized = {}
    for row in rows:
        if type(row) is not dict or set(row) != {"inventory_item_id", "quantity", "notes"}:
            raise ValueError("Invalid amendment line.")
        try:
            item_id = UUID(str(row["inventory_item_id"]))
        except ValueError as error:
            raise ValueError("Invalid amendment item ID.") from error
        quantity, line_notes = row["quantity"], row["notes"]
        if (
            item_id in normalized
            or type(quantity) is not int
            or not 1 <= quantity <= 1000000
            or not isinstance(line_notes, str)
            or len(line_notes) > 5000
        ):
            raise ValueError("Invalid or duplicate amendment line.")
        normalized[item_id] = (quantity, line_notes)

    existing = list(draft.lines.select_for_update().order_by("pk"))
    by_item = {line.inventory_item_id: line for line in existing}
    item_ids = set(normalized) | set(by_item)
    items = {
        item.pk: item
        for item in InventoryItem.objects.select_for_update().filter(pk__in=item_ids).order_by("pk")
    }
    if set(items) != item_ids:
        raise ValueError("An amendment inventory item is missing.")
    for line in existing:
        line.inventory_item = items[line.inventory_item_id]
    active = [line for line in existing if not line.is_deleted]
    active.sort(key=lambda line: str(line.inventory_item_id))
    base = snapshot_amendment_base(scope=scope, draft=draft, lines=active)
    line_model = draft.lines.model
    owner_field = "reservation_draft" if scope == "titan" else "event_draft"
    availability_owner = "reservation_draft" if scope == "titan" else "hahitantsoa_event_draft"
    lines = []
    canonical_rows = []
    for item_id in sorted(normalized, key=str):
        item = items[item_id]
        quantity, line_notes = normalized[item_id]
        previous = by_item.get(item_id)
        line = copy(previous) if previous is not None else line_model()
        setattr(line, owner_field, candidate)
        line.inventory_item = item
        line.quantity = quantity
        line.notes = line_notes
        line.is_deleted = False
        line.deleted_at = None
        if previous is None:
            line.unit_rental_price = Decimal(item.rental_price or "0")
        line.clean()
        conflicts = get_inventory_availability_conflicts(
            inventory_item=item, start_at=draft.start_at, end_at=draft.end_at
        ).exclude(**{availability_owner: draft})
        if conflicts.exists():
            raise ValueError("An amendment item is unavailable.")
        lines.append(line)
        canonical_rows.append(
            {"inventory_item_id": str(item_id), "quantity": quantity, "notes": line_notes}
        )

    return tuple(lines), canonical_rows, base


def effective_amendment_receipt(*, scope, draft):
    _, owner_field = _scope_model(scope)
    receipt = (
        ContractRevisionApplication.objects.filter(**{owner_field: draft.pk})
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


def assert_effective_amendment_base(*, scope, draft, receipt, candidate):
    chain = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=receipt.proposal)
    effective = chain[-1]["content"].get("business_snapshot")
    if _business_content(effective) != _business_content(candidate.base_snapshot):
        raise ValueError("Live business data differs from the effective contract.")


def validate_amendment_finance(draft, candidate, *, corrective: bool = False):
    from apps.billing.amendment_projection import project_amendment_finance

    paid_rows = list(
        draft.payments.select_for_update()
        .filter(payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES)
        .order_by("pk")
    )
    deposit = sum(
        (row.amount for row in paid_rows if row.payment_kind == PaymentKind.DEPOSIT),
        Decimal("0"),
    )
    projection = project_amendment_finance(draft=draft, proposed_total=candidate.draft.total_amount)
    if projection["requires_review"]:
        raise ValueError("Amendment financial position requires manual review before application.")
    deposit_required = draft.status == "confirmed" or draft.required_deposit_received_at is not None
    effective_deposit_coverage = projection["commercial_net"] if corrective else deposit
    if deposit_required and effective_deposit_coverage < candidate.draft.required_deposit_amount:
        raise ValueError("Increased deposit must be settled before amendment application.")


def persist_amendment_lines(*, scope, draft, candidate, actor):
    owner_field = "reservation_draft" if scope == "titan" else "event_draft"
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
            draft.lines.model.objects.create(
                **{owner_field: draft},
                inventory_item_id=line.inventory_item_id,
                created_by=actor,
                **values,
            )
        else:
            for key, value in values.items():
                setattr(existing, key, value)
            existing.save(update_fields=[*values, "updated_at"])


def revise_proforma_after_amendment(*, scope, draft, receipt, document, actor):
    """Issue a new explicitly linked proforma only after effective amendment application.

    Keep the existing PDF and reference; do not create an invoice or change payment
    records. Caller owns the transaction, including the application receipt.
    """
    from apps.documents.runtime import generate_document_instance_html
    from apps.documents.services import (
        create_document_instance_from_hahitantsoa_event_draft,
        create_document_instance_from_reservation_draft,
        generate_document_instance_pdf,
    )

    template_key = f"{scope}.proforma.v1"
    previous = (
        draft.document_instances.select_for_update()
        .filter(
            template_key=template_key,
            status__in=("generated", "issued"),
            pdf_generated_at__isnull=False,
        )
        .exclude(pdf_storage_path__isnull=True)
        .exclude(pdf_storage_path="")
        .order_by("-created_at", "-id")
        .first()
    )
    if previous is None:
        return None
    kwargs = {
        "template_key": template_key,
        "actor": actor,
        "notes": f"Proforma révisé après application de l'avenant {receipt.revision_number - 1}.",
        "proforma_validity_days": previous.proforma_validity_days,
        "amendment_sequence": receipt.revision_number - 1,
        "amendment_source_document_id": document.pk,
    }
    if scope == "titan":
        replacement = create_document_instance_from_reservation_draft(
            reservation_draft=draft, **kwargs
        )
    else:
        replacement = create_document_instance_from_hahitantsoa_event_draft(
            event_draft=draft, **kwargs
        )
    if previous.document_reference:
        replacement.document_reference = previous.document_reference
        replacement.save(update_fields=["document_reference", "updated_at"])
    generated = generate_document_instance_html(document_instance=replacement, actor=actor)
    return generate_document_instance_pdf(
        document_instance=generated.document_instance, actor=actor
    )
