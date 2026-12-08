"""Capture a proposed new dossier revision from explicitly selected, locked data."""

import json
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


def _prepared_document_snapshot(*, scope, draft, document, revision):
    """Capture a new prepared document's stored identity, not historical proof."""
    if scope == "titan":
        owner_field, other_field = "reservation_draft_id", "hahitantsoa_event_draft_id"
        contract_key, amendment_key = "titan.material_contract.v1", "titan.material_amendment.v1"
        contract_type, amendment_type = "material_contract", "material_amendment"
    else:
        owner_field, other_field = "hahitantsoa_event_draft_id", "reservation_draft_id"
        contract_key, amendment_key = "hahitantsoa.contract.v1", "hahitantsoa.contract_amendment.v1"
        contract_type, amendment_type = "contract", "contract_amendment"
    expected_key = contract_key if revision == 1 else amendment_key
    expected_type = contract_type if revision == 1 else amendment_type
    if (
        document.business_scope != scope
        or getattr(document, owner_field) != draft.pk
        or getattr(document, other_field) is not None
        or document.customer_id != draft.customer_id
        or document.reservation_public_reference != draft.public_reference
        or document.template_key != expected_key
        or document.document_type != expected_type
        or document.status != "prepared"
        or document.storage_path
        or document.content_checksum
        or document.pdf_storage_path
        or document.pdf_content_checksum
        or document.pdf_generated_at is not None
        or document.issued_at is not None
        or not document.document_reference
        or not document.template_version
    ):
        raise ValueError("Expected a new prepared contract document for this revision and dossier.")

    customer_fields = (
        "display_name",
        "party_type",
        "email",
        "phone",
        "address",
        "civilite",
        "birth_place",
        "id_type",
        "id_number",
        "id_issue_place",
        "id_duplicata_place",
        "nif",
        "stat",
        "rcs",
        "representative_name",
        "representative_role",
    )
    customer = {field: getattr(document, f"customer_{field}") for field in customer_fields}
    for field in ("birth_date", "id_issue_date", "id_duplicata_date"):
        value = getattr(document, f"customer_{field}")
        customer[field] = value.isoformat() if value is not None else None
    customer["contact_points"] = document.customer_contact_points_snapshot
    bank_fields = ("name", "branch", "account_holder", "account_number", "rib", "iban", "swift_bic")
    return {
        "document_id": str(document.pk),
        "document_reference": document.document_reference,
        "template_key": document.template_key,
        "template_version": document.template_version,
        "document_date": document.document_date.isoformat() if document.document_date else None,
        "valid_until": _instant(document.valid_until) if document.valid_until else None,
        "customer": customer,
        "bank": {field: getattr(document, f"bank_{field}") for field in bank_fields},
        "notes": document.notes,
        "amendment_sequence": document.amendment_sequence,
        "amendment_source_document_id": (
            str(document.amendment_source_document_id)
            if document.amendment_source_document_id
            else None
        ),
    }


def freeze_new_dossier_revision(
    *, scope, draft, lines, terms, revision, predecessor_sha256, prepared_document=None
):
    """Capture current proposed values, never reconstruct historical versions.

    The future transactional caller must supply the complete active lines and the exact
    terms selected for rendering, under the appropriate locks. This helper does not query
    or write the database, select terms, verify a signature or apply an amendment.
    If supplied, the new prepared document must also be locked by the caller.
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
    if prepared_document is not None:
        content["prepared_document"] = _prepared_document_snapshot(
            scope=scope, draft=draft, document=prepared_document, revision=revision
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


def lock_contract_business_lines(*, draft):
    """Caller holds the dossier lock; lock active rows and their inventory records."""
    from apps.inventory.models import InventoryItem

    lines = list(draft.lines.select_for_update().filter(is_deleted=False).order_by("pk"))
    items = {
        item.pk: item
        for item in InventoryItem.objects.select_for_update()
        .filter(pk__in=[line.inventory_item_id for line in lines])
        .order_by("pk")
    }
    for line in lines:
        line.inventory_item = items[line.inventory_item_id]
    return lines


def capture_locked_business_snapshot(*, scope, draft, lines, capture, revision, predecessor_sha256):
    """Bind actual selected renderer input plus current business fields, not inferred terms."""
    frozen, _ = freeze_new_dossier_revision(
        scope=scope,
        draft=draft,
        lines=lines,
        terms={"render_html_sha256": capture["html"]["sha256"]},
        revision=revision,
        predecessor_sha256=predecessor_sha256,
    )
    return json.loads(frozen)["content"]
