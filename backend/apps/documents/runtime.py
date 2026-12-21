from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.documents.commercial import (
    CommercialDocumentCustomerContactPointContext,
    build_reservation_draft_commercial_document_context,
)
from apps.documents.excess_receivable import build_excess_receivable_invoice_context
from apps.documents.formatting import (
    _format_ariary_amount,
    format_ariary_amount_in_words,
    parse_hahitantsoa_service_lines,
    parse_hahitantsoa_services_total,
)
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.documents.payment_receipts import (
    build_payment_receipt_context,
    payment_receipt_template_key,
)
from apps.documents.rendering import resolve_document_template_path
from apps.hahitantsoa.composition import (
    BARE_RENTAL_LABEL,
    default_bare_rental_composition,
)


class DocumentRuntimeGenerationError(ValueError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def _invoice_period_context(document_instance, event_draft):
    snapshot = document_instance.event_period_snapshot
    if snapshot is None:
        start, end = event_draft.start_at, event_draft.end_at
        label = event_draft.get_duration_option_display()
    else:
        try:
            if not isinstance(snapshot, dict):
                raise ValueError
            start = parse_datetime(snapshot["start_at"])
            end = parse_datetime(snapshot["end_at"])
            label = snapshot["duration_label"]
            if (
                start is None
                or end is None
                or timezone.is_naive(start)
                or timezone.is_naive(end)
                or end <= start
                or not isinstance(label, str)
                or not label.strip()
                or snapshot.get("duration_option") not in {"day", "night_1", "night_2"}
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            raise DocumentRuntimeGenerationError(
                "L'instantané de période du document est invalide.",
                code="invalid_event_period_snapshot",
            ) from error
    hours, minutes = divmod(int((end - start).total_seconds() // 60), 60)
    return {
        "start_at": start,
        "end_at": end,
        "duration_label": label,
        "duration_hours": hours,
        "duration_minutes": minutes,
        "ends_next_day": timezone.localtime(end).date() > timezone.localtime(start).date(),
        "legacy_current_period": snapshot is None,
    }


PAYMENT_RECEIPT_PAYMENT_NOT_FOUND = "payment_receipt_payment_not_found"
HAHITANTSOA_EVENT_DRAFT_PREVIEW_TEMPLATE_KEYS = frozenset(
    {
        "hahitantsoa.proforma.v1",
        "hahitantsoa.contract.v1",
        "hahitantsoa.liability_release.v1",
        "hahitantsoa.delivery_note.v1",
        "hahitantsoa.preparation_sheet.v1",
        "hahitantsoa.breakage_repair_invoice.v1",
        "hahitantsoa.invoice.v1",
        "hahitantsoa.contract_amendment.v1",
        "shared.preparation_sheet.v1",
        "shared.return_note.v1",
    }
)
TITAN_RESERVATION_DRAFT_PREVIEW_TEMPLATE_KEYS = frozenset(
    {
        "titan.proforma.v1",
        "titan.material_contract.v1",
        "titan.material_amendment.v1",
        "titan.delivery_note.v1",
        "titan.invoice.v1",
        "titan.breakage_repair_invoice.v1",
        "shared.preparation_sheet.v1",
        "shared.return_note.v1",
    }
)


@dataclass(frozen=True)
class DocumentGenerationResult:
    document_instance: DocumentInstance
    html_content: str
    content_checksum: str
    contract_render_capture: dict | None = None


def _reservation_document_context(*, document_instance: DocumentInstance, candidate=None):
    draft = document_instance.reservation_draft if candidate is None else candidate.draft
    context = build_reservation_draft_commercial_document_context(
        reservation_draft=draft,
        template_key=document_instance.template_key,
        selected_lines=None if candidate is None else candidate.lines,
    )
    contact_points = tuple(
        CommercialDocumentCustomerContactPointContext(
            kind=contact_point.get("kind", ""),
            value=contact_point.get("value", ""),
            label=contact_point.get("label", ""),
        )
        for contact_point in document_instance.customer_contact_points_snapshot
        if contact_point.get("kind") in {"email", "phone"} and contact_point.get("value")
    )
    if not contact_points:
        contact_points = tuple(
            CommercialDocumentCustomerContactPointContext(kind=kind, value=value, label="")
            for kind, value in (
                ("phone", document_instance.customer_phone),
                ("email", document_instance.customer_email),
            )
            if value
        )
    customer = replace(
        context.reservation_draft.customer,
        display_name=document_instance.customer_display_name,
        party_type=document_instance.customer_party_type,
        email=document_instance.customer_email,
        phone=document_instance.customer_phone,
        contact_points=contact_points,
        address=document_instance.customer_address,
        civilite=document_instance.customer_civilite,
        birth_date=document_instance.customer_birth_date,
        birth_place=document_instance.customer_birth_place,
        id_type=document_instance.customer_id_type,
        id_number=document_instance.customer_id_number,
        id_issue_date=document_instance.customer_id_issue_date,
        id_issue_place=document_instance.customer_id_issue_place,
        id_duplicata_date=document_instance.customer_id_duplicata_date,
        id_duplicata_place=document_instance.customer_id_duplicata_place,
        nif=document_instance.customer_nif,
        stat=document_instance.customer_stat,
        rcs=document_instance.customer_rcs,
        representative_name=document_instance.customer_representative_name,
        representative_role=document_instance.customer_representative_role,
    )
    return replace(
        context,
        reservation_draft=replace(context.reservation_draft, customer=customer),
    )


def _document_contact_displays(*, document_instance: DocumentInstance) -> tuple[str, str]:
    """Return all snapshotted phones and emails for approved document rendering."""
    contact_points = tuple(
        contact_point
        for contact_point in document_instance.customer_contact_points_snapshot
        if contact_point.get("kind") in {"email", "phone"} and contact_point.get("value")
    )

    def values_for(kind: str, legacy_value: str) -> str:
        values = [
            str(contact_point["value"])
            for contact_point in contact_points
            if contact_point["kind"] == kind
        ]
        if legacy_value and legacy_value not in values:
            values.append(legacy_value)
        return " · ".join(values)

    return (
        values_for("phone", document_instance.customer_phone),
        values_for("email", document_instance.customer_email),
    )


def _resolve_proforma_reference(document_instance: DocumentInstance) -> str:
    """Resolve the authoritative proforma reference for a document instance."""
    template_key = getattr(document_instance, "template_key", "")
    if template_key in {"titan.proforma.v1", "hahitantsoa.proforma.v1"}:
        return document_instance.document_reference or (
            f"{document_instance.reservation_public_reference}-PF"
            if document_instance.reservation_public_reference
            else ""
        )

    if getattr(document_instance, "reservation_draft_id", None):
        pf_doc = (
            DocumentInstance.objects.filter(
                reservation_draft_id=document_instance.reservation_draft_id,
                template_key="titan.proforma.v1",
            )
            .exclude(status="voided")
            .order_by("-created_at")
            .first()
        )
        if pf_doc and pf_doc.document_reference:
            return pf_doc.document_reference
    elif getattr(document_instance, "hahitantsoa_event_draft_id", None):
        pf_doc = (
            DocumentInstance.objects.filter(
                hahitantsoa_event_draft_id=document_instance.hahitantsoa_event_draft_id,
                template_key="hahitantsoa.proforma.v1",
            )
            .exclude(status="voided")
            .order_by("-created_at")
            .first()
        )
        if pf_doc and pf_doc.document_reference:
            return pf_doc.document_reference

    pub_ref = (
        getattr(document_instance, "reservation_public_reference", "")
        or getattr(getattr(document_instance, "reservation_draft", None), "public_reference", "")
        or getattr(
            getattr(document_instance, "hahitantsoa_event_draft", None), "public_reference", ""
        )
    )
    if pub_ref:
        return pub_ref if pub_ref.endswith("-PF") else f"{pub_ref}-PF"

    doc_ref = getattr(document_instance, "document_reference", "") or ""
    if doc_ref.endswith("-PF"):
        return doc_ref
    for suffix in ("-CT", "-BL", "-BR", "-FA", "-FC", "-FP", "-DR", "-AV"):
        if doc_ref.endswith(suffix):
            return f"{doc_ref[: -len(suffix)]}-PF"
    return f"{doc_ref}-PF" if doc_ref else ""


def _resolve_invoice_reference(document_instance: DocumentInstance) -> str:
    """Resolve the authoritative invoice reference for a document instance if one exists."""
    template_key = getattr(document_instance, "template_key", "")
    if template_key in {"titan.invoice.v1", "hahitantsoa.invoice.v1"}:
        return document_instance.document_reference or ""

    if getattr(document_instance, "reservation_draft_id", None):
        inv_doc = (
            DocumentInstance.objects.filter(
                reservation_draft_id=document_instance.reservation_draft_id,
                template_key="titan.invoice.v1",
            )
            .exclude(status=DocumentInstanceStatus.VOIDED)
            .order_by("-created_at")
            .first()
        )
        if inv_doc and inv_doc.document_reference:
            return inv_doc.document_reference
    elif getattr(document_instance, "hahitantsoa_event_draft_id", None):
        inv_doc = (
            DocumentInstance.objects.filter(
                hahitantsoa_event_draft_id=document_instance.hahitantsoa_event_draft_id,
                template_key="hahitantsoa.invoice.v1",
            )
            .exclude(status=DocumentInstanceStatus.VOIDED)
            .order_by("-created_at")
            .first()
        )
        if inv_doc and inv_doc.document_reference:
            return inv_doc.document_reference

    return ""


def _build_hahitantsoa_contract_runtime_context(
    *, document_instance: DocumentInstance, candidate=None
) -> dict[str, object]:
    linked_event_draft = (
        document_instance.hahitantsoa_event_draft if candidate is None else candidate.draft
    )
    from apps.hahitantsoa.commercial_terms import (
        get_hahitantsoa_commercial_terms,
        get_hahitantsoa_contract_article_3_access_text,
        get_hahitantsoa_event_draft_access_schedule,
    )

    terms = get_hahitantsoa_commercial_terms()

    event_lines = (
        linked_event_draft.lines.filter(is_deleted=False)
        .select_related("inventory_item", "event_draft__customer")
        .order_by("created_at", "id")
        if candidate is None
        else candidate.lines
    )
    material_lines = tuple(
        {
            "inventory_item_id": str(line.inventory_item.pk),
            "inventory_item_name": line.inventory_item.name,
            "inventory_item_kind": line.inventory_item.kind,
            "quantity": line.quantity,
            "notes": (
                line.notes
                if line.notes and line.notes.strip() != line.inventory_item.name.strip()
                else ""
            ),
            "sub_items": (),
            "unit_price": _format_ariary_amount(line.unit_rental_price),
            "total_price": _format_ariary_amount(line.unit_rental_price * line.quantity),
            "breakage_price": (
                _format_ariary_amount(line.inventory_item.breakage_price)
                if getattr(line.inventory_item, "breakage_price", None)
                else None
            ),
        }
        for line in event_lines
    )

    venue_name = linked_event_draft.venue_name or "Salle de réception Hahitantsoa"
    snapshot = document_instance.bare_rental_composition_snapshot
    if snapshot and snapshot.get("legacy"):
        venue_line_name = snapshot["label"]
        venue_sub_items = tuple(snapshot["items"])
    else:
        venue_line_name = BARE_RENTAL_LABEL
        composition = (
            snapshot["items"]
            if snapshot
            else (
                linked_event_draft.bare_rental_composition
                if linked_event_draft.bare_rental_composition is not None
                else default_bare_rental_composition()
            )
        )
        venue_sub_items = tuple(
            row["label"] if row["quantity"] == 1 else f"{row['quantity']:03d} {row['label']}"
            for row in composition
        )
    venue_line = {
        "inventory_item_name": venue_line_name,
        "inventory_item_kind": "venue",
        "quantity": 1,
        "notes": venue_name,
        "sub_items": venue_sub_items,
        "unit_price": _format_ariary_amount(linked_event_draft.space_rental_amount),
        "total_price": _format_ariary_amount(linked_event_draft.space_rental_amount),
        "breakage_price": None,
    }

    service_lines = tuple(
        {
            "inventory_item_name": service["name"],
            "inventory_item_kind": "service",
            "quantity": service["quantity"],
            "notes": "",
            "sub_items": (),
            "unit_price": (
                _format_ariary_amount(service["total_price"] / service["quantity"])
                if service["priced"]
                else "—"
            ),
            "total_price": (
                _format_ariary_amount(service["total_price"]) if service["priced"] else "—"
            ),
            "breakage_price": None,
        }
        for service in parse_hahitantsoa_service_lines(linked_event_draft.service_notes)
    )

    lines = (venue_line, *service_lines, *material_lines)

    venue_amount = Decimal(str(linked_event_draft.space_rental_amount or 0))
    package_rows = ()
    persisted_selections = (
        list(
            linked_event_draft.package_selections.select_related("package").order_by(
                "package_name", "id"
            )
        )
        if getattr(linked_event_draft, "pk", None)
        else []
    )
    if persisted_selections:
        from apps.material_package.projection import dossier_package_billing_breakdown

        event_lines_list = list(event_lines)
        breakdown = dossier_package_billing_breakdown(
            selections=persisted_selections, lines=event_lines_list
        )
        materials_total = breakdown.materials_total
        package_rows = tuple(
            {
                "inventory_item_name": sel.package_name or sel.package.name,
                "inventory_item_kind": "material_pack",
                "quantity": sel.quantity,
                "notes": "Pack matériel",
                "sub_items": (),
                "unit_price": _format_ariary_amount(sel.unit_price),
                "total_price": _format_ariary_amount(Decimal(sel.unit_price) * sel.quantity),
                "breakage_price": None,
            }
            for sel in persisted_selections
        )
        if document_instance.document_type in {
            "proforma",
            "contract",
            "contract_amendment",
            "invoice",
        }:
            # Show frozen packs + complementary individual quantities to avoid double billing.
            billable_material_lines = tuple(
                {
                    **row,
                    "quantity": breakdown.extra_quantities.get(line.inventory_item_id, 0),
                    "total_price": _format_ariary_amount(
                        line.unit_rental_price
                        * breakdown.extra_quantities.get(line.inventory_item_id, 0)
                    ),
                    "notes": f"Complément hors pack ({row['notes']})"
                    if row["notes"]
                    else "Complément hors pack",
                }
                for line, row in zip(event_lines_list, material_lines)
                if breakdown.extra_quantities.get(line.inventory_item_id, 0) > 0
            )
            lines = (venue_line, *service_lines, *package_rows, *billable_material_lines)
    else:
        materials_total = sum(
            (Decimal(str(line.unit_rental_price * line.quantity)) for line in event_lines),
            Decimal("0"),
        )
    services_total = parse_hahitantsoa_services_total(linked_event_draft.service_notes)
    calculated_total = (venue_amount + materials_total + services_total).quantize(Decimal("0.01"))
    if calculated_total == Decimal("0.00") and linked_event_draft.total_amount:
        calculated_total = Decimal(str(linked_event_draft.total_amount)).quantize(Decimal("0.01"))

    customer_phone_contacts, customer_email_contacts = _document_contact_displays(
        document_instance=document_instance
    )
    custom_event_type = ""
    if linked_event_draft.notes and "Type d'événement:" in linked_event_draft.notes:
        import re

        match = re.search(r"\[?Type d'événement:\s*([^\]\n]+)\]?", linked_event_draft.notes)
        if match:
            custom_event_type = match.group(1).strip()

    return {
        "template": {
            "label": document_instance.template_label,
            "key": document_instance.template_key,
        },
        "event_draft": {
            "invoice_period": _invoice_period_context(document_instance, linked_event_draft),
            "customer_id": document_instance.customer_id,
            "public_reference": linked_event_draft.public_reference,
            "party_type": document_instance.customer_party_type,
            "event_name": linked_event_draft.event_name,
            "event_type": (
                custom_event_type
                if custom_event_type
                else (
                    linked_event_draft.get_event_type_display()
                    if hasattr(linked_event_draft, "get_event_type_display")
                    else (linked_event_draft.event_type or "Autre")
                )
            ),
            "event_type_raw": linked_event_draft.event_type,
            "venue_name": linked_event_draft.venue_name,
            "location_details": linked_event_draft.location_details,
            "service_notes": linked_event_draft.service_notes,
            "start_at": linked_event_draft.start_at,
            "end_at": linked_event_draft.end_at,
            "notes": linked_event_draft.notes,
            "customer_display_name": document_instance.customer_display_name,
            "customer_email": document_instance.customer_email,
            "customer_phone": document_instance.customer_phone,
            "customer_phone_contacts": customer_phone_contacts,
            "customer_email_contacts": customer_email_contacts,
            "customer_contacts": " · ".join(
                value for value in (customer_phone_contacts, customer_email_contacts) if value
            ),
            "customer_address": document_instance.customer_address,
            "customer_civilite": document_instance.customer_civilite,
            "customer_birth_date": document_instance.customer_birth_date,
            "customer_birth_place": document_instance.customer_birth_place,
            "customer_id_type": document_instance.customer_id_type,
            "customer_id_number": document_instance.customer_id_number,
            "customer_id_issue_date": document_instance.customer_id_issue_date,
            "customer_id_issue_place": document_instance.customer_id_issue_place,
            "customer_id_duplicata_date": document_instance.customer_id_duplicata_date,
            "customer_id_duplicata_place": document_instance.customer_id_duplicata_place,
            "customer_nif": document_instance.customer_nif,
            "customer_stat": document_instance.customer_stat,
            "customer_rcs": document_instance.customer_rcs,
            "customer_representative_name": document_instance.customer_representative_name,
            "customer_representative_role": document_instance.customer_representative_role,
            "rental_type": linked_event_draft.rental_type,
            "rental_type_display": linked_event_draft.get_rental_type_display(),
            "duration_option": linked_event_draft.duration_option,
            "access_schedule": get_hahitantsoa_event_draft_access_schedule(
                event_draft=linked_event_draft
            ),
            "article_3_access_text": get_hahitantsoa_contract_article_3_access_text(
                event_draft=linked_event_draft
            ),
            "contract_validity_days": terms.contract_validity_days,
            "contract_valid_until": (
                document_instance.valid_until.strftime("%d/%m/%Y")
                if document_instance.valid_until
                else ""
            ),
            "guest_count": linked_event_draft.guest_count,
            "required_deposit_amount": _format_ariary_amount(
                linked_event_draft.required_deposit_amount
            ),
            "space_rental_amount": _format_ariary_amount(linked_event_draft.space_rental_amount),
            "total_amount": _format_ariary_amount(calculated_total),
            "invoice_amount_decimal": calculated_total,
            "sub_total": _format_ariary_amount(calculated_total),
            "discount": "0,00",
            "total_amount_in_words": format_ariary_amount_in_words(calculated_total),
            "proforma_reference": _resolve_proforma_reference(document_instance),
            "invoice_reference": _resolve_invoice_reference(document_instance),
            "lines": lines,
        },
    }


def preview_hahitantsoa_event_draft_document_html(
    *, event_draft, template_key: str, candidate=None
) -> str:
    """Render an official Hahitantsoa document with live draft data without persisting it."""
    if template_key not in HAHITANTSOA_EVENT_DRAFT_PREVIEW_TEMPLATE_KEYS:
        raise DocumentRuntimeGenerationError(
            "This Hahitantsoa document is not available for a draft preview.",
            code="hahitantsoa_document_preview_template_not_supported",
        )

    # Import lazily: services imports this runtime module for persisted generation.
    from apps.documents.services import hahitantsoa_event_draft_document_instance_kwargs

    preview_instance = DocumentInstance(
        **hahitantsoa_event_draft_document_instance_kwargs(
            event_draft=event_draft,
            template_key=template_key,
            actor_id=None,
            notes="",
        )
    )
    context = _build_hahitantsoa_contract_runtime_context(
        document_instance=preview_instance, candidate=candidate
    )
    template_path = resolve_document_template_path(template_key)
    if template_path is None:
        raise DocumentRuntimeGenerationError(
            "The approved Hahitantsoa document template could not be resolved.",
            code="hahitantsoa_document_preview_template_not_found",
        )

    from apps.common.sequences import peek_next_public_reference
    from apps.documents.models import NumberingSequenceType

    doc_date = preview_instance.document_date
    doc_ref = preview_instance.document_reference
    invoice_ref = ""

    existing_invoice = (
        event_draft.document_instances.filter(document_type="invoice")
        .exclude(status=DocumentInstanceStatus.VOIDED)
        .first()
    )
    if existing_invoice:
        invoice_ref = existing_invoice.document_reference

    if template_key == "hahitantsoa.invoice.v1":
        from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES

        confirmed_payments = event_draft.payments.filter(
            payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES
        )
        total_paid = sum((p.amount for p in confirmed_payments), Decimal("0.00"))
        is_fully_paid = event_draft.total_amount > 0 and total_paid >= event_draft.total_amount
        latest_payment = confirmed_payments.order_by("-paid_at", "-created_at").first()
        latest_payment_date = (
            (
                latest_payment.paid_at.date()
                if latest_payment.paid_at
                else latest_payment.created_at.date()
            )
            if latest_payment
            else None
        )
        if existing_invoice:
            doc_ref = existing_invoice.document_reference
            doc_date = existing_invoice.document_date or (
                latest_payment_date or timezone.localdate() if is_fully_paid else None
            )
        else:
            doc_ref = peek_next_public_reference(
                brand="hahitantsoa", sequence_type=NumberingSequenceType.INVOICE
            )
            doc_date = (latest_payment_date or timezone.localdate()) if is_fully_paid else None
    elif template_key == "hahitantsoa.delivery_note.v1":
        existing_bl = (
            event_draft.document_instances.filter(document_type="delivery_note")
            .exclude(status=DocumentInstanceStatus.VOIDED)
            .first()
        )
        if existing_bl:
            doc_ref = existing_bl.document_reference
            doc_date = existing_bl.document_date
        else:
            doc_ref = peek_next_public_reference(
                brand="hahitantsoa", sequence_type=NumberingSequenceType.DELIVERY_NOTE
            )
            if doc_date is None:
                doc_date = timezone.localtime(event_draft.start_at).date()

    html_content = render_to_string(
        template_path,
        {
            "context": context,
            "bank": {
                "name": preview_instance.bank_name,
                "branch": preview_instance.bank_branch,
                "account_holder": preview_instance.bank_account_holder,
                "account_number": preview_instance.bank_account_number,
                "rib": preview_instance.bank_rib,
                "iban": preview_instance.bank_iban,
                "swift_bic": preview_instance.bank_swift_bic,
            },
            "document": {
                "date": doc_date,
                "reference": doc_ref,
                "proforma_reference": (
                    event_draft.public_reference
                    if str(event_draft.public_reference).endswith("-PF")
                    else f"{event_draft.public_reference}-PF"
                ),
                "invoice_reference": invoice_ref,
            },
        },
    )
    if not html_content or not html_content.strip():
        raise DocumentRuntimeGenerationError(
            "Preview document HTML content is empty or invalid.",
            code="empty_hahitantsoa_document_preview_html",
        )
    return html_content


def preview_reservation_draft_document_html(
    *, reservation_draft, template_key: str, candidate=None
) -> str:
    """Render an official Titan document with live draft data without persisting it."""
    if template_key not in TITAN_RESERVATION_DRAFT_PREVIEW_TEMPLATE_KEYS:
        raise DocumentRuntimeGenerationError(
            "This Titan document is not available for a draft preview.",
            code="titan_document_preview_template_not_supported",
        )

    from apps.documents.services import (
        build_reservation_draft_commercial_document_context,
        commercial_document_context_to_document_instance_kwargs,
    )

    context = build_reservation_draft_commercial_document_context(
        reservation_draft=reservation_draft,
        template_key=template_key,
    )
    preview_instance = DocumentInstance(
        **commercial_document_context_to_document_instance_kwargs(
            reservation_draft=reservation_draft,
            context=context,
            actor_id=None,
            notes="",
        )
    )
    preview_instance.reservation_draft = reservation_draft
    runtime_context = _reservation_document_context(
        document_instance=preview_instance, candidate=candidate
    )
    template_path = resolve_document_template_path(template_key)
    if template_path is None:
        template_path = context.template.template_path

    bank = {
        "name": preview_instance.bank_name,
        "branch": preview_instance.bank_branch,
        "account_holder": preview_instance.bank_account_holder,
        "account_number": preview_instance.bank_account_number,
        "rib": preview_instance.bank_rib,
        "iban": preview_instance.bank_iban,
        "swift_bic": preview_instance.bank_swift_bic,
    }

    from apps.common.sequences import peek_next_public_reference
    from apps.documents.models import NumberingSequenceType

    doc_date = preview_instance.document_date
    doc_ref = preview_instance.document_reference or reservation_draft.public_reference
    invoice_ref = ""

    existing_invoice = (
        reservation_draft.document_instances.filter(document_type="invoice")
        .exclude(status=DocumentInstanceStatus.VOIDED)
        .first()
    )
    if existing_invoice:
        invoice_ref = existing_invoice.document_reference

    if template_key == "titan.invoice.v1":
        from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES

        confirmed_payments = reservation_draft.payments.filter(
            payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES
        )
        total_paid = sum((p.amount for p in confirmed_payments), Decimal("0.00"))
        is_fully_paid = (
            reservation_draft.total_amount > 0 and total_paid >= reservation_draft.total_amount
        )
        latest_payment = confirmed_payments.order_by("-paid_at", "-created_at").first()
        latest_payment_date = (
            (
                latest_payment.paid_at.date()
                if latest_payment.paid_at
                else latest_payment.created_at.date()
            )
            if latest_payment
            else None
        )
        if existing_invoice:
            doc_ref = existing_invoice.document_reference
            doc_date = existing_invoice.document_date or (
                latest_payment_date or timezone.localdate() if is_fully_paid else None
            )
        else:
            doc_ref = peek_next_public_reference(
                brand="titan", sequence_type=NumberingSequenceType.INVOICE
            )
            doc_date = (latest_payment_date or timezone.localdate()) if is_fully_paid else None
    elif template_key == "titan.delivery_note.v1":
        existing_bl = (
            reservation_draft.document_instances.filter(document_type="delivery_note")
            .exclude(status=DocumentInstanceStatus.VOIDED)
            .first()
        )
        if existing_bl:
            doc_ref = existing_bl.document_reference
            doc_date = existing_bl.document_date
        else:
            doc_ref = peek_next_public_reference(
                brand="titan", sequence_type=NumberingSequenceType.DELIVERY_NOTE
            )
            if doc_date is None and reservation_draft.start_at:
                doc_date = timezone.localtime(reservation_draft.start_at).date() - timedelta(days=1)

    render_context = {
        "context": runtime_context,
        "bank": bank,
        "document": {
            "date": doc_date,
            "reference": doc_ref,
            "proforma_reference": (
                reservation_draft.public_reference
                if str(reservation_draft.public_reference).endswith("-PF")
                else f"{reservation_draft.public_reference}-PF"
            ),
            "invoice_reference": invoice_ref,
        },
    }
    html_content = render_to_string(template_path, render_context)
    if not html_content or not html_content.strip():
        raise DocumentRuntimeGenerationError(
            "Preview document HTML content is empty or invalid.",
            code="empty_titan_document_preview_html",
        )
    return html_content


def calculate_document_html_checksum(html_content: str) -> str:
    return hashlib.sha256(html_content.encode("utf-8")).hexdigest()


def build_document_artifact_storage_path(document_instance, content_checksum: str) -> str:
    """Return a deterministic relative path for the HTML artifact.
    Includes the document instance PK and a prefix of the checksum.
    """
    safe_checksum = content_checksum[:12]
    return f"documents/{document_instance.id}/{safe_checksum}.html"


def store_document_html_artifact(
    document_instance, html_content: str, content_checksum: str
) -> str:
    """Save the HTML content to the default storage and return the relative path.
    Uses UTF-8 encoding.
    """
    path = build_document_artifact_storage_path(document_instance, content_checksum)
    if not default_storage.exists(path):
        default_storage.save(path, ContentFile(html_content.encode("utf-8")))
    return path


def _complementary_delivery_context(document_instance, context):
    """Render only the item lines of an explicitly linked complementary dispatch."""
    if document_instance.template_key not in {
        "titan.delivery_note.v1",
        "hahitantsoa.delivery_note.v1",
    }:
        return context

    from apps.logistics.models import LogisticsAmendmentCorrectionKind

    events = list(
        document_instance.logistics_events.filter(
            correction_kind=LogisticsAmendmentCorrectionKind.COMPLEMENTARY_OUTBOUND
        )[:2]
    )
    if not events:
        return context
    if len(events) != 1:
        raise DocumentRuntimeGenerationError(
            "Ambiguous complementary delivery document.",
            code="invalid_complementary_delivery_context",
        )
    event = events[0]
    if (
        event.reservation_draft_id != document_instance.reservation_draft_id
        or event.hahitantsoa_event_draft_id != document_instance.hahitantsoa_event_draft_id
        or event.contract_revision_application_id is None
        or event.contract_revision_application_id
        != document_instance.effective_contract_application_id
        or event.operation != "outbound"
        or event.status != "completed"
        or document_instance.status != DocumentInstanceStatus.PREPARED
    ):
        raise DocumentRuntimeGenerationError(
            "Invalid or previously generated complementary delivery document.",
            code="invalid_complementary_delivery_context",
        )
    rows = list(event.item_lines.select_related("inventory_item").order_by("pk"))
    if (
        not rows
        or any(row.quantity <= 0 for row in rows)
        or len({row.inventory_item_id for row in rows}) != len(rows)
    ):
        raise DocumentRuntimeGenerationError(
            "Complementary delivery requires distinct items with positive quantities.",
            code="invalid_complementary_delivery_context",
        )
    if document_instance.template_key == "titan.delivery_note.v1":
        draft_context = context.reservation_draft
        by_item = {line.inventory_item_id: line for line in draft_context.lines}
        if any(
            row.inventory_item_id not in by_item
            or row.quantity > by_item[row.inventory_item_id].quantity
            for row in rows
        ):
            raise DocumentRuntimeGenerationError(
                "Complementary delivery exceeds the effective contract item scope.",
                code="invalid_complementary_delivery_context",
            )
        lines = tuple(
            replace(
                by_item[row.inventory_item_id],
                quantity=row.quantity,
                total_amount=by_item[row.inventory_item_id].unit_rental_price * row.quantity,
                notes="",
            )
            for row in rows
        )
        return replace(context, reservation_draft=replace(draft_context, lines=lines))

    by_item = {
        line["inventory_item_id"]: line
        for line in context["event_draft"]["lines"]
        if "inventory_item_id" in line
    }
    if any(
        str(row.inventory_item_id) not in by_item
        or row.quantity > by_item[str(row.inventory_item_id)]["quantity"]
        for row in rows
    ):
        raise DocumentRuntimeGenerationError(
            "Complementary delivery exceeds the effective contract item scope.",
            code="invalid_complementary_delivery_context",
        )
    lines = tuple(
        {
            "inventory_item_name": by_item[str(row.inventory_item_id)]["inventory_item_name"],
            "quantity": row.quantity,
            "notes": "",
            "sub_items": (),
        }
        for row in rows
    )
    return {**context, "event_draft": {**context["event_draft"], "lines": lines}}


@transaction.atomic
def generate_document_instance_html(
    *,
    document_instance: DocumentInstance,
    actor: object | None = None,
    force: bool = False,
    capture_contract_revision: bool = False,
    contract_candidate=None,
    preconfirmation_revision_candidate: bool = False,
) -> DocumentGenerationResult:
    if not capture_contract_revision:
        from apps.documents.contract_workflow import (
            lock_contract_generation_owner,
            requires_bound_contract_generation,
        )
        from apps.documents.operational_revision import lock_operational_document_revision

        owner = lock_contract_generation_owner(document_instance)
        effective = lock_operational_document_revision(document_instance)
        if effective is not None:
            document_instance = DocumentInstance.objects.select_for_update().get(
                pk=document_instance.pk
            )
        if (
            effective is not None
            and document_instance.effective_contract_application_id != effective.pk
        ):
            raise DocumentRuntimeGenerationError(
                "Le document appartient à une ancienne version contractuelle.",
                code="stale_operational_document_revision",
            )
        if requires_bound_contract_generation(document_instance, owner):
            raise DocumentRuntimeGenerationError(
                "Le contrat doit être généré par le parcours versionné.",
                code="bound_contract_generation_required",
            )
    if contract_candidate is not None:
        owner_by_template = {
            "titan.material_amendment.v1": document_instance.reservation_draft_id,
            "hahitantsoa.contract_amendment.v1": document_instance.hahitantsoa_event_draft_id,
        }
        if preconfirmation_revision_candidate:
            owner_by_template.update(
                {
                    "titan.material_contract.v1": document_instance.reservation_draft_id,
                    "hahitantsoa.contract.v1": document_instance.hahitantsoa_event_draft_id,
                }
            )
        if (
            not capture_contract_revision
            or force
            or owner_by_template.get(document_instance.template_key) != contract_candidate.draft.pk
        ):
            raise ValueError("Candidate rendering is restricted to a new bound amendment.")
    if document_instance.template_key == "hahitantsoa.house_rules.v1":
        raise DocumentRuntimeGenerationError(
            "The Hahitantsoa house rules are not generated as a document template.",
            code="house_rules_document_generation_disabled",
        )
    if (
        document_instance.template_key in {"titan.invoice.v1", "hahitantsoa.invoice.v1"}
        and document_instance.invoice_amount_snapshot is not None
        and document_instance.pdf_generated_at is not None
    ):
        raise DocumentRuntimeGenerationError(
            "An issued final invoice cannot be overwritten; preserve the original artifact.",
            code="issued_final_invoice_immutable",
        )
    if not force and document_instance.status != DocumentInstanceStatus.PREPARED:
        raise DocumentRuntimeGenerationError(
            f"Cannot generate document from status: {document_instance.status}",
            code="invalid_document_status_for_generation",
        )

    if (
        document_instance.hahitantsoa_event_draft_id
        and document_instance.template_key != "RECU-PAIEMENT"
    ):
        from apps.hahitantsoa.models import HahitantsoaEventDraft

        event_draft = HahitantsoaEventDraft.objects.select_for_update().get(
            pk=document_instance.hahitantsoa_event_draft_id
        )
        document_instance.hahitantsoa_event_draft = event_draft
        locked_instance = DocumentInstance.objects.select_for_update().get(pk=document_instance.pk)
        if (
            locked_instance.template_key == "hahitantsoa.invoice.v1"
            and locked_instance.event_period_snapshot is None
            and locked_instance.status == DocumentInstanceStatus.PREPARED
            and not locked_instance.storage_path
            and not locked_instance.content_checksum
            and not locked_instance.pdf_storage_path
        ):
            locked_instance.event_period_snapshot = {
                "start_at": event_draft.start_at.isoformat(),
                "end_at": event_draft.end_at.isoformat(),
                "duration_option": event_draft.duration_option,
                "duration_label": event_draft.get_duration_option_display(),
            }
            locked_instance.save(update_fields=["event_period_snapshot", "updated_at"])
        document_instance.event_period_snapshot = locked_instance.event_period_snapshot
        if locked_instance.bare_rental_composition_snapshot is None:
            locked_instance.bare_rental_composition_snapshot = {
                "label": BARE_RENTAL_LABEL,
                "items": event_draft.bare_rental_composition,
            }
            locked_instance.save(update_fields=["bare_rental_composition_snapshot", "updated_at"])
        document_instance.bare_rental_composition_snapshot = (
            locked_instance.bare_rental_composition_snapshot
        )

    if document_instance.document_type == "invoice" or document_instance.template_key in {
        "titan.invoice.v1",
        "hahitantsoa.invoice.v1",
    }:
        if document_instance.document_date is None:
            document_instance.document_date = timezone.localdate()
            document_instance.save(update_fields=["document_date", "updated_at"])
    elif document_instance.document_type == "delivery_note" or document_instance.template_key in {
        "titan.delivery_note.v1",
        "hahitantsoa.delivery_note.v1",
    }:
        if document_instance.document_date is None:
            if document_instance.reservation_draft and document_instance.reservation_draft.start_at:
                document_instance.document_date = timezone.localtime(
                    document_instance.reservation_draft.start_at
                ).date() - timedelta(days=1)
                document_instance.save(update_fields=["document_date", "updated_at"])
            elif (
                document_instance.hahitantsoa_event_draft
                and document_instance.hahitantsoa_event_draft.start_at
            ):
                document_instance.document_date = timezone.localtime(
                    document_instance.hahitantsoa_event_draft.start_at
                ).date()
                document_instance.save(update_fields=["document_date", "updated_at"])

    if document_instance.template_key in {
        "titan.payment_receipt.v1",
        "hahitantsoa.payment_receipt.v1",
        "RECU-PAIEMENT",
    }:
        from apps.payments.models import Payment

        payment = (
            Payment.objects.select_related(
                "reservation_draft",
                "reservation_draft__customer",
                "hahitantsoa_event_draft",
                "hahitantsoa_event_draft__customer",
            )
            .filter(receipt_document=document_instance)
            .first()
        )
        if payment is None:
            raise DocumentRuntimeGenerationError(
                "Payment receipt document is not linked to a payment source.",
                code=PAYMENT_RECEIPT_PAYMENT_NOT_FOUND,
            )
        receipt_template_key = document_instance.template_key
        if receipt_template_key == "RECU-PAIEMENT":
            receipt_template_key = payment_receipt_template_key(payment=payment)
            expected_scope = "hahitantsoa" if payment.hahitantsoa_event_draft_id else "titan"
            source = payment.hahitantsoa_event_draft or payment.reservation_draft
            if (
                source is None
                or document_instance.reservation_draft_id != payment.reservation_draft_id
                or document_instance.hahitantsoa_event_draft_id
                != payment.hahitantsoa_event_draft_id
                or document_instance.business_scope != expected_scope
                or (
                    document_instance.customer_id is not None
                    and document_instance.customer_id != source.customer_id
                )
            ):
                raise DocumentRuntimeGenerationError(
                    "Legacy payment receipt source does not match its linked payment.",
                    code="payment_receipt_source_mismatch",
                )
        # ponytail: resolve the legacy alias only for rendering; keep issued metadata intact.
        context = build_payment_receipt_context(payment=payment, template_key=receipt_template_key)
        template_path = (
            "documents/hahitantsoa_payment_receipt.html"
            if receipt_template_key == "hahitantsoa.payment_receipt.v1"
            else "documents/titan_payment_receipt.html"
            if receipt_template_key == "titan.payment_receipt.v1"
            else "documents/shared_payment_receipt.html"
        )
    elif document_instance.template_key == "shared.payment_refund_receipt.v1":
        from apps.payments.models import Payment

        payment = (
            Payment.objects.select_related(
                "refund_obligation__settlement_execution__settlement__return_operation__reservation_draft__customer",
                "refund_obligation__settlement_execution__settlement__return_operation__hahitantsoa_event_draft__customer",
                "billing_refund_obligation__invoice__reservation_draft__customer",
                "billing_refund_obligation__invoice__hahitantsoa_event_draft__customer",
                "reservation_draft__customer",
                "hahitantsoa_event_draft__customer",
            )
            .filter(receipt_document=document_instance)
            .first()
        )
        if payment is None:
            raise DocumentRuntimeGenerationError(
                "Payment refund receipt document is not linked to a payment source.",
                code="payment_refund_receipt_payment_not_found",
            )
        context = build_payment_receipt_context(
            payment=payment, template_key="shared.payment_refund_receipt.v1"
        )
        template_path = "documents/shared_payment_refund_receipt.html"

    elif document_instance.template_key in {
        "hahitantsoa.proforma.v1",
    }:
        if document_instance.hahitantsoa_event_draft is None:
            raise DocumentRuntimeGenerationError(
                "Hahitantsoa document is not linked to an event draft source.",
                code="hahitantsoa_event_draft_not_found",
            )
        context = _build_hahitantsoa_contract_runtime_context(document_instance=document_instance)
        template_path = "documents/hahitantsoa_proforma.html"
    elif document_instance.template_key in {
        "hahitantsoa.contract.v1",
        "hahitantsoa.contract_amendment.v1",
        "hahitantsoa.invoice.v1",
    }:
        if document_instance.hahitantsoa_event_draft is None:
            raise DocumentRuntimeGenerationError(
                "Hahitantsoa document is not linked to an event draft source.",
                code="hahitantsoa_event_draft_not_found",
            )
        context = _build_hahitantsoa_contract_runtime_context(
            document_instance=document_instance, candidate=contract_candidate
        )
        template_path = {
            "hahitantsoa.contract.v1": "documents/hahitantsoa_contract.html",
            "hahitantsoa.contract_amendment.v1": "documents/hahitantsoa_contract_amendment.html",
            "hahitantsoa.invoice.v1": "documents/hahitantsoa_invoice.html",
        }[document_instance.template_key]
    elif document_instance.template_key == "hahitantsoa.liability_release.v1":
        if document_instance.hahitantsoa_event_draft is None:
            raise DocumentRuntimeGenerationError(
                "Hahitantsoa discharge document is not linked to an event draft source.",
                code="hahitantsoa_event_draft_not_found",
            )
        context = _build_hahitantsoa_contract_runtime_context(document_instance=document_instance)
        template_path = "documents/hahitantsoa_liability_release.html"
    elif document_instance.template_key == "hahitantsoa.delivery_note.v1":
        if document_instance.hahitantsoa_event_draft is None:
            raise DocumentRuntimeGenerationError(
                "Hahitantsoa delivery note is not linked to an event draft source.",
                code="hahitantsoa_event_draft_not_found",
            )
        context = _build_hahitantsoa_contract_runtime_context(document_instance=document_instance)
        template_path = "documents/hahitantsoa_delivery_note.html"
    elif document_instance.template_key == "hahitantsoa.preparation_sheet.v1":
        if document_instance.hahitantsoa_event_draft is None:
            raise DocumentRuntimeGenerationError(
                "Hahitantsoa checklist is not linked to an event draft source.",
                code="hahitantsoa_event_draft_not_found",
            )
        context = _build_hahitantsoa_contract_runtime_context(document_instance=document_instance)
        template_path = "documents/hahitantsoa_preparation_sheet.html"
    elif document_instance.template_key == "titan.breakage_repair_invoice.v1":
        from apps.inventory.models import InventoryDamageLossExcessReceivable

        excess_receivable = (
            InventoryDamageLossExcessReceivable.objects.select_related(
                "settlement_execution__settlement__return_operation__reservation_draft__customer",
                "settlement_execution__settlement__return_operation__hahitantsoa_event_draft__customer",
            )
            .filter(settlement_execution__settlement__document_instance=document_instance)
            .first()
        )
        if excess_receivable is not None:
            context = build_excess_receivable_invoice_context(excess_receivable=excess_receivable)
        else:
            context = _reservation_document_context(document_instance=document_instance)
        template_path = "documents/titan_breakage_repair_invoice.html"
    elif document_instance.template_key == "hahitantsoa.breakage_repair_invoice.v1":
        from apps.inventory.models import InventoryDamageLossExcessReceivable

        excess_receivable = (
            InventoryDamageLossExcessReceivable.objects.select_related(
                "settlement_execution__settlement__return_operation__hahitantsoa_event_draft__customer",
                "settlement_execution__settlement__return_operation__reservation_draft__customer",
            )
            .filter(settlement_execution__settlement__document_instance=document_instance)
            .first()
        )
        if excess_receivable is not None:
            context = build_excess_receivable_invoice_context(excess_receivable=excess_receivable)
        elif document_instance.hahitantsoa_event_draft is not None:
            context = _build_hahitantsoa_contract_runtime_context(
                document_instance=document_instance
            )
        else:
            context = _reservation_document_context(document_instance=document_instance)
        template_path = "documents/hahitantsoa_breakage_repair_invoice.html"
    elif document_instance.template_key in {
        "shared.preparation_sheet.v1",
        "shared.return_note.v1",
    }:
        if document_instance.hahitantsoa_event_draft is not None:
            context = _build_hahitantsoa_contract_runtime_context(
                document_instance=document_instance
            )
        else:
            context = _reservation_document_context(document_instance=document_instance)
        template_path = resolve_document_template_path(document_instance.template_key)
    else:
        context = _reservation_document_context(
            document_instance=document_instance, candidate=contract_candidate
        )
        template_path = context.template.template_path

    context = _complementary_delivery_context(document_instance, context)

    canonical_template_path = resolve_document_template_path(document_instance.template_key)
    if canonical_template_path is not None:
        template_path = canonical_template_path

    bank = {
        "name": document_instance.bank_name,
        "branch": document_instance.bank_branch,
        "account_holder": document_instance.bank_account_holder,
        "account_number": document_instance.bank_account_number,
        "rib": document_instance.bank_rib,
        "iban": document_instance.bank_iban,
        "swift_bic": document_instance.bank_swift_bic,
    }
    render_context = {
        "context": context,
        "bank": bank,
        "document": {
            "date": document_instance.document_date,
            "reference": document_instance.document_reference,
            "proforma_reference": _resolve_proforma_reference(document_instance),
            "invoice_reference": _resolve_invoice_reference(document_instance),
        },
    }
    render_capture = None
    if capture_contract_revision:
        from apps.documents.contract_revision_render import (
            capture_render_input,
            capture_render_output,
        )

        if force:
            raise ValueError("Cannot capture a forced contract regeneration.")
        render_capture = capture_render_input(
            document=document_instance,
            template_path=template_path,
            render_context=render_context,
        )
    # ponytail: the registry owns the single approved renderer for each workflow document.
    html_content = render_to_string(template_path, render_context)
    if capture_contract_revision:
        render_capture = capture_render_output(
            render_input=render_capture, html_content=html_content
        )

    if not html_content or not html_content.strip():
        raise DocumentRuntimeGenerationError(
            "Generated document HTML content is empty or invalid.",
            code="empty_generated_html_content",
        )

    checksum = calculate_document_html_checksum(html_content)
    if not checksum or len(checksum) != 64:
        raise DocumentRuntimeGenerationError(
            "Calculated checksum is invalid.",
            code="invalid_calculated_checksum",
        )

    size_bytes = len(html_content.encode("utf-8"))
    if size_bytes <= 0:
        raise DocumentRuntimeGenerationError(
            "Generated content size must be positive.",
            code="invalid_generated_content_size",
        )

    storage_path = store_document_html_artifact(document_instance, html_content, checksum)
    if not storage_path or ".." in storage_path or storage_path.startswith("/"):
        raise DocumentRuntimeGenerationError(
            f"Unsafe or invalid storage path resolved: {storage_path}",
            code="unsafe_storage_path",
        )

    if document_instance.status == DocumentInstanceStatus.PREPARED:
        document_instance.status = DocumentInstanceStatus.GENERATED
    document_instance.content_checksum = checksum
    document_instance.generated_content_size_bytes = size_bytes
    document_instance.storage_path = storage_path
    if document_instance.template_key == "titan.invoice.v1":
        document_instance.invoice_amount_snapshot = Decimal(context.reservation_draft.total_amount)
    elif document_instance.template_key == "hahitantsoa.invoice.v1":
        document_instance.invoice_amount_snapshot = context["event_draft"]["invoice_amount_decimal"]
    document_instance.save(
        update_fields=[
            "status",
            "content_checksum",
            "generated_content_size_bytes",
            "invoice_amount_snapshot",
            "storage_path",
            "updated_at",
        ]
    )

    return DocumentGenerationResult(
        document_instance=document_instance,
        html_content=html_content,
        content_checksum=checksum,
        contract_render_capture=render_capture,
    )
