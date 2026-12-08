from datetime import timedelta

import pytest
from django.utils import timezone

from apps.customers.models import Customer
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.inventory.models import InventoryItem, InventoryStockMovement
from apps.reservations.models import ReservationDraft

pytestmark = pytest.mark.django_db

STOCK_MOVEMENT_LIST_URL = "/api/v1/inventory/stock-movements/"


@pytest.fixture
def authenticated_client(client, django_user_model):
    user = django_user_model.objects.create_user(
        username="movement-reader",
        password="test-pass",
    )
    client.force_login(user)
    return client


@pytest.fixture
def sensitive_user(django_user_model):
    return django_user_model.objects.create_user(
        username="movement-sensitive-user",
        password="test-pass",
        is_staff=True,
    )


@pytest.fixture
def sensitive_client(sensitive_user):
    from django.test import Client

    client = Client()
    client.force_login(sensitive_user)
    return client


def _inventory_item() -> InventoryItem:
    return InventoryItem.objects.create(
        name="API Movement Light",
        kind="material",
        description="Movement API item",
    )


def _reservation_draft() -> ReservationDraft:
    customer = Customer.objects.create(
        display_name="API Movement Customer",
        email="api-movement@example.test",
        phone="+261340000666",
        address="Antananarivo",
    )
    start_at = timezone.now().replace(microsecond=0) + timedelta(days=2)
    end_at = start_at + timedelta(hours=4)
    return ReservationDraft.objects.create(
        customer=customer,
        start_at=start_at,
        end_at=end_at,
        notes="API movement draft",
    )


def test_stock_movement_list_requires_authentication(client) -> None:
    response = client.get(STOCK_MOVEMENT_LIST_URL)

    assert response.status_code in {401, 403}


def test_sensitive_user_can_create_and_authenticated_user_can_read_stock_movement(
    sensitive_client,
    authenticated_client,
) -> None:
    inventory_item = _inventory_item()
    reservation_draft = _reservation_draft()

    create_response = sensitive_client.post(
        STOCK_MOVEMENT_LIST_URL,
        data={
            "inventory_item": str(inventory_item.id),
            "reservation_draft": str(reservation_draft.id),
            "movement_type": "adjustment_out",
            "quantity": 2,
            "notes": "Manual stock correction",
        },
        content_type="application/json",
    )

    assert create_response.status_code == 201
    payload = create_response.json()
    assert payload["movement_type"] == "adjustment_out"
    assert payload["direction"] == "outbound"
    assert payload["quantity"] == 2

    list_response = authenticated_client.get(STOCK_MOVEMENT_LIST_URL)
    assert list_response.status_code == 200
    assert len(list_response.json()) == 1

    detail_response = authenticated_client.get(f"{STOCK_MOVEMENT_LIST_URL}{payload['id']}/")
    assert detail_response.status_code == 200
    assert detail_response.json()["id"] == payload["id"]


@pytest.mark.parametrize("domain", ["titan", "hahitantsoa", "standalone"])
def test_manual_delivery_outbound_requires_delivery_workflow(sensitive_client, domain):
    item = _inventory_item()
    data = {
        "inventory_item": str(item.id),
        "movement_type": "outbound_delivery",
        "quantity": 2,
        "source_label": "Manual delivery",
        "notes": "Attempt to bypass the delivery workflow",
    }
    if domain == "titan":
        data["reservation_draft"] = str(_reservation_draft().pk)
    elif domain == "hahitantsoa":
        start = timezone.now() + timedelta(days=2)
        event = HahitantsoaEventDraft.objects.create(
            customer=Customer.objects.create(display_name="API event customer"),
            event_name="API event",
            start_at=start,
            end_at=start + timedelta(hours=4),
        )
        data["hahitantsoa_event_draft"] = str(event.pk)

    response = sensitive_client.post(
        STOCK_MOVEMENT_LIST_URL, data=data, content_type="application/json"
    )

    assert response.status_code == 400
    assert response.json()["code"] == "stock_issue_requires_delivery_workflow"
    assert not InventoryStockMovement.objects.filter(inventory_item=item).exists()


def test_stock_movement_create_requires_authentication(client) -> None:
    response = client.post(
        STOCK_MOVEMENT_LIST_URL,
        data={
            "inventory_item": str(_inventory_item().id),
            "movement_type": "other",
            "direction": "outbound",
            "quantity": 1,
            "source_label": "Manual note",
            "notes": "Anon attempt",
        },
        content_type="application/json",
    )

    assert response.status_code in {401, 403}


def test_stock_movement_create_requires_sensitive_access(authenticated_client) -> None:
    inventory_item = _inventory_item()
    reservation_draft = _reservation_draft()

    response = authenticated_client.post(
        STOCK_MOVEMENT_LIST_URL,
        data={
            "inventory_item": str(inventory_item.id),
            "reservation_draft": str(reservation_draft.id),
            "movement_type": "outbound_delivery",
            "quantity": 2,
            "notes": "Non-sensitive attempt",
        },
        content_type="application/json",
    )

    assert response.status_code == 403


