from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.customers.models import Customer
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.inventory.models import InventoryItem
from apps.material_package.models import MaterialPackage, MaterialPackageLine
from apps.material_package.projection import project_package_selections
from apps.material_package.services import replace_dossier_package_selections
from apps.reservations.models import ReservationDraft


@pytest.mark.django_db
@pytest.mark.parametrize("model", [ReservationDraft, HahitantsoaEventDraft])
def test_pack_snapshot_is_preserved_when_quantity_changes(model):
    customer = Customer.objects.create(display_name="Synthetic pack customer")
    dossier = model.objects.create(
        customer=customer, start_at=timezone.now(), end_at=timezone.now()
    )
    item = InventoryItem.objects.create(name="Synthetic component", kind="article")
    first = MaterialPackage.objects.create(name="Pack A", price=Decimal("10"))
    second = MaterialPackage.objects.create(name="Pack B", price=Decimal("25"))
    line = MaterialPackageLine.objects.create(package=first, inventory_item=item, quantity=4)
    MaterialPackageLine.objects.create(package=second, inventory_item=item, quantity=5)

    rows = replace_dossier_package_selections(
        dossier=dossier, quantities={first.pk: 2, second.pk: 3}
    )
    assert len(rows) == 2
    assert rows[0].quantity == 2
    assert not dossier.lines.exists()
    first.price = Decimal("50")
    first.name = "Catalogue renommé"
    first.save(update_fields=["price", "name"])
    line.quantity = 6
    line.save(update_fields=["quantity"])

    [retained] = replace_dossier_package_selections(dossier=dossier, quantities={first.pk: 1})
    assert retained.pk == rows[0].pk
    assert retained.quantity == 1
    assert retained.unit_price == Decimal("10")
    assert retained.package_name == "Pack A"
    assert retained.composition == [{"inventory_item": str(item.pk), "quantity": 4}]
    assert dossier.package_selections.count() == 1

    invalid = MaterialPackage.objects.create(name="Empty pack")
    with pytest.raises(ValidationError):
        replace_dossier_package_selections(dossier=dossier, quantities={first.pk: 2, invalid.pk: 1})
    retained.refresh_from_db()
    assert retained.quantity == 1


def test_shared_components_are_operational_and_only_packs_are_billed():
    from types import SimpleNamespace
    from uuid import uuid4

    item = uuid4()
    pack_a = SimpleNamespace(
        quantity=4,
        unit_price=Decimal("10"),
        composition=[{"inventory_item": str(item), "quantity": 50}],
    )
    pack_b = SimpleNamespace(
        quantity=3,
        unit_price=Decimal("25"),
        composition=[{"inventory_item": str(item), "quantity": 100}],
    )
    combined = project_package_selections(selections=[pack_a, pack_b], individual_quantities={})
    assert combined.operational_quantities == {item: 500}
    assert combined.package_subtotal == Decimal("115")

    pack_b.quantity = 2
    combined = project_package_selections(
        selections=[pack_a, pack_b], individual_quantities={item: 100}
    )
    assert combined.operational_quantities == {item: 500}
    assert combined.package_subtotal == Decimal("90")
    with pytest.raises(ValueError, match="capacité numérique"):
        project_package_selections(selections=[pack_a], individual_quantities={item: 2_147_483_647})


@pytest.mark.django_db(transaction=True)
def test_postgresql_serializes_pack_replacement_on_same_dossier():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import close_old_connections, connection

    if connection.vendor != "postgresql":
        pytest.skip("Row-lock qualification requires PostgreSQL")

    customer = Customer.objects.create(display_name="Synthetic concurrent pack customer")
    dossier = ReservationDraft.objects.create(
        customer=customer, start_at=timezone.now(), end_at=timezone.now()
    )
    item = InventoryItem.objects.create(name="Synthetic component", kind="article")
    package = MaterialPackage.objects.create(name="Concurrent pack", price=Decimal("11"))
    MaterialPackageLine.objects.create(package=package, inventory_item=item, quantity=2)
    ready = Barrier(2)

    def update(quantity):
        try:
            ready.wait(timeout=10)
            [row] = replace_dossier_package_selections(
                dossier=dossier, quantities={package.pk: quantity}
            )
            return row.pk
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        rows = list(executor.map(update, (2, 3)))
    assert rows[0] == rows[1]
    result = dossier.package_selections.get()
    assert result.quantity in (2, 3)
    assert result.package_name == "Concurrent pack"
    assert result.composition == [{"inventory_item": str(item.pk), "quantity": 2}]
