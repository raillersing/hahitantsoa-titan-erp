"""STOCK-SYNC: shared stock regression, exact reservation quantities and API reads."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.db import close_old_connections, connection, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.customers.models import Customer
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.inventory.availability import is_inventory_item_available
from apps.inventory.models import InventoryAvailability, InventoryItem, InventoryStockMovement
from apps.inventory.selectors import get_available_inventory_items_for_period
from apps.inventory.services import (
    InventoryStockMovementError,
    create_inventory_return_operation,
    validate_inventory_return_operation,
)
from apps.inventory.stock_selectors import inventory_stock_summaries
from apps.material_package.models import MaterialPackage, MaterialPackageLine
from apps.reservations.availability import validate_reservation_item_availability_request
from apps.reservations.confirmation import cancel_confirmed_reservation_draft
from apps.reservations.models import ReservationDraft, ReservationDraftLine

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("enable_quantitative_stock"),
]


@pytest.fixture
def enable_quantitative_stock():
    with override_settings(INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED=True):
        yield


@pytest.fixture
def stock_fixture(django_user_model):
    actor = django_user_model.objects.create_user(username="stock-sync", is_staff=True)
    customer = Customer.objects.create(display_name="STOCK-SYNC synthetic customer")
    item = InventoryItem.objects.create(
        name="Couverts", kind="article", reported_inventory_quantity=500
    )
    start = timezone.now() + timedelta(days=1)
    end = start + timedelta(hours=4)
    return actor, customer, item, start, end


def allocate(fixture, scope, quantity, *, start=None, end=None):
    actor, customer, item, default_start, default_end = fixture
    start, end = start or default_start, end or default_end
    now = timezone.now()
    common = dict(
        customer=customer,
        start_at=start,
        end_at=end,
        status="confirmed",
        confirmed_at=now,
        confirmed_by=actor,
        contract_signed_at=now,
        contract_signed_by=actor,
        required_deposit_received_at=now,
        required_deposit_received_by=actor,
    )
    if scope == "titan":
        owner = ReservationDraft.objects.create(**common)
        ReservationDraftLine.objects.create(
            reservation_draft=owner, inventory_item=item, quantity=quantity
        )
        link = {"reservation_draft": owner}
    else:
        owner = HahitantsoaEventDraft.objects.create(
            **common, event_name="STOCK-SYNC synthetic event", rental_type="logistics"
        )
        HahitantsoaEventDraftLine.objects.create(
            event_draft=owner, inventory_item=item, quantity=quantity
        )
        link = {"hahitantsoa_event_draft": owner}
    block = InventoryAvailability.objects.create(
        inventory_item=item, status="reserved", start_at=start, end_at=end, **link
    )
    return owner, block


def available(fixture, **kwargs):
    _, _, item, start, end = fixture
    return inventory_stock_summaries([item], start_at=start, end_at=end, **kwargs)[item.pk]


@pytest.mark.parametrize("first,second", [("titan", "hahitantsoa"), ("hahitantsoa", "titan")])
def test_partial_commitment_stays_in_both_catalogues(stock_fixture, first, second):
    actor, _, item, start, end = stock_fixture
    allocate(stock_fixture, first, 200)
    assert available(stock_fixture)["available_stock"] == 300
    assert available(stock_fixture)["reserved_stock"] == 200
    assert item in get_available_inventory_items_for_period(start_at=start, end_at=end)
    client = APIClient()
    client.force_authenticate(user=actor)
    params = {"start_at": start.isoformat(), "end_at": end.isoformat()}
    titan = client.get("/api/v1/reservations/available-item-previews/", params)
    assert titan.status_code == 200, titan.data
    assert titan.json()[0]["available_quantity"] == 300
    event = client.get("/api/v1/hahitantsoa/shared-availability/", params)
    assert event.status_code == 200, event.data
    assert event.json()["items"][0]["available_quantity"] == 300
    inventory = client.get("/api/v1/inventory/items/", params)
    assert inventory.status_code == 200, inventory.data
    assert inventory.json()[0]["stock_summary"]["available_stock"] == 300
    allocate(stock_fixture, second, 150)
    for quantity, allowed in [(150, True), (151, False)]:
        validation = validate_reservation_item_availability_request(
            inventory_item=item,
            inventory_item_kind=item.kind,
            start_at=start,
            end_at=end,
            requested_quantity=quantity,
        )
        assert validation.available is allowed
    assert available(stock_fixture)["available_stock"] == 150
    _, full = allocate(stock_fixture, second, 150)
    assert available(stock_fixture)["available_stock"] == 0
    assert item not in get_available_inventory_items_for_period(start_at=start, end_at=end)
    full.is_deleted = True
    full.deleted_at = timezone.now()
    full.save(update_fields=["is_deleted", "deleted_at"])
    assert available(stock_fixture)["available_stock"] == 150


def test_two_package_compositions_share_the_same_physical_component(stock_fixture):
    actor, _, item, start, end = stock_fixture
    package_a = MaterialPackage.objects.create(name="Pack A")
    package_b = MaterialPackage.objects.create(name="Pack B")
    line_a = MaterialPackageLine.objects.create(package=package_a, inventory_item=item, quantity=50)
    line_b = MaterialPackageLine.objects.create(
        package=package_b, inventory_item=item, quantity=100
    )

    # The availability service receives the material lines after package expansion.
    titan, _ = allocate(stock_fixture, "titan", 4 * line_a.quantity)
    allocate(stock_fixture, "hahitantsoa", 3 * line_b.quantity)
    assert available(stock_fixture)["available_stock"] == 0
    assert available(stock_fixture)["reserved_stock"] == 500

    def allows(quantity, from_at, to_at):
        return validate_reservation_item_availability_request(
            inventory_item=item,
            inventory_item_kind=item.kind,
            start_at=from_at,
            end_at=to_at,
            requested_quantity=quantity,
        ).available

    assert not allows(1, start, end)
    assert not allows(1, start + timedelta(hours=1), end + timedelta(hours=1))
    assert allows(500, end, end + timedelta(hours=1))

    cancel_confirmed_reservation_draft(reservation_draft=titan, actor=actor)
    assert allows(200, start, end)
    assert not allows(201, start, end)
    assert not InventoryStockMovement.objects.filter(inventory_item=item).exists()


def test_peak_instead_of_sum_and_exclude_own_amendment(stock_fixture):
    _, _, item, start, end = stock_fixture
    middle = start + (end - start) / 2
    owner, _ = allocate(stock_fixture, "titan", 200, end=middle)
    allocate(stock_fixture, "hahitantsoa", 300, start=middle)
    assert available(stock_fixture)["available_stock"] == 200
    assert is_inventory_item_available(
        inventory_item=item,
        start_at=start,
        end_at=middle,
        requested_quantity=500,
        exclude_owner=("titan", owner.pk),
    )


def test_outbound_not_deducted_twice(stock_fixture):
    _, _, item, _, _ = stock_fixture
    owner, _ = allocate(stock_fixture, "titan", 200)
    InventoryStockMovement.objects.create(
        inventory_item=item,
        reservation_draft=owner,
        movement_type="outbound_delivery",
        direction="outbound",
        quantity=200,
        source_label="STOCK-SYNC fixture",
    )
    result = available(stock_fixture)
    assert result["current_stock"] == 300
    assert result["out_stock"] == 200
    assert result["available_stock"] == 300
    assert available(stock_fixture, exclude_owner=("titan", owner.pk))["available_stock"] == 500


def test_manual_and_orphan_blocks_fail_closed(stock_fixture):
    _, _, item, start, end = stock_fixture
    manual = InventoryAvailability.objects.create(
        inventory_item=item, status="blocked", start_at=start, end_at=end
    )
    assert available(stock_fixture)["available_stock"] == 0
    manual.is_deleted = True
    manual.deleted_at = timezone.now()
    manual.save(update_fields=["is_deleted", "deleted_at"])
    owner, _ = allocate(stock_fixture, "titan", 200)
    owner.lines.all().update(is_deleted=True, deleted_at=timezone.now())
    assert available(stock_fixture)["available_stock"] == 0


def test_proforma_does_not_reserve_and_damaged_units_not_available(stock_fixture):
    _, customer, item, start, end = stock_fixture
    draft = ReservationDraft.objects.create(customer=customer, start_at=start, end_at=end)
    ReservationDraftLine.objects.create(reservation_draft=draft, inventory_item=item, quantity=500)
    item.reported_damaged_quantity = 50
    item.save(update_fields=["reported_damaged_quantity"])
    assert available(stock_fixture)["available_stock"] == 450


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("second_quantity", "accepted_count"), [(300, 2), (301, 1)])
def test_shared_item_lock_serializes_quantity_claims(
    stock_fixture, second_quantity, accepted_count
):
    """Exercise the same item-lock/check/block boundary as the confirmation services."""
    if connection.vendor != "postgresql":
        pytest.skip("Requires real PostgreSQL row locks")
    _, _, item, start, end = stock_fixture
    barrier = Barrier(2)

    def claim(scope, quantity):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            with transaction.atomic():
                locked = InventoryItem.objects.select_for_update().get(pk=item.pk)
                if not is_inventory_item_available(
                    inventory_item=locked,
                    start_at=start,
                    end_at=end,
                    requested_quantity=quantity,
                ):
                    return False
                allocate(stock_fixture, scope, quantity)
                return True
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        titan = executor.submit(claim, "titan", 200)
        event = executor.submit(claim, "hahitantsoa", second_quantity)
        results = [titan.result(timeout=30), event.result(timeout=30)]
    assert sum(results) == accepted_count
    if accepted_count == 2:
        assert available(stock_fixture)["available_stock"] == 0
    else:
        assert available(stock_fixture)["available_stock"] in (199, 300)


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_partial_dispatch_and_effective_return_preserve_capacity(stock_fixture, scope):
    _, _, item, _, _ = stock_fixture
    owner, block = allocate(stock_fixture, scope, 200)
    field = "reservation_draft" if scope == "titan" else "hahitantsoa_event_draft"
    now = timezone.now()
    for movement_type, direction, quantity, instant in [
        ("outbound_delivery", "outbound", 150, now),
        ("inbound_return", "inbound", 50, now + timedelta(hours=1)),
    ]:
        InventoryStockMovement.objects.create(
            inventory_item=item,
            movement_type=movement_type,
            direction=direction,
            quantity=quantity,
            effective_at=instant,
            **{field: owner},
        )

    before_return = available(stock_fixture, at=now)
    assert before_return["healthy_stock"] == 350
    assert before_return["out_stock"] == 150
    assert before_return["reserved_stock"] == 50
    assert before_return["available_stock"] == 300
    after_return = available(stock_fixture, at=now + timedelta(hours=1))
    assert after_return["healthy_stock"] == 400
    assert after_return["out_stock"] == 100
    assert after_return["reserved_stock"] == 100
    assert after_return["available_stock"] == 300

    block.is_deleted = True
    block.deleted_at = now + timedelta(hours=1)
    block.save(update_fields=["is_deleted", "deleted_at"])
    assert available(stock_fixture, at=block.deleted_at)["available_stock"] == 400


@pytest.mark.parametrize(
    ("dispatched", "returned", "before", "after"),
    [(150, 0, 300, 350), (200, 0, 300, 300), (150, 50, 300, 400)],
)
def test_cancellation_releases_only_the_undispatched_commitment(
    stock_fixture, dispatched, returned, before, after
):
    actor, _, item, _, _ = stock_fixture
    owner, block = allocate(stock_fixture, "titan", 200)
    for movement_type, direction, quantity in [
        ("outbound_delivery", "outbound", dispatched),
        ("inbound_return", "inbound", returned),
    ]:
        if quantity:
            InventoryStockMovement.objects.create(
                inventory_item=item,
                movement_type=movement_type,
                direction=direction,
                quantity=quantity,
                effective_at=timezone.now(),
                reservation_draft=owner,
            )
    movements = InventoryStockMovement.objects.filter(reservation_draft=owner).order_by("pk")
    ledger = list(movements.values())
    assert available(stock_fixture)["available_stock"] == before

    cancel_confirmed_reservation_draft(reservation_draft=owner, actor=actor)

    owner.refresh_from_db()
    block.refresh_from_db()
    assert owner.status == "cancelled"
    assert block.is_deleted
    assert list(movements.values()) == ledger
    stock = available(stock_fixture)
    assert stock["out_stock"] == dispatched - returned
    assert stock["available_stock"] == after


@pytest.mark.parametrize(
    ("damaged", "missing"), [(0, 0), (10, 0), (0, 10)], ids=["intact", "damage", "loss"]
)
def test_cancelled_reservation_keeps_outbound_units_until_validated_returns(
    stock_fixture, damaged, missing
):
    actor, _, item, _, _ = stock_fixture
    owner, _ = allocate(stock_fixture, "titan", 200)
    InventoryStockMovement.objects.create(
        inventory_item=item,
        movement_type="outbound_delivery",
        direction="outbound",
        quantity=150,
        effective_at=timezone.now(),
        reservation_draft=owner,
    )
    cancel_confirmed_reservation_draft(reservation_draft=owner, actor=actor)

    def return_operation(quantity, *, damaged=0, missing=0):
        return create_inventory_return_operation(
            actor=actor,
            reservation_draft=owner,
            lines=[
                {
                    "inventory_item": item,
                    "expected_quantity": quantity,
                    "returned_quantity": quantity - missing,
                    "damaged_quantity": damaged,
                    "missing_quantity": missing,
                    "condition_status": "mixed" if damaged or missing else "intact",
                }
            ],
        )

    partial = return_operation(50)
    with pytest.raises(InventoryStockMovementError, match="Le retour doit qualifier intégralement"):
        validate_inventory_return_operation(return_operation=partial, actor=actor)
    assert available(stock_fixture)["out_stock"] == 150

    complete = return_operation(150, damaged=damaged, missing=missing)
    assert available(stock_fixture)["available_stock"] == 350
    validate_inventory_return_operation(return_operation=complete, actor=actor)
    stock = available(stock_fixture)
    assert stock["out_stock"] == 0
    assert stock["available_stock"] == 500 - damaged - missing
    assert list(
        InventoryStockMovement.objects.filter(reservation_draft=owner)
        .order_by("effective_at")
        .values_list("movement_type", "quantity")
    ) == [("outbound_delivery", 150), ("inbound_return", 150 - damaged - missing)]


@pytest.mark.django_db(transaction=True)
def test_concurrent_cancellation_and_return_reconcile_stock_once(stock_fixture):
    if connection.vendor != "postgresql":
        pytest.skip("Requires real PostgreSQL row locks")
    actor, _, item, _, _ = stock_fixture
    owner, block = allocate(stock_fixture, "titan", 200)
    InventoryStockMovement.objects.create(
        inventory_item=item,
        movement_type="outbound_delivery",
        direction="outbound",
        quantity=150,
        effective_at=timezone.now(),
        reservation_draft=owner,
    )
    operation = create_inventory_return_operation(
        actor=actor,
        reservation_draft=owner,
        lines=[
            {
                "inventory_item": item,
                "expected_quantity": 150,
                "returned_quantity": 150,
                "damaged_quantity": 0,
                "missing_quantity": 0,
                "condition_status": "intact",
            }
        ],
    )
    start = Barrier(2)

    def run(service, **kwargs):
        close_old_connections()
        try:
            start.wait(timeout=10)
            return service(actor=actor, **kwargs)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        cancel = executor.submit(run, cancel_confirmed_reservation_draft, reservation_draft=owner)
        returned = executor.submit(
            run, validate_inventory_return_operation, return_operation=operation
        )
        assert cancel.result(timeout=30).released_block_count == 1
        assert len(returned.result(timeout=30).stock_movements) == 1

    owner.refresh_from_db()
    block.refresh_from_db()
    assert owner.status == "cancelled"
    assert block.is_deleted
    stock = available(stock_fixture)
    assert stock["out_stock"] == 0
    assert stock["available_stock"] == 500
    assert InventoryStockMovement.objects.filter(reservation_draft=owner).count() == 2
