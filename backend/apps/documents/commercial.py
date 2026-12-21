"""Commercial document context value objects.

F126BC is intentionally backend-only and side-effect free. It prepares a stable
commercial document context from an existing reservation draft and template
definition, without creating documents, payments, invoices, receipts, inventory
blocks, endpoints, serializers, views, migrations, or frontend behavior.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from apps.documents.formatting import (
    _format_ariary_amount,
    format_ariary_amount_in_words,
)
from apps.documents.registry import (
    DocumentTemplateDefinition,
    get_document_template_definition,
)
from apps.reservations.models import (
    ReservationDraft,
    ReservationDraftLine,
    ReservationDraftStatus,
)

UNKNOWN_COMMERCIAL_DOCUMENT_TEMPLATE_KEY = "unknown_commercial_document_template_key"


class CommercialDocumentContextError(ValueError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class CommercialDocumentTemplateContext:
    key: str
    business_scope: str
    document_type: str
    label: str
    version: str
    status: str
    source_kind: str
    source_reference: str
    template_path: str
    preview_path: str
    validated_by_client: bool
    notes: str

    @classmethod
    def from_definition(
        cls,
        template_definition: DocumentTemplateDefinition,
    ) -> CommercialDocumentTemplateContext:
        return cls(
            key=template_definition.key,
            business_scope=template_definition.business_scope,
            document_type=template_definition.document_type,
            label=template_definition.label,
            version=template_definition.version,
            status=template_definition.status,
            source_kind=template_definition.source_kind,
            source_reference=template_definition.source_reference,
            template_path=template_definition.template_path,
            preview_path=template_definition.preview_path,
            validated_by_client=template_definition.validated_by_client,
            notes=template_definition.notes,
        )


@dataclass(frozen=True)
class CommercialDocumentCustomerContactPointContext:
    kind: str
    value: str
    label: str


@dataclass(frozen=True)
class CommercialDocumentCustomerContext:
    customer_id: object
    display_name: str
    party_type: str
    email: str
    phone: str
    contact_points: tuple[CommercialDocumentCustomerContactPointContext, ...]
    address: str
    civilite: str
    birth_date: object | None
    birth_place: str
    id_type: str
    id_number: str
    id_issue_date: object | None
    id_issue_place: str
    id_duplicata_date: object | None
    id_duplicata_place: str
    nif: str
    stat: str
    rcs: str
    representative_name: str
    representative_role: str


@dataclass(frozen=True)
class CommercialDocumentLineContext:
    reservation_draft_line_id: object
    inventory_item_id: object
    inventory_item_name: str
    inventory_item_kind: str
    inventory_item_description: str
    quantity: int
    unit_rental_price: object
    total_amount: object
    notes: str
    inventory_item_breakage_price: object | None = None

    @property
    def unit_price(self) -> str:
        return _format_ariary_amount(self.unit_rental_price)

    @property
    def total_price(self) -> str:
        return _format_ariary_amount(self.total_amount)

    @property
    def breakage_price(self) -> str | None:
        if self.inventory_item_breakage_price is not None:
            return _format_ariary_amount(self.inventory_item_breakage_price)
        return None


@dataclass(frozen=True)
class CommercialDocumentReservationContext:
    reservation_draft_id: object
    public_reference: str
    status: str
    customer: CommercialDocumentCustomerContext
    start_at: datetime
    end_at: datetime
    notes: str
    lines: tuple[CommercialDocumentLineContext, ...]
    created_at: datetime
    updated_at: datetime
    total_amount: str = ""
    subtotal_amount: str = ""
    delivery_fee: str = ""
    discount_amount: str = ""
    discount_reason: str = ""
    proforma_reference: str = ""
    pickup_at: datetime | None = None
    return_at: datetime | None = None

    @property
    def sub_total(self) -> str:
        return _format_ariary_amount(self.subtotal_amount)

    @property
    def discount(self) -> str:
        return _format_ariary_amount(self.discount_amount)

    @property
    def total_amount_in_words(self) -> str:
        return format_ariary_amount_in_words(self.total_amount)

    @property
    def total_amount_formatted(self) -> str:
        return _format_ariary_amount(self.total_amount)

    @property
    def delivery_fee_formatted(self) -> str:
        return _format_ariary_amount(self.delivery_fee)


@dataclass(frozen=True)
class CommercialDocumentRuntimeScopeFlags:
    pdf_runtime_generated: bool
    inventory_blocked: bool
    payment_created: bool
    invoice_created: bool
    contract_created: bool


@dataclass(frozen=True)
class CommercialDocumentReservationMarkerFlags:
    contract_signed_marker_present: bool
    required_deposit_received_marker_present: bool
    reservation_confirmed: bool
    reservation_cancelled: bool


@dataclass(frozen=True)
class CommercialDocumentContext:
    template: CommercialDocumentTemplateContext
    reservation_draft: CommercialDocumentReservationContext
    runtime_scope_flags: CommercialDocumentRuntimeScopeFlags
    reservation_marker_flags: CommercialDocumentReservationMarkerFlags


def _active_reservation_draft_lines(
    *,
    reservation_draft: ReservationDraft,
) -> tuple[ReservationDraftLine, ...]:
    return tuple(
        reservation_draft.lines.filter(is_deleted=False)
        .select_related("inventory_item")
        .order_by("created_at", "id")
    )


def _build_customer_context(
    *,
    reservation_draft: ReservationDraft,
) -> CommercialDocumentCustomerContext:
    customer = reservation_draft.customer
    contact_points = [
        CommercialDocumentCustomerContactPointContext(
            kind=contact_point.kind,
            value=contact_point.value,
            label=contact_point.label or "",
        )
        for contact_point in sorted(
            customer.contact_points.all(),
            key=lambda contact_point: (
                not contact_point.is_primary,
                contact_point.kind,
                contact_point.created_at,
                contact_point.id,
            ),
        )
    ]
    for kind, value in (("email", customer.email), ("phone", customer.phone)):
        if value and not any(
            contact_point.kind == kind and contact_point.value == value
            for contact_point in contact_points
        ):
            contact_points.append(
                CommercialDocumentCustomerContactPointContext(
                    kind=kind,
                    value=value,
                    label="",
                )
            )

    return CommercialDocumentCustomerContext(
        customer_id=reservation_draft.customer_id,
        display_name=customer.display_name,
        party_type=customer.party_type,
        email=customer.email or "",
        phone=customer.phone or "",
        contact_points=tuple(contact_points),
        address=customer.address or "",
        civilite=customer.civilite or "",
        birth_date=customer.birth_date,
        birth_place=customer.birth_place or "",
        id_type=customer.id_type or "",
        id_number=customer.id_number or "",
        id_issue_date=customer.id_issue_date,
        id_issue_place=customer.id_issue_place or "",
        id_duplicata_date=customer.id_duplicata_date,
        id_duplicata_place=customer.id_duplicata_place or "",
        nif=customer.nif or "",
        stat=customer.stat or "",
        rcs=customer.rcs or "",
        representative_name=customer.representative_name or "",
        representative_role=customer.representative_role or "",
    )


def _build_line_context(
    *,
    line: ReservationDraftLine,
) -> CommercialDocumentLineContext:
    inventory_item = line.inventory_item

    return CommercialDocumentLineContext(
        reservation_draft_line_id=line.id,
        inventory_item_id=line.inventory_item_id,
        inventory_item_name=inventory_item.name,
        inventory_item_kind=inventory_item.kind,
        inventory_item_description=inventory_item.description or "",
        quantity=line.quantity,
        unit_rental_price=line.unit_rental_price,
        total_amount=line.unit_rental_price * line.quantity,
        notes=line.notes or "",
        inventory_item_breakage_price=getattr(inventory_item, "breakage_price", None),
    )


def _is_marker_complete(*, timestamp: object | None, actor_id: object | None) -> bool:
    return timestamp is not None and actor_id is not None


def _build_runtime_scope_flags() -> CommercialDocumentRuntimeScopeFlags:
    return CommercialDocumentRuntimeScopeFlags(
        pdf_runtime_generated=False,
        inventory_blocked=False,
        payment_created=False,
        invoice_created=False,
        contract_created=False,
    )


def _build_reservation_marker_flags(
    *,
    reservation_draft: ReservationDraft,
) -> CommercialDocumentReservationMarkerFlags:
    contract_signed = _is_marker_complete(
        timestamp=reservation_draft.contract_signed_at,
        actor_id=reservation_draft.contract_signed_by_id,
    )
    required_deposit_received = _is_marker_complete(
        timestamp=reservation_draft.required_deposit_received_at,
        actor_id=reservation_draft.required_deposit_received_by_id,
    )
    reservation_confirmed = (
        reservation_draft.status == ReservationDraftStatus.CONFIRMED
        and _is_marker_complete(
            timestamp=reservation_draft.confirmed_at,
            actor_id=reservation_draft.confirmed_by_id,
        )
    )
    reservation_cancelled = (
        reservation_draft.status == ReservationDraftStatus.CANCELLED
        and _is_marker_complete(
            timestamp=reservation_draft.cancelled_at,
            actor_id=reservation_draft.cancelled_by_id,
        )
    )

    return CommercialDocumentReservationMarkerFlags(
        contract_signed_marker_present=contract_signed,
        required_deposit_received_marker_present=required_deposit_received,
        reservation_confirmed=reservation_confirmed,
        reservation_cancelled=reservation_cancelled,
    )


def build_reservation_draft_commercial_document_context(
    *,
    reservation_draft: ReservationDraft,
    template_key: str,
    selected_lines=None,
) -> CommercialDocumentContext:
    template_definition = get_document_template_definition(template_key)
    if template_definition is None:
        raise CommercialDocumentContextError(
            f"Unknown commercial document template key: {template_key}",
            code=UNKNOWN_COMMERCIAL_DOCUMENT_TEMPLATE_KEY,
        )

    active_lines = (
        _active_reservation_draft_lines(reservation_draft=reservation_draft)
        if selected_lines is None
        else tuple(selected_lines)
    )
    rendered_lines = tuple(_build_line_context(line=line) for line in active_lines)
    persisted_selections = (
        list(
            reservation_draft.package_selections.select_related("package").order_by(
                "package_name", "id"
            )
        )
        if getattr(reservation_draft, "pk", None)
        else []
    )
    if persisted_selections and template_definition.document_type in {
        "proforma",
        "material_contract",
        "material_amendment",
        "invoice",
    }:
        from apps.material_package.projection import dossier_package_billing_breakdown

        breakdown = dossier_package_billing_breakdown(
            selections=persisted_selections, lines=active_lines
        )
        pack_lines = tuple(
            CommercialDocumentLineContext(
                reservation_draft_line_id=sel.id,
                inventory_item_id=sel.package_id,
                inventory_item_name=sel.package_name or sel.package.name,
                inventory_item_kind="material_pack",
                inventory_item_description=sel.package.description or "",
                quantity=sel.quantity,
                unit_rental_price=Decimal(sel.unit_price),
                total_amount=(Decimal(sel.unit_price) * sel.quantity).quantize(Decimal("0.01")),
                notes="Pack matériel",
            )
            for sel in persisted_selections
        )
        extra_lines = tuple(
            CommercialDocumentLineContext(
                reservation_draft_line_id=line.id,
                inventory_item_id=line.inventory_item_id,
                inventory_item_name=line.inventory_item.name,
                inventory_item_kind=line.inventory_item.kind,
                inventory_item_description=line.inventory_item.description or "",
                quantity=breakdown.extra_quantities[line.inventory_item_id],
                unit_rental_price=Decimal(line.unit_rental_price),
                total_amount=(
                    Decimal(line.unit_rental_price)
                    * breakdown.extra_quantities[line.inventory_item_id]
                ).quantize(Decimal("0.01")),
                notes=(
                    f"Complément hors pack ({line.notes})" if line.notes else "Complément hors pack"
                ),
            )
            for line in active_lines
            if breakdown.extra_quantities.get(line.inventory_item_id, 0) > 0
        )
        rendered_lines = (*pack_lines, *extra_lines)

    return CommercialDocumentContext(
        template=CommercialDocumentTemplateContext.from_definition(template_definition),
        reservation_draft=CommercialDocumentReservationContext(
            reservation_draft_id=reservation_draft.id,
            public_reference=reservation_draft.public_reference,
            status=reservation_draft.status,
            customer=_build_customer_context(reservation_draft=reservation_draft),
            start_at=reservation_draft.start_at,
            end_at=reservation_draft.end_at,
            notes=reservation_draft.notes or "",
            lines=rendered_lines,
            created_at=reservation_draft.created_at,
            updated_at=reservation_draft.updated_at,
            subtotal_amount=str(reservation_draft.subtotal_amount),
            delivery_fee=str(reservation_draft.delivery_fee),
            discount_amount=str(reservation_draft.discount_amount),
            discount_reason=reservation_draft.discount_reason or "",
            total_amount=str(reservation_draft.total_amount),
        ),
        runtime_scope_flags=_build_runtime_scope_flags(),
        reservation_marker_flags=_build_reservation_marker_flags(
            reservation_draft=reservation_draft,
        ),
    )
