"""Project frozen pack selections and individual demands into separate totals."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

MAX_OPERATIONAL_QUANTITY = 2_147_483_647


@dataclass(frozen=True)
class PackageProjection:
    operational_quantities: dict[UUID, int]
    package_subtotal: Decimal


@dataclass(frozen=True)
class PackageBillingBreakdown:
    package_subtotal: Decimal
    extra_materials_subtotal: Decimal
    materials_total: Decimal
    included_quantities: dict[UUID, int]
    extra_quantities: dict[UUID, int]


def project_package_selections(*, selections, individual_quantities) -> PackageProjection:
    """Input individual quantities exclude any materialized package components."""
    demand = {}
    subtotal = Decimal("0")

    def add(item, quantity):
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("Quantité opérationnelle invalide.")
        item_id = UUID(str(item))
        demand[item_id] = demand.get(item_id, 0) + quantity
        if demand[item_id] > MAX_OPERATIONAL_QUANTITY:
            raise ValueError("Quantité opérationnelle supérieure à la capacité numérique.")

    for item, quantity in individual_quantities.items():
        add(item, quantity)
    for selection in selections:
        if selection.quantity <= 0 or not selection.composition:
            raise ValueError("Sélection de pack vide ou invalide.")
        subtotal += selection.unit_price * selection.quantity
        for component in selection.composition:
            quantity = component["quantity"]
            if type(quantity) is not int or quantity <= 0:
                raise ValueError("Quantité de composant invalide.")
            add(component["inventory_item"], selection.quantity * quantity)
    return PackageProjection(operational_quantities=demand, package_subtotal=subtotal)


def dossier_package_billing_breakdown(*, selections, lines) -> PackageBillingBreakdown:
    """Compute billable materials total without double-billing pack components.

    Every included unit inside `selections` is billed via `selection.unit_price *
    selection.quantity`. Any operational quantity on `lines` above the sum of
    included pack components is billed at `line.unit_rental_price`.
    """
    included: dict[UUID, int] = {}
    package_subtotal = Decimal("0")
    for selection in selections:
        if selection.quantity <= 0 or not selection.composition:
            raise ValueError("Sélection de pack vide ou invalide.")
        package_subtotal += Decimal(selection.unit_price) * selection.quantity
        for component in selection.composition:
            qty = component["quantity"]
            if type(qty) is not int or qty <= 0:
                raise ValueError("Quantité de composant invalide.")
            item_id = UUID(str(component["inventory_item"]))
            included[item_id] = included.get(item_id, 0) + selection.quantity * qty
            if included[item_id] > MAX_OPERATIONAL_QUANTITY:
                raise ValueError("Quantité opérationnelle supérieure à la capacité numérique.")

    operational_by_item: dict[UUID, int] = {}
    price_by_item: dict[UUID, Decimal] = {}
    for line in lines:
        item_id = UUID(str(line.inventory_item_id))
        operational_by_item[item_id] = operational_by_item.get(item_id, 0) + int(line.quantity)
        price_by_item.setdefault(item_id, Decimal(line.unit_rental_price or "0"))

    extra_quantities: dict[UUID, int] = {}
    extra_subtotal = Decimal("0")
    for item_id, op_qty in operational_by_item.items():
        extra_qty = max(0, op_qty - included.get(item_id, 0))
        if extra_qty > 0:
            extra_quantities[item_id] = extra_qty
            extra_subtotal += price_by_item[item_id] * extra_qty

    return PackageBillingBreakdown(
        package_subtotal=package_subtotal,
        extra_materials_subtotal=extra_subtotal,
        materials_total=package_subtotal + extra_subtotal,
        included_quantities=included,
        extra_quantities=extra_quantities,
    )


def serialize_dossier_package_selections(dossier) -> list[dict]:
    """Return frozen snapshot rows for API and document rendering."""
    if not getattr(dossier, "pk", None):
        return []
    return [
        {
            "package_id": str(sel.package_id),
            "package_name": sel.package_name or sel.package.name,
            "quantity": sel.quantity,
            "unit_price": f"{Decimal(sel.unit_price):.2f}",
            "line_total": f"{Decimal(sel.unit_price) * sel.quantity:.2f}",
            "composition": sel.composition,
        }
        for sel in dossier.package_selections.select_related("package").order_by(
            "package_name", "id"
        )
    ]
