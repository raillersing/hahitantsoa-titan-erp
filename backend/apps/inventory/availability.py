from datetime import datetime

from django.db.models import QuerySet

from apps.inventory.models import (
    InventoryAvailability,
    InventoryAvailabilityStatus,
    InventoryItem,
)

UNAVAILABLE_AVAILABILITY_STATUSES = (
    InventoryAvailabilityStatus.BLOCKED.value,
    InventoryAvailabilityStatus.RESERVED.value,
)


def validate_availability_period(*, start_at: datetime, end_at: datetime) -> None:
    if end_at <= start_at:
        raise ValueError("end_at must be greater than start_at")


def get_inventory_availability_conflicts(
    *,
    inventory_item: InventoryItem,
    start_at: datetime,
    end_at: datetime,
) -> QuerySet[InventoryAvailability]:
    validate_availability_period(start_at=start_at, end_at=end_at)

    return InventoryAvailability.objects.filter(
        inventory_item=inventory_item,
        is_deleted=False,
        status__in=UNAVAILABLE_AVAILABILITY_STATUSES,
        start_at__lt=end_at,
        end_at__gt=start_at,
    ).order_by("start_at", "end_at")


def available_inventory_quantity(
    *,
    inventory_item: InventoryItem,
    start_at: datetime,
    end_at: datetime,
    exclude_owner=None,
) -> int | None:
    """Authoritative residual capacity for a shared item; None means legacy basis."""
    from apps.inventory.quantity_availability import quantitative_availability_enabled

    if not quantitative_availability_enabled():
        return None
    if inventory_item.kind not in ("article", "material"):
        return None
    from apps.inventory.stock_selectors import inventory_stock_summaries

    summaries = inventory_stock_summaries(
        [inventory_item], start_at=start_at, end_at=end_at, exclude_owner=exclude_owner
    )
    return summaries[inventory_item.pk]["available_stock"]


def is_inventory_item_available(
    *,
    inventory_item: InventoryItem,
    start_at: datetime,
    end_at: datetime,
    requested_quantity: int = 1,
    exclude_owner=None,
) -> bool:
    if type(requested_quantity) is not int or requested_quantity < 1:
        return False
    quantity = available_inventory_quantity(
        inventory_item=inventory_item,
        start_at=start_at,
        end_at=end_at,
        exclude_owner=exclude_owner,
    )
    if quantity is not None:
        return requested_quantity <= quantity
    conflicts = get_inventory_availability_conflicts(
        inventory_item=inventory_item, start_at=start_at, end_at=end_at
    )
    if exclude_owner is not None:
        scope, owner_id = exclude_owner
        if scope == "titan":
            conflicts = conflicts.exclude(reservation_draft_id=owner_id)
        elif scope == "hahitantsoa":
            conflicts = conflicts.exclude(hahitantsoa_event_draft_id=owner_id)
        else:
            raise ValueError("Invalid stock owner.")
    return not conflicts.exists()
