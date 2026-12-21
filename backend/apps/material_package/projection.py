"""Project frozen pack selections and individual demands into separate totals."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

MAX_OPERATIONAL_QUANTITY = 2_147_483_647


@dataclass(frozen=True)
class PackageProjection:
    operational_quantities: dict[UUID, int]
    package_subtotal: Decimal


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