def test_stock_movement_create_rejects_other_without_explicit_direction(
    sensitive_client,
) -> None:
    response = sensitive_client.post(
        STOCK_MOVEMENT_LIST_URL,
        data={
            "inventory_item": str(_inventory_item().id),
            "movement_type": "other",
            "quantity": 1,
            "source_label": "Manual stock note",
            "notes": "Direction missing",
        },
        content_type="application/json",
    )

    assert response.status_code == 400


def test_stock_movement_create_rejects_standalone_without_source_and_notes(
    sensitive_client,
) -> None:
    response = sensitive_client.post(
        STOCK_MOVEMENT_LIST_URL,
        data={
            "inventory_item": str(_inventory_item().id),
            "movement_type": "other",
            "direction": "outbound",
            "quantity": 1,
            "source_label": "",
            "notes": "",
        },
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_inventory_stock_movement"


@pytest.mark.parametrize("method", ["put", "patch", "delete"])
def test_stock_movement_detail_rejects_write_methods(sensitive_client, method: str) -> None:
    create_response = sensitive_client.post(
        STOCK_MOVEMENT_LIST_URL,
        data={
            "inventory_item": str(_inventory_item().id),
            "movement_type": "other",
            "direction": "inbound",
            "quantity": 1,
            "source_label": "Manual correction",
            "notes": "Immutable ledger entry",
        },
        content_type="application/json",
    )
    movement_id = create_response.json()["id"]
    request_method = getattr(sensitive_client, method)

    response = request_method(
        f"{STOCK_MOVEMENT_LIST_URL}{movement_id}/",
        data={"notes": "Changed"},
        content_type="application/json",
    )

    assert response.status_code == 405


def test_stock_movement_list_filter_by_movement_type(authenticated_client):
    item = _inventory_item()
    matching = InventoryStockMovement.objects.create(
        inventory_item=item,
        movement_type="outbound_delivery",
        direction="outbound",
        quantity=1,
        source_label="Test filter",
        notes="Test filter",
    )
    InventoryStockMovement.objects.create(
        inventory_item=item,
        movement_type="damage",
        direction="outbound",
        quantity=1,
        source_label="Test filter",
        notes="Test filter",
    )
    url = f"{STOCK_MOVEMENT_LIST_URL}?movement_type=outbound_delivery"
    response = authenticated_client.get(url)
    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    assert results[0]["id"] == str(matching.id)


def test_stock_movement_list_filter_by_direction(authenticated_client):
    item = _inventory_item()
    matching = InventoryStockMovement.objects.create(
        inventory_item=item,
        movement_type="inbound_return",
        direction="inbound",
        quantity=1,
        source_label="Test filter",
        notes="Test filter",
    )
    InventoryStockMovement.objects.create(
        inventory_item=item,
        movement_type="outbound_delivery",
        direction="outbound",
        quantity=1,
        source_label="Test filter",
        notes="Test filter",
    )
    response = authenticated_client.get(f"{STOCK_MOVEMENT_LIST_URL}?direction=inbound")
    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    assert results[0]["id"] == str(matching.id)


def test_stock_movement_list_filter_by_inventory_item(authenticated_client):
    item_a = _inventory_item()
    item_b = InventoryItem.objects.create(name="Other item", kind="material")
    matching = InventoryStockMovement.objects.create(
        inventory_item=item_a,
        movement_type="outbound_delivery",
        direction="outbound",
        quantity=1,
        source_label="Test filter",
        notes="Test filter",
    )
    InventoryStockMovement.objects.create(
        inventory_item=item_b,
        movement_type="outbound_delivery",
        direction="outbound",
        quantity=1,
        source_label="Test filter",
        notes="Test filter",
    )
    url = f"{STOCK_MOVEMENT_LIST_URL}?inventory_item={str(item_a.id)}"
    response = authenticated_client.get(url)
    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    assert results[0]["id"] == str(matching.id)


def test_stock_movement_list_filter_by_reservation_draft(authenticated_client):
    item = _inventory_item()
    draft = _reservation_draft()
    matching = InventoryStockMovement.objects.create(
        inventory_item=item,
        reservation_draft=draft,
        movement_type="outbound_delivery",
        direction="outbound",
        quantity=1,
        source_label="Test filter",
        notes="Test filter",
    )
    InventoryStockMovement.objects.create(
        inventory_item=item,
        movement_type="outbound_delivery",
        direction="outbound",
        quantity=1,
        source_label="Test filter",
        notes="Test filter",
    )
    url = f"{STOCK_MOVEMENT_LIST_URL}?reservation_draft={str(draft.id)}"
    response = authenticated_client.get(url)
    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    assert results[0]["id"] == str(matching.id)
