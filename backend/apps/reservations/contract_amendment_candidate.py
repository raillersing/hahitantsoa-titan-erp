"""Isolated Titan amendment composition, shared by preview and application.

Call only while holding the dossier lock. The planner locks source lines and
inventory, but never saves candidate changes or reserves stock.
"""

from copy import copy
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from django.utils import timezone

from apps.documents.contract_revision_snapshot import freeze_new_dossier_revision
from apps.inventory.availability import get_inventory_availability_conflicts
from apps.inventory.models import InventoryItem
from apps.reservations.commercial import snapshot_inventory_rental_price
from apps.reservations.models import ReservationCloseout, ReservationDraftLine


@dataclass(frozen=True)
class TitanAmendmentCandidate:
    draft: object
    lines: tuple
    request: dict
    base_snapshot: dict


def _snapshot(draft, lines):
    import json

    frozen, _ = freeze_new_dossier_revision(
        scope="titan",
        draft=draft,
        lines=lines,
        terms={"kind": "amendment_base"},
        revision=1,
        predecessor_sha256=None,
    )
    return json.loads(frozen)["content"]


def ensure_amendable(draft):
    if (
        draft.is_deleted
        or draft.status not in {"draft", "confirmed"}
        or draft.contract_signed_at is None
        or draft.contract_signed_by_id is None
        or draft.logistics_events.filter(status__in=("dispatched", "completed")).exists()
        or draft.return_operations.exists()
        or draft.billing_invoices.exists()
        or ReservationCloseout.objects.filter(reservation_draft=draft).exists()
    ):
        raise ValueError("Dossier is not eligible for a signed amendment.")
    if timezone.localdate() > timezone.localtime(draft.start_at).date():
        raise ValueError("Amendment deadline passed.")


def plan_titan_amendment(*, draft, request):
    """Validate a full replacement line set and retain existing contractual prices."""
    ensure_amendable(draft)
    if type(request) is not dict or set(request) != {"reason", "notes", "lines"}:
        raise ValueError("Expected amendment reason, notes and complete replacement lines.")
    reason, notes, rows = request["reason"], request["notes"], request["lines"]
    if (
        not isinstance(reason, str)
        or not reason.strip()
        or len(reason) > 255
        or not isinstance(notes, str)
        or len(notes) > 5000
        or type(rows) is not list
        or not 1 <= len(rows) <= 500
    ):
        raise ValueError("Invalid amendment request.")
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
        for item in InventoryItem.objects.select_for_update()
        .filter(pk__in=item_ids)
        .order_by("pk")
    }
    if set(items) != item_ids:
        raise ValueError("An amendment inventory item is missing.")
    for line in existing:
        line.inventory_item = items[line.inventory_item_id]
    active = tuple(line for line in existing if not line.is_deleted)
    base = _snapshot(draft, active)
    candidate = copy(draft)
    lines = []
    canonical_rows = []
    for item_id in sorted(normalized, key=str):
        item = items[item_id]
        quantity, line_notes = normalized[item_id]
        previous = by_item.get(item_id)
        line = copy(previous) if previous is not None else ReservationDraftLine()
        line.reservation_draft = candidate
        line.inventory_item = item
        line.quantity = quantity
        line.notes = line_notes
        line.is_deleted = False
        line.deleted_at = None
        if previous is None:
            line.unit_rental_price = snapshot_inventory_rental_price(inventory_item=item)
        line.clean()
        conflicts = get_inventory_availability_conflicts(
            inventory_item=item, start_at=draft.start_at, end_at=draft.end_at
        ).exclude(reservation_draft=draft)
        if conflicts.exists():
            raise ValueError("An amendment item is unavailable.")
        lines.append(line)
        canonical_rows.append(
            {"inventory_item_id": str(item_id), "quantity": quantity, "notes": line_notes}
        )

    # Keep ordering consistent with the persisted active snapshot (by row PK).
    # New row IDs are immaterial to commercial content, which is sorted by item ID.
    candidate.subtotal_amount = sum(
        (line.unit_rental_price * line.quantity for line in lines), Decimal("0")
    )
    candidate.total_amount = (
        candidate.subtotal_amount + candidate.delivery_fee - candidate.discount_amount
    )
    candidate.required_deposit_amount = (candidate.total_amount * Decimal("0.25")).quantize(
        Decimal("0.01")
    )
    if candidate.total_amount <= 0:
        raise ValueError("Amendment requires a positive total.")
    candidate.full_clean()
    return TitanAmendmentCandidate(
        draft=candidate,
        lines=tuple(lines),
        request={"reason": reason.strip(), "notes": notes, "lines": canonical_rows},
        base_snapshot=base,
    )
