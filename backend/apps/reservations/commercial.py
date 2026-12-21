from decimal import Decimal

from apps.inventory.models import InventoryItem

from .models import ReservationDraft


def snapshot_inventory_rental_price(*, inventory_item: InventoryItem) -> Decimal:
    return Decimal(inventory_item.rental_price or "0")


def reservation_amounts(*, draft: ReservationDraft, lines):
    lines = list(lines)
    if getattr(draft, "pk", None):
        selections = list(draft.package_selections.all())
        if selections:
            from apps.material_package.projection import dossier_package_billing_breakdown

            breakdown = dossier_package_billing_breakdown(selections=selections, lines=lines)
            subtotal = breakdown.materials_total
            total = subtotal + draft.delivery_fee - draft.discount_amount
            return subtotal, total, (total * Decimal("0.25")).quantize(Decimal("0.01"))
    subtotal = sum((line.unit_rental_price * line.quantity for line in lines), Decimal("0"))
    total = subtotal + draft.delivery_fee - draft.discount_amount
    return subtotal, total, (total * Decimal("0.25")).quantize(Decimal("0.01"))


def recalculate_reservation_draft_totals(*, reservation_draft: ReservationDraft) -> None:
    (
        reservation_draft.subtotal_amount,
        reservation_draft.total_amount,
        reservation_draft.required_deposit_amount,
    ) = reservation_amounts(
        draft=reservation_draft,
        lines=reservation_draft.lines.filter(is_deleted=False),
    )
    reservation_draft.full_clean()
    reservation_draft.save()
