"""Shared Titan/Hahitantsoa quantitative availability, read-only.

Active RESERVED blocks are the durable allocation boundary. Quantities come
from their current confirmed business lines, never unconfirmed proformas.
Orphaned or manual blocks retain full-reference exclusion. Stock already
dispatched is not deducted again from the physical on-hand balance.
"""

from collections import defaultdict

from django.conf import settings
from django.db.models import Case, F, IntegerField, Q, Sum, When

from apps.inventory.models import (
    InventoryAvailability,
    InventoryReturnOperationLine,
    InventoryStockMovement,
)
from apps.inventory.period_capacity import peak_commitment


def quantitative_availability_enabled():
    return getattr(settings, "INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED", False) is True


def _owner(titan, hahitantsoa):
    if titan is not None and hahitantsoa is None:
        return ("titan", titan)
    if hahitantsoa is not None and titan is None:
        return ("hahitantsoa", hahitantsoa)
    return None


def _confirmed_quantities(item_ids, owners):
    from apps.hahitantsoa.models import HahitantsoaEventDraftLine
    from apps.reservations.models import ReservationDraftLine

    result = {}
    for scope, model, owner_field in (
        ("titan", ReservationDraftLine, "reservation_draft"),
        ("hahitantsoa", HahitantsoaEventDraftLine, "event_draft"),
    ):
        ids = [pk for domain, pk in owners if domain == scope]
        if not ids:
            continue
        rows = (
            model.objects.filter(
                inventory_item_id__in=item_ids,
                is_deleted=False,
                **{
                    f"{owner_field}_id__in": ids,
                    f"{owner_field}__is_deleted": False,
                    f"{owner_field}__status": "confirmed",
                },
            )
            .values("inventory_item_id", f"{owner_field}_id")
            .annotate(total=Sum("quantity"))
        )
        for row in rows:
            key = (row["inventory_item_id"], (scope, row[f"{owner_field}_id"]))
            result[key] = row["total"]
    return result


def _outstanding_quantities(item_ids, owners, at):
    """Per-dossier net units out, using the same return/breakage basis as stock truth."""
    titan_ids = [pk for scope, pk in owners if scope == "titan"]
    event_ids = [pk for scope, pk in owners if scope == "hahitantsoa"]
    if not owners:
        return {}
    rows = (
        InventoryStockMovement.objects.filter(
            Q(reservation_draft_id__in=titan_ids) | Q(hahitantsoa_event_draft_id__in=event_ids),
            inventory_item_id__in=item_ids,
            effective_at__lte=at,
            movement_type__in=("outbound_delivery", "inbound_return"),
        )
        .exclude(source_label="Initial inventory import")
        .values("inventory_item_id", "reservation_draft_id", "hahitantsoa_event_draft_id")
        .annotate(
            outbound=Sum("quantity", filter=Q(movement_type="outbound_delivery")),
            returned=Sum("quantity", filter=Q(movement_type="inbound_return")),
        )
    )
    balance = {}
    outbound = {}
    for row in rows:
        owner = _owner(row["reservation_draft_id"], row["hahitantsoa_event_draft_id"])
        if owner is not None:
            key = (row["inventory_item_id"], owner)
            outbound[key] = row["outbound"] or 0
            balance[key] = outbound[key] - (row["returned"] or 0)
    breakage = Case(
        When(
            conforming_quantity=F("expected_quantity") - F("breakage_quantity"),
            then=F("breakage_quantity"),
        ),
        default=F("damaged_quantity") + F("missing_quantity"),
        output_field=IntegerField(),
    )
    returns = (
        InventoryReturnOperationLine.objects.filter(
            Q(return_operation__reservation_draft_id__in=titan_ids)
            | Q(return_operation__hahitantsoa_event_draft_id__in=event_ids),
            inventory_item_id__in=item_ids,
            return_operation__status="validated",
            return_operation__validated_at__lte=at,
        )
        .values(
            "inventory_item_id",
            "return_operation__reservation_draft_id",
            "return_operation__hahitantsoa_event_draft_id",
        )
        .annotate(total=Sum(breakage), expected=Sum("expected_quantity"))
    )
    for row in returns:
        owner = _owner(
            row["return_operation__reservation_draft_id"],
            row["return_operation__hahitantsoa_event_draft_id"],
        )
        key = (row["inventory_item_id"], owner)
        balance[key] = min(
            balance.get(key, 0) - (row["total"] or 0),
            outbound.get(key, 0) - (row["expected"] or 0),
        )
    return {key: max(0, value) for key, value in balance.items()}


def period_commitments(item_ids, *, at, start_at, end_at, exclude_owner=None):
    """Return (peak on-hand commitment, hard block, own out) per inventory ID."""
    item_ids = tuple(item_ids)
    if not item_ids:
        return {}
    rows = list(
        InventoryAvailability.objects.filter(
            inventory_item_id__in=item_ids,
            is_deleted=False,
            status__in=("blocked", "reserved"),
            start_at__lt=end_at,
            end_at__gt=start_at,
        ).values(
            "inventory_item_id",
            "reservation_draft_id",
            "hahitantsoa_event_draft_id",
            "status",
            "start_at",
            "end_at",
        )
    )
    owners = set()
    for row in rows:
        owner = _owner(row["reservation_draft_id"], row["hahitantsoa_event_draft_id"])
        if owner is not None:
            owners.add(owner)
    quantities = _confirmed_quantities(item_ids, owners)
    outstanding = _outstanding_quantities(item_ids, owners, at)
    intervals = defaultdict(list)
    hard = set()
    own_out = {}
    for row in rows:
        item_id = row["inventory_item_id"]
        owner = _owner(row["reservation_draft_id"], row["hahitantsoa_event_draft_id"])
        key = (item_id, owner)
        quantity = quantities.get(key)
        if row["status"] != "reserved" or not quantity:
            hard.add(item_id)
            continue
        delivered = min(quantity, outstanding.get(key, 0))
        if owner == exclude_owner:
            own_out[item_id] = delivered
            continue
        intervals[item_id].append((owner, row["start_at"], row["end_at"], quantity - delivered))
    return {
        item_id: (
            peak_commitment(intervals[item_id], start_at=start_at, end_at=end_at),
            item_id in hard,
            own_out.get(item_id, 0),
        )
        for item_id in item_ids
    }
