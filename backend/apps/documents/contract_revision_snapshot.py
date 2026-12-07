"""Capture a proposed new dossier revision from explicitly selected, locked data."""

from datetime import UTC, datetime
from decimal import Decimal

from apps.documents.contract_revision_content import freeze_contract_revision_content


def _money(value):
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError("A nonnegative finite Decimal amount is required.")
    rounded = value.quantize(Decimal("0.01"))
    if rounded != value:
        raise ValueError("Contract amount has sub-cent precision.")
    return format(rounded, ".2f")


def _instant(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("A timezone-aware contract date is required.")
    return value.astimezone(UTC).isoformat()


def freeze_new_dossier_revision(*, scope, draft, lines, terms, revision, predecessor_sha256):
    """Capture current proposed values, never reconstruct historical versions.

    The future transactional caller must supply the complete active lines and the exact
    terms selected for rendering, under the appropriate locks. This helper does not query
    or write the database, select terms, verify a signature or apply an amendment.
    """
    if scope not in ("titan", "hahitantsoa") or draft.is_deleted:
        raise ValueError("An active dossier in a supported scope is required.")
    if type(terms) is not dict or not terms:
        raise ValueError("Explicit selected commercial terms are required.")
    if draft.start_at >= draft.end_at:
        raise ValueError("Invalid contract period.")
    content = {
        "start_at": _instant(draft.start_at),
        "end_at": _instant(draft.end_at),
        "customer_id": str(draft.customer_id),
        "public_reference": draft.public_reference,
        "notes": draft.notes,
        "total_amount": _money(draft.total_amount),
        "required_deposit_amount": _money(draft.required_deposit_amount),
        "terms": terms,
        "lines": [],
    }
    if scope == "titan":
        owner_field = "reservation_draft_id"
        content.update(
            subtotal_amount=_money(draft.subtotal_amount),
            delivery_fee=_money(draft.delivery_fee),
            discount_amount=_money(draft.discount_amount),
            discount_reason=draft.discount_reason,
        )
    else:
        owner_field = "event_draft_id"
        content.update(
            event_name=draft.event_name,
            event_type=draft.event_type,
            rental_type=draft.rental_type,
            duration_option=draft.duration_option,
            guest_count=draft.guest_count,
            venue_name=draft.venue_name,
            venue_key=draft.venue_key,
            location_details=draft.location_details,
            service_notes=draft.service_notes,
            bare_rental_composition=draft.bare_rental_composition,
            space_rental_amount=_money(draft.space_rental_amount),
            logistics_amount=_money(draft.logistics_amount),
        )
    seen = set()
    for line in lines:
        if (
            getattr(line, owner_field, None) != draft.pk
            or line.is_deleted
            or line.inventory_item_id in seen
            or type(line.quantity) is not int
            or line.quantity < 1
        ):
            raise ValueError("Invalid or duplicate contract line.")
        seen.add(line.inventory_item_id)
        item = line.inventory_item
        content["lines"].append(
            {
                "inventory_item_id": str(line.inventory_item_id),
                "name": item.name,
                "kind": item.kind,
                "quantity": line.quantity,
                "notes": line.notes,
                "unit_rental_price": _money(line.unit_rental_price),
                "breakage_price": (
                    _money(item.breakage_price) if item.breakage_price is not None else None
                ),
            }
        )
    return freeze_contract_revision_content(
        scope=scope,
        dossier_id=draft.pk,
        revision=revision,
        predecessor_sha256=predecessor_sha256,
        content=content,
    )
