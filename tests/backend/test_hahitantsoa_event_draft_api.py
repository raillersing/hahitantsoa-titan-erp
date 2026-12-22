import uuid
from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from apps.customers.models import Customer
from apps.documents.services import create_document_instance_from_hahitantsoa_event_draft
from apps.hahitantsoa.models import (
    HahitantsoaEventDraft,
    HahitantsoaEventDraftAmendmentRequest,
    HahitantsoaEventDraftAmendmentRequestLine,
    HahitantsoaEventDraftLine,
)
from apps.inventory.models import InventoryAvailability, InventoryItem
from apps.payments.services import confirm_payment, create_payment
from apps.reservations.confirmation import (
    RESERVATION_CONFIRMATION_BLOCKER_ACTIVE_AVAILABILITY_CONFLICT,
    RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
    RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DEPOSIT,
    RESERVATION_CONFIRMATION_BLOCKER_MISSING_SIGNED_CONTRACT,
)
from apps.reservations.models import ReservationDraft

pytestmark = pytest.mark.django_db

EVENT_DRAFT_LIST_URL = "/api/v1/hahitantsoa/event-drafts/"


def _amendment_request_list_url(event_draft_id) -> str:
    return f"{EVENT_DRAFT_LIST_URL}{event_draft_id}/amendment-requests/"


def _amendment_request_detail_url(event_draft_id, amendment_request_id) -> str:
    return f"{EVENT_DRAFT_LIST_URL}{event_draft_id}/amendment-requests/{amendment_request_id}/"


def _amendment_request_apply_url(event_draft_id, amendment_request_id) -> str:
    return (
        f"{EVENT_DRAFT_LIST_URL}{event_draft_id}/amendment-requests/{amendment_request_id}/apply/"
    )


def _amendment_request_line_list_url(event_draft_id, amendment_request_id) -> str:
    return (
        f"{EVENT_DRAFT_LIST_URL}{event_draft_id}/amendment-requests/{amendment_request_id}/lines/"
    )


def _amendment_request_availability_preflight_url(event_draft_id, amendment_request_id) -> str:
    return (
        f"{EVENT_DRAFT_LIST_URL}{event_draft_id}/amendment-requests/"
        f"{amendment_request_id}/availability-preflight/"
    )


def _amendment_request_line_detail_url(event_draft_id, amendment_request_id, line_id) -> str:
    return (
        f"{EVENT_DRAFT_LIST_URL}{event_draft_id}/amendment-requests/"
        f"{amendment_request_id}/lines/{line_id}/"
    )


def test_amendment_request_rejects_unknown_changed_event_type(authenticated_client):
    start_at, end_at = _period()
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Réception à contrôler",
        start_at=start_at,
        end_at=end_at,
        created_by=authenticated_client.test_user,
    )
    before_count = HahitantsoaEventDraftAmendmentRequest.objects.count()

    response = authenticated_client.post(
        _amendment_request_list_url(draft.id),
        data={"reason": "Durée prolongée", "changed_event_type": "other_night_opt1"},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert "changed_event_type" in response.json()
    assert HahitantsoaEventDraftAmendmentRequest.objects.count() == before_count


def test_amendment_request_rejects_date_change(authenticated_client):
    start_at, end_at = _period()
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Réception à contrôler",
        start_at=start_at,
        end_at=end_at,
        created_by=authenticated_client.test_user,
    )

    response = authenticated_client.post(
        _amendment_request_list_url(draft.id),
        data={"reason": "Report", "changed_start_at": (start_at + timedelta(days=1)).isoformat()},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert "date" in response.json()


@pytest.fixture
def authenticated_client(django_user_model):
    client = Client()
    user = django_user_model.objects.create_user(
        username="hahitantsoa-event-draft-user",
        password="test-password",
    )
    client.force_login(user)
    client.test_user = user
    return client


@pytest.fixture
def authenticated_client_two(django_user_model):
    client = Client()
    user = django_user_model.objects.create_user(
        username="hahitantsoa-event-draft-user-two",
        password="test-password",
    )
    client.force_login(user)
    client.test_user = user
    return client


@pytest.fixture
def staff_authenticated_client(django_user_model):
    client = Client()
    user = django_user_model.objects.create_user(
        username="hahitantsoa-event-draft-super-admin",
        password="test-password",
        is_staff=True,
    )
    client.force_login(user)
    client.test_user = user
    return client


def _period():
    start_at = timezone.now().replace(microsecond=0)
    return start_at, start_at + timedelta(hours=6)


def _customer(
    name: str = "Hahitantsoa Customer",
    *,
    is_active: bool = True,
    is_deleted: bool = False,
) -> Customer:
    return Customer.objects.create(
        display_name=name,
        is_active=is_active,
        is_deleted=is_deleted,
    )


def _item(name: str = "Shared material", kind: str = "material") -> InventoryItem:
    return InventoryItem.objects.create(name=name, kind=kind, reported_inventory_quantity=500)


def _payload(customer: Customer, item: InventoryItem) -> dict:
    start_at, end_at = _period()
    return {
        "customer_id": str(customer.id),
        "event_name": "Corporate gala",
        "event_type": "engagement",
        "rental_type": "logistics",
        "venue_name": "City venue",
        "location_details": "Main room",
        "service_notes": "DJ and lights",
        "start_at": start_at.isoformat(),
        "end_at": end_at.isoformat(),
        "notes": "Planning notes",
        "lines": [
            {
                "inventory_item_id": str(item.id),
                "quantity": 3,
                "notes": "Main line",
            }
        ],
    }


def _confirmed_draft(*, user, item: InventoryItem) -> HahitantsoaEventDraft:
    start_at, end_at = _period()
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(name="Confirmed draft customer"),
        event_name="Confirmed event",
        start_at=start_at,
        end_at=end_at,
        status="confirmed",
        contract_signed_at=timezone.now(),
        contract_signed_by=user,
        required_deposit_received_at=timezone.now(),
        required_deposit_received_by=user,
        confirmed_at=timezone.now(),
        confirmed_by=user,
        created_by=user,
        updated_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=item,
        quantity=1,
        created_by=user,
        updated_by=user,
    )
    return draft


def _create_confirmation_truth(*, event_draft: HahitantsoaEventDraft, actor) -> None:
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=event_draft,
        template_key="hahitantsoa.contract.v1",
        actor=actor,
    )
    from apps.documents.runtime import generate_document_instance_html

    generate_document_instance_html(document_instance=instance, actor=actor)
    now = timezone.now()
    event_draft.contract_signed_at = now
    event_draft.contract_signed_by = actor
    event_draft.save(
        update_fields=[
            "contract_signed_at",
            "contract_signed_by",
        ]
    )
    payment = create_payment(
        actor=actor,
        hahitantsoa_event_draft=event_draft,
        payment_kind="deposit",
        payment_method="cash",
        payment_status="pending",
        amount="300000.00",
        notes="API confirmation deposit",
    )
    confirm_payment(payment=payment, actor=actor)
    event_draft.required_deposit_received_at = now
    event_draft.required_deposit_received_by = actor
    event_draft.save(
        update_fields=[
            "required_deposit_received_at",
            "required_deposit_received_by",
        ]
    )


def _mark_contract_signed_for_test(*, event_draft: HahitantsoaEventDraft, actor) -> None:
    event_draft.contract_signed_at = timezone.now()
    event_draft.contract_signed_by = actor
    event_draft.save(update_fields=["contract_signed_at", "contract_signed_by"])


def _mark_deposit_received_for_test(*, event_draft: HahitantsoaEventDraft, actor) -> None:
    event_draft.required_deposit_received_at = timezone.now()
    event_draft.required_deposit_received_by = actor
    event_draft.save(update_fields=["required_deposit_received_at", "required_deposit_received_by"])


def _missing_prerequisite_status():
    return {
        "contract": {
            "status": "missing",
            "label": "Generated contract truth is missing.",
            "truth_present": False,
            "marker_present": False,
            "source_id": None,
            "recorded_at": None,
        },
        "deposit": {
            "status": "missing",
            "label": "Confirmed deposit payment truth is missing.",
            "truth_present": False,
            "marker_present": False,
            "source_id": None,
            "recorded_at": None,
        },
        "ready_for_confirmation": False,
    }


def test_hahitantsoa_event_draft_list_rejects_unauthenticated_user(client) -> None:
    response = client.get(EVENT_DRAFT_LIST_URL)

    assert response.status_code in {401, 403}


def test_authenticated_user_can_create_hahitantsoa_event_draft(authenticated_client) -> None:
    customer = _customer()
    item = _item(kind="article")
    item.rental_price = 125000
    item.save(update_fields=["rental_price"])

    response = authenticated_client.post(
        EVENT_DRAFT_LIST_URL,
        data=_payload(customer, item),
        content_type="application/json",
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["status"] == "draft"
    assert payload["customer_id"] == str(customer.id)
    assert payload["customer_display_name"] == customer.display_name
    assert payload["public_reference"].startswith("H-")
    assert payload["event_name"] == "Corporate gala"
    assert payload["event_type"] == "engagement"
    assert payload["lines"][0]["inventory_item_id"] == str(item.id)
    assert payload["lines"][0]["inventory_item_kind"] == "article"
    assert payload["logistics_amount"] == "375000.00"
    assert payload["total_amount"] == "6875000.00"
    assert payload["prerequisite_status"] == _missing_prerequisite_status()
    assert HahitantsoaEventDraft.objects.count() == 1
    assert HahitantsoaEventDraftLine.objects.count() == 1
    draft = HahitantsoaEventDraft.objects.get()
    line = HahitantsoaEventDraftLine.objects.get()
    assert draft.created_by == authenticated_client.test_user
    assert line.created_by == authenticated_client.test_user
    assert line.updated_by is None


def test_event_draft_update_recalculates_persisted_commercial_totals(
    authenticated_client,
) -> None:
    customer = _customer()
    item = _item(kind="article")
    item.rental_price = 200000
    item.save(update_fields=["rental_price"])

    response = authenticated_client.post(
        EVENT_DRAFT_LIST_URL,
        data=_payload(customer, item),
        content_type="application/json",
    )

    assert response.status_code == 201
    draft_id = response.json()["id"]
    response = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft_id}/",
        data={
            "lines": [
                {
                    "inventory_item_id": str(item.id),
                    "quantity": 4,
                    "notes": "Quantité mise à jour",
                }
            ]
        },
        content_type="application/json",
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["logistics_amount"] == "800000.00"
    assert payload["total_amount"] == "7300000.00"
    draft = HahitantsoaEventDraft.objects.get(pk=draft_id)
    assert draft.logistics_amount == 800000
    assert draft.total_amount == 7300000


def test_authenticated_user_can_create_hahitantsoa_event_draft_without_inventory_lines(
    authenticated_client,
) -> None:
    customer = _customer()
    payload = _payload(customer, _item())
    payload["lines"] = []

    response = authenticated_client.post(
        EVENT_DRAFT_LIST_URL,
        data=payload,
        content_type="application/json",
    )

    assert response.status_code == 201
    assert response.json()["lines"] == []
    assert HahitantsoaEventDraft.objects.count() == 1
    assert HahitantsoaEventDraftLine.objects.count() == 0


def test_authenticated_user_can_read_event_draft_list_and_detail(authenticated_client) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Planning event",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(),
        quantity=1,
    )

    list_response = authenticated_client.get(EVENT_DRAFT_LIST_URL)
    detail_response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/")

    assert list_response.status_code == 200
    assert detail_response.status_code == 200
    assert list_response.json()[0]["id"] == str(draft.id)
    assert detail_response.json()["id"] == str(draft.id)
    assert list_response.json()[0]["prerequisite_status"] == _missing_prerequisite_status()
    assert detail_response.json()["prerequisite_status"] == _missing_prerequisite_status()


def test_event_draft_rejects_material_pack_lines(authenticated_client) -> None:
    customer = _customer()
    item = _item(kind="material_pack")
    payload = _payload(customer, item)
    payload["rental_type"] = "bare"

    response = authenticated_client.post(
        EVENT_DRAFT_LIST_URL,
        data=payload,
        content_type="application/json",
    )

    assert response.status_code == 400
    assert "lines" in response.json()
    assert HahitantsoaEventDraft.objects.count() == 0


def test_event_draft_rejects_article_lines_for_bare_rental(authenticated_client) -> None:
    customer = _customer()
    item = _item(kind="article")
    payload = _payload(customer, item)
    payload["rental_type"] = "bare"

    response = authenticated_client.post(
        EVENT_DRAFT_LIST_URL,
        data=payload,
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json()["lines"] == ["Location nue ne peut contenir aucun article ni pack."]
    assert HahitantsoaEventDraft.objects.count() == 0


def test_event_draft_update_keeps_scope_bounded_and_no_inventory_write(
    authenticated_client,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    customer = _customer()
    first_item = _item(name="Shared article", kind="article")
    second_item = _item(name="Shared material", kind="material")
    draft = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name="Initial event",
        rental_type="logistics",
        start_at=start_at,
        end_at=end_at,
        notes="Initial notes",
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=first_item,
        quantity=1,
        notes="Initial line",
        created_by=user,
    )
    availability_count = InventoryAvailability.objects.count()

    response = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data={
            "event_name": "Updated event",
            "venue_name": "Updated venue",
            "lines": [
                {
                    "inventory_item_id": str(second_item.id),
                    "quantity": 2,
                    "notes": "Updated line",
                }
            ],
        },
        content_type="application/json",
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["event_name"] == "Updated event"
    assert payload["venue_name"] == "Updated venue"
    assert len(payload["lines"]) == 1
    assert payload["lines"][0]["inventory_item_id"] == str(second_item.id)
    assert InventoryAvailability.objects.count() == availability_count
    draft.refresh_from_db()
    first_line = draft.lines.get(inventory_item=first_item)
    replacement_line = draft.lines.get(inventory_item=second_item)
    assert draft.updated_by == user
    assert draft.lines.filter(is_deleted=False).count() == 1
    assert draft.lines.filter(is_deleted=True).count() == 1
    first_line.refresh_from_db()
    replacement_line.refresh_from_db()
    assert first_line.updated_by == user
    assert replacement_line.created_by == user
    assert replacement_line.updated_by == user
    assert list(
        draft.lines.filter(is_deleted=False).values_list("inventory_item_id", flat=True)
    ) == [second_item.id]


def test_signed_event_draft_rejects_direct_inventory_update(authenticated_client) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    item = _item(kind="article")
    signed_at = timezone.now()
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Signed stock reservation",
        rental_type="logistics",
        start_at=start_at,
        end_at=end_at,
        contract_signed_at=signed_at,
        contract_signed_by=user,
        created_by=user,
    )
    line = HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=item,
        quantity=301,
        created_by=user,
    )

    response = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data={"lines": [{"inventory_item_id": str(item.id), "quantity": 300}]},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert "avenant" in response.json()["lines"]
    line.refresh_from_db()
    draft.refresh_from_db()
    assert line.quantity == 301
    assert not line.is_deleted
    assert draft.contract_signed_at == signed_at
    assert draft.contract_signed_by == user


def test_event_draft_update_can_keep_same_item_without_inventory_write(
    authenticated_client,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    customer = _customer()
    item = _item(name="Shared article", kind="article")
    draft = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name="Initial event",
        rental_type="logistics",
        start_at=start_at,
        end_at=end_at,
        notes="Initial notes",
        created_by=user,
    )
    line = HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=item,
        quantity=1,
        notes="Initial line",
        created_by=user,
    )
    availability_count = InventoryAvailability.objects.count()

    response = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data={
            "lines": [
                {
                    "inventory_item_id": str(item.id),
                    "quantity": 4,
                    "notes": "Updated line",
                }
            ],
        },
        content_type="application/json",
    )

    assert response.status_code == 200
    payload = response.json()
    assert len(payload["lines"]) == 1
    assert payload["lines"][0]["id"] == str(line.id)
    assert payload["lines"][0]["inventory_item_id"] == str(item.id)
    assert payload["lines"][0]["quantity"] == 4
    assert payload["lines"][0]["notes"] == "Updated line"
    assert InventoryAvailability.objects.count() == availability_count
    draft.refresh_from_db()
    line.refresh_from_db()
    assert draft.updated_by == user
    assert draft.lines.filter(is_deleted=False).count() == 1
    assert draft.lines.filter(is_deleted=True).count() == 0
    assert line.is_deleted is False
    assert line.created_by == user
    assert line.updated_by == user
    assert line.quantity == 4
    assert line.notes == "Updated line"


def test_event_draft_cannot_change_logistics_with_lines_to_bare(
    authenticated_client,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Rental type transition",
        rental_type="logistics",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(kind="article"),
        quantity=1,
        created_by=user,
    )

    response = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data={"rental_type": "bare"},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json()["lines"] == ["Location nue ne peut contenir aucun article ni pack."]


def test_event_draft_update_can_restore_previously_soft_deleted_item(
    authenticated_client,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    customer = _customer()
    first_item = _item(name="Shared article", kind="article")
    second_item = _item(name="Shared material", kind="material")
    draft = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name="Initial event",
        rental_type="logistics",
        start_at=start_at,
        end_at=end_at,
        notes="Initial notes",
        created_by=user,
    )
    first_line = HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=first_item,
        quantity=1,
        notes="First line",
        created_by=user,
    )
    availability_count = InventoryAvailability.objects.count()

    first_response = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data={
            "lines": [
                {
                    "inventory_item_id": str(second_item.id),
                    "quantity": 2,
                    "notes": "Second line",
                }
            ],
        },
        content_type="application/json",
    )

    assert first_response.status_code == 200

    second_response = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data={
            "lines": [
                {
                    "inventory_item_id": str(first_item.id),
                    "quantity": 3,
                    "notes": "Restored first line",
                }
            ],
        },
        content_type="application/json",
    )

    assert second_response.status_code == 200
    payload = second_response.json()
    assert len(payload["lines"]) == 1
    assert payload["lines"][0]["id"] == str(first_line.id)
    assert payload["lines"][0]["inventory_item_id"] == str(first_item.id)
    assert payload["lines"][0]["quantity"] == 3
    assert payload["lines"][0]["notes"] == "Restored first line"
    assert InventoryAvailability.objects.count() == availability_count
    draft.refresh_from_db()
    first_line.refresh_from_db()
    second_line = draft.lines.get(inventory_item=second_item)
    assert draft.updated_by == user
    assert draft.lines.filter(is_deleted=False).count() == 1
    assert draft.lines.filter(is_deleted=True).count() == 1
    assert first_line.is_deleted is False
    assert first_line.deleted_at is None
    assert first_line.created_by == user
    assert first_line.updated_by == user
    assert first_line.quantity == 3
    assert first_line.notes == "Restored first line"
    assert second_line.created_by == user
    assert second_line.updated_by == user
    assert second_line.is_deleted is True
    assert second_line.deleted_at is not None


def test_event_draft_soft_delete_hides_draft_without_inventory_write(
    staff_authenticated_client,
) -> None:
    start_at, end_at = _period()
    user = staff_authenticated_client.test_user
    item = _item()
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Delete forbidden",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=item,
        quantity=1,
        created_by=user,
    )
    InventoryAvailability.objects.create(
        inventory_item=item,
        status="blocked",
        start_at=start_at,
        end_at=end_at,
    )
    availability_count = InventoryAvailability.objects.count()
    line = draft.lines.get()

    response = staff_authenticated_client.delete(f"{EVENT_DRAFT_LIST_URL}{draft.id}/")

    assert response.status_code == 204
    draft.refresh_from_db()
    line.refresh_from_db()
    assert draft.is_deleted is True
    assert draft.deleted_at is not None
    assert draft.updated_by == user
    assert draft.lines.filter(is_deleted=False).count() == 0
    assert draft.lines.filter(is_deleted=True).count() == 1
    assert line.is_deleted is True
    assert line.deleted_at is not None
    assert line.created_by == user
    assert line.updated_by == user
    assert InventoryAvailability.objects.count() == availability_count
    assert staff_authenticated_client.get(EVENT_DRAFT_LIST_URL).json() == []
    assert staff_authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/").status_code == 404
    assert (
        staff_authenticated_client.get(
            f"{EVENT_DRAFT_LIST_URL}{draft.id}/availability-preview/"
        ).status_code
        == 404
    )


def test_authenticated_user_can_read_event_draft_availability_preview(authenticated_client) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    available_item = _item(name="Available shared article", kind="article")
    blocked_item = _item(name="Blocked shared material", kind="material")
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Preview event",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    available_line = HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=available_item,
        quantity=1,
    )
    blocked_line = HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=blocked_item,
        quantity=2,
    )
    InventoryAvailability.objects.create(
        inventory_item=blocked_item,
        status="blocked",
        start_at=start_at,
        end_at=end_at,
    )

    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/availability-preview/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["event_draft_id"] == str(draft.id)
    assert payload["public_reference"] == draft.public_reference
    assert payload["line_count"] == 2
    assert payload["available_line_count"] == 1
    assert payload["unavailable_line_count"] == 1
    assert [line["event_draft_line_id"] for line in payload["lines"]] == [
        str(available_line.id),
        str(blocked_line.id),
    ]
    assert [line["status"] for line in payload["lines"]] == ["available", "unavailable"]
    assert [line["conflict_count"] for line in payload["lines"]] == [0, 1]


def test_event_draft_availability_preview_returns_404_for_soft_deleted_draft(
    authenticated_client,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Hidden preview",
        start_at=start_at,
        end_at=end_at,
        is_deleted=True,
        deleted_at=timezone.now(),
        created_by=user,
    )

    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/availability-preview/")

    assert response.status_code == 404


def test_event_draft_availability_preview_rejects_write_methods(authenticated_client) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Readonly preview",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )

    response = authenticated_client.post(f"{EVENT_DRAFT_LIST_URL}{draft.id}/availability-preview/")

    assert response.status_code == 405


def test_authenticated_user_can_read_event_draft_confirmation_preflight(
    authenticated_client,
    django_user_model,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    actor = django_user_model.objects.create_user(
        username="hahitantsoa-preflight-marker-user",
        password="test-password",
    )
    item = _item(name="Available shared article", kind="article")
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Preflight event",
        rental_type="logistics",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=item,
        quantity=1,
        created_by=user,
    )
    _create_confirmation_truth(event_draft=draft, actor=actor)
    availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()

    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirmation-preflight/")

    assert response.status_code == 200
    payload = response.json()
    contract_document = draft.document_instances.get(template_key="hahitantsoa.contract.v1")
    deposit_payment = draft.payments.get(payment_kind="deposit")
    assert payload == {
        "event_draft_id": str(draft.id),
        "public_reference": draft.public_reference,
        "status": "draft",
        "can_confirm": True,
        "blockers": [],
        "active_line_count": 1,
        "unavailable_line_count": 0,
        "prerequisite_status": {
            "contract": {
                "status": "satisfied",
                "label": "Signed contract is linked to this event draft.",
                "truth_present": True,
                "marker_present": True,
                "source_id": str(contract_document.id),
                "recorded_at": contract_document.created_at.isoformat().replace("+00:00", "Z"),
            },
            "deposit": {
                "status": "satisfied",
                "label": "Confirmed deposit payment is linked to this event draft.",
                "truth_present": True,
                "marker_present": True,
                "source_id": str(deposit_payment.id),
                "recorded_at": deposit_payment.paid_at.isoformat().replace("+00:00", "Z"),
            },
            "ready_for_confirmation": True,
        },
    }
    assert InventoryAvailability.objects.count() == availability_count
    assert ReservationDraft.objects.count() == reservation_count


def test_event_draft_confirmation_preflight_reports_blockers_without_inventory_write(
    authenticated_client,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    blocked_item = _item(name="Blocked shared material", kind="material")
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(is_active=False),
        event_name="Blocked preflight",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=blocked_item,
        quantity=1,
        created_by=user,
    )
    InventoryAvailability.objects.create(
        inventory_item=blocked_item,
        status="blocked",
        start_at=start_at,
        end_at=end_at,
    )
    availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()

    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirmation-preflight/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["event_draft_id"] == str(draft.id)
    assert payload["public_reference"] == draft.public_reference
    assert payload["status"] == "draft"
    assert payload["can_confirm"] is False
    assert payload["active_line_count"] == 1
    assert payload["unavailable_line_count"] == 1
    assert payload["blockers"] == [
        RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
        RESERVATION_CONFIRMATION_BLOCKER_ACTIVE_AVAILABILITY_CONFLICT,
        RESERVATION_CONFIRMATION_BLOCKER_MISSING_SIGNED_CONTRACT,
        RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DEPOSIT,
    ]
    assert payload["prerequisite_status"] == _missing_prerequisite_status()
    assert InventoryAvailability.objects.count() == availability_count
    assert ReservationDraft.objects.count() == reservation_count


def test_event_draft_confirmation_preflight_exposes_stale_marker_status(
    authenticated_client,
    django_user_model,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    actor = django_user_model.objects.create_user(
        username="hahitantsoa-stale-marker-user",
        password="test-password",
    )
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Stale marker preflight",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
        contract_signed_at=timezone.now(),
        contract_signed_by=actor,
        required_deposit_received_at=timezone.now(),
        required_deposit_received_by=actor,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(kind="article"),
        quantity=1,
        created_by=user,
    )

    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirmation-preflight/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["prerequisite_status"]["contract"]["status"] == "missing"
    assert payload["prerequisite_status"]["contract"]["marker_present"] is True
    assert (
        payload["prerequisite_status"]["contract"]["label"]
        == "Contract marker is present, but durable contract truth is missing."
    )
    assert payload["prerequisite_status"]["deposit"]["status"] == "missing"
    assert payload["prerequisite_status"]["deposit"]["marker_present"] is True
    assert (
        payload["prerequisite_status"]["deposit"]["label"]
        == "Deposit marker is present, but durable payment truth is missing."
    )


def test_event_draft_confirmation_preflight_blocks_empty_active_lines(
    authenticated_client,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Empty preflight",
        rental_type="logistics",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    line = HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(),
        quantity=1,
        created_by=user,
    )
    line.is_deleted = True
    line.deleted_at = timezone.now()
    line.save(update_fields=["is_deleted", "deleted_at"])
    availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()

    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirmation-preflight/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["can_confirm"] is False
    assert payload["active_line_count"] == 0
    assert payload["unavailable_line_count"] == 0
    assert payload["blockers"] == [RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA]
    assert InventoryAvailability.objects.count() == availability_count
    assert ReservationDraft.objects.count() == reservation_count


def test_event_draft_confirmation_preflight_blocks_when_signed_contract_marker_is_missing(
    authenticated_client,
    django_user_model,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    actor = django_user_model.objects.create_user(
        username="hahitantsoa-deposit-ready-user",
        password="test-password",
    )
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Missing contract marker",
        rental_type="logistics",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(kind="article"),
        quantity=1,
        created_by=user,
    )
    draft.contract_signed_at = timezone.now()
    draft.contract_signed_by = actor
    draft.save(update_fields=["contract_signed_at", "contract_signed_by"])

    payment = create_payment(
        actor=actor,
        hahitantsoa_event_draft=draft,
        payment_kind="deposit",
        payment_method="cash",
        payment_status="pending",
        amount="300000.00",
    )
    confirm_payment(payment=payment, actor=actor)
    _mark_deposit_received_for_test(event_draft=draft, actor=actor)

    draft.contract_signed_at = None
    draft.contract_signed_by = None
    draft.save(update_fields=["contract_signed_at", "contract_signed_by"])

    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirmation-preflight/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["can_confirm"] is False
    assert payload["blockers"] == [RESERVATION_CONFIRMATION_BLOCKER_MISSING_SIGNED_CONTRACT]
    assert payload["prerequisite_status"]["contract"]["status"] == "missing"
    assert payload["prerequisite_status"]["contract"]["marker_present"] is False
    assert payload["prerequisite_status"]["deposit"]["status"] == "satisfied"


def test_event_draft_confirmation_preflight_blocks_when_required_deposit_marker_is_missing(
    authenticated_client,
    django_user_model,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    actor = django_user_model.objects.create_user(
        username="hahitantsoa-contract-ready-user",
        password="test-password",
    )
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Missing deposit marker",
        rental_type="logistics",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(kind="article"),
        quantity=1,
        created_by=user,
    )
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract.v1",
        actor=actor,
    )
    from apps.documents.runtime import generate_document_instance_html

    generate_document_instance_html(document_instance=instance, actor=actor)
    _mark_contract_signed_for_test(event_draft=draft, actor=actor)

    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirmation-preflight/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["can_confirm"] is False
    assert payload["blockers"] == [RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DEPOSIT]
    assert payload["prerequisite_status"]["contract"]["status"] == "satisfied"
    assert payload["prerequisite_status"]["deposit"]["status"] == "missing"
    assert payload["prerequisite_status"]["deposit"]["marker_present"] is False


def test_owner_can_mark_generated_contract_as_signed(authenticated_client) -> None:
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    start_at, end_at = _period()
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Sign contract API",
        rental_type="bare",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract.v1",
        actor=user,
    )
    from apps.documents.runtime import generate_document_instance_html

    generate_document_instance_html(document_instance=instance, actor=user)

    response = authenticated_client.post(f"{EVENT_DRAFT_LIST_URL}{draft.id}/contract-signed/")

    assert response.status_code == 200
    draft.refresh_from_db()
    assert draft.contract_signed_at is not None
    assert draft.contract_signed_by_id == user.pk


def test_second_user_with_same_role_can_access_confirmation_preflight(
    authenticated_client,
    authenticated_client_two,
) -> None:
    start_at, end_at = _period()
    owner = authenticated_client.test_user
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Shared preflight event",
        start_at=start_at,
        end_at=end_at,
        created_by=owner,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(),
        quantity=1,
        created_by=owner,
    )

    response = authenticated_client_two.get(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirmation-preflight/"
    )

    assert response.status_code == 200
    assert response.json()["event_draft_id"] == str(draft.id)


def test_confirmed_event_draft_amendment_preflight_allows_confirmed_owner_draft(
    authenticated_client,
) -> None:
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=user, item=_item(kind="article"))
    availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()

    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/amendment-preflight/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["event_draft_id"] == str(draft.id)
    assert payload["status"] == "confirmed"
    assert payload["can_amend"] is True
    assert payload["blockers"] == []
    assert payload["active_line_count"] == 1
    assert InventoryAvailability.objects.count() == availability_count
    assert ReservationDraft.objects.count() == reservation_count


def test_draft_event_draft_amendment_preflight_blocks_unconfirmed_draft(
    authenticated_client,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Draft amendment preflight",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(kind="article"),
        quantity=1,
        created_by=user,
    )

    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/amendment-preflight/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "draft"
    assert payload["can_amend"] is False
    assert payload["blockers"] == ["draft_not_confirmed_for_amendment"]
    assert payload["active_line_count"] == 1


def test_second_user_with_same_role_can_access_amendment_preflight(
    authenticated_client,
    authenticated_client_two,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=owner, item=_item(kind="article"))

    response = authenticated_client_two.get(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/amendment-preflight/"
    )

    assert response.status_code == 200
    assert response.json()["event_draft_id"] == str(draft.id)
    assert response.json()["status"] == "confirmed"
    assert response.json()["can_amend"] is True


def test_event_draft_amendment_preflight_rejects_write_methods(authenticated_client) -> None:
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=user, item=_item(kind="article"))

    response = authenticated_client.post(f"{EVENT_DRAFT_LIST_URL}{draft.id}/amendment-preflight/")

    assert response.status_code == 405


def test_owner_can_create_list_and_read_amendment_request_for_confirmed_draft(
    authenticated_client,
) -> None:
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=user, item=_item(kind="article"))
    inventory_availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()

    create_response = authenticated_client.post(
        _amendment_request_list_url(draft.id),
        data={
            "reason": "Customer changed event timing",
            "notes": "Need to review the confirmed material mix.",
        },
        content_type="application/json",
    )

    assert create_response.status_code == 201
    create_payload = create_response.json()
    amendment_request_payload = create_payload["amendment_request"]
    amendment_request_id = amendment_request_payload["id"]
    assert amendment_request_payload["event_draft_id"] == str(draft.id)
    assert amendment_request_payload["status"] == "draft"
    assert amendment_request_payload["reason"] == "Customer changed event timing"
    assert amendment_request_payload["notes"] == "Need to review the confirmed material mix."

    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.get(pk=amendment_request_id)
    assert amendment_request.event_draft_id == draft.id
    assert amendment_request.created_by == user
    assert amendment_request.updated_by is None
    draft.refresh_from_db()
    assert draft.status == "confirmed"
    assert draft.updated_by == user
    assert InventoryAvailability.objects.count() == inventory_availability_count
    assert ReservationDraft.objects.count() == reservation_count
    assert amendment_request.created_at is not None

    list_response = authenticated_client.get(_amendment_request_list_url(draft.id))
    assert list_response.status_code == 200
    assert [item["id"] for item in list_response.json()] == [str(amendment_request.id)]

    detail_response = authenticated_client.get(
        _amendment_request_detail_url(draft.id, amendment_request.id)
    )
    assert detail_response.status_code == 200
    assert detail_response.json()["id"] == str(amendment_request.id)
    assert detail_response.json()["lines"] == []


def test_owner_can_apply_hahitantsoa_amendment_and_replay_is_idempotent(
    authenticated_client,
    django_user_model,
) -> None:
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=user, item=_item(kind="article"))
    _create_confirmation_truth(event_draft=draft, actor=user)
    expected_start_at = draft.start_at
    expected_end_at = draft.end_at
    request_response = authenticated_client.post(
        _amendment_request_list_url(draft.id),
        data={
            "reason": "Client requests commercial changes",
            "changed_event_name": "Updated event name",
            "changed_event_type": "civil_wedding",
            "changed_venue_name": "Updated venue",
            "changed_location_details": "Updated location details",
            "changed_service_notes": "Updated service notes",
            "changed_notes": "Updated operational notes",
        },
        content_type="application/json",
    )
    assert request_response.status_code == 201
    amendment_id = request_response.json()["amendment_request"]["id"]

    apply_response = authenticated_client.post(_amendment_request_apply_url(draft.id, amendment_id))
    assert apply_response.status_code == 200
    payload = apply_response.json()["amendment_request"]
    assert payload["status"] == "applied"
    assert payload["amendment_sequence"] == 1
    assert payload["document_instance_id"]
    assert payload["source_contract_document_id"]
    assert payload["applied_at"]

    draft.refresh_from_db()
    assert draft.start_at == expected_start_at
    assert draft.end_at == expected_end_at
    assert draft.event_type == "civil_wedding"
    assert draft.event_name == "Updated event name"
    assert draft.venue_name == "Updated venue"
    assert draft.location_details == "Updated location details"
    assert draft.service_notes == "Updated service notes"
    assert draft.notes == "Updated operational notes"
    active_availability = InventoryAvailability.objects.get(
        hahitantsoa_event_draft=draft,
        is_deleted=False,
    )
    assert active_availability.start_at == expected_start_at
    assert active_availability.end_at == expected_end_at
    amendment_document = draft.document_instances.get(id=payload["document_instance_id"])
    assert amendment_document.template_key == "hahitantsoa.contract_amendment.v1"
    assert amendment_document.document_reference == f"{draft.public_reference}-AV-01"
    assert amendment_document.amendment_sequence == 1
    assert (
        str(amendment_document.amendment_source_document_id)
        == payload["source_contract_document_id"]
    )

    replay_response = authenticated_client.post(
        _amendment_request_apply_url(draft.id, amendment_id)
    )
    assert replay_response.status_code == 200
    assert (
        replay_response.json()["amendment_request"]["document_instance_id"]
        == payload["document_instance_id"]
    )
    assert (
        draft.document_instances.filter(template_key="hahitantsoa.contract_amendment.v1").count()
        == 1
    )


def test_amendment_request_creation_rejects_draft_state_original(authenticated_client) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Draft amendment request target",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(kind="article"),
        quantity=1,
        created_by=user,
    )
    inventory_availability_count = InventoryAvailability.objects.count()

    response = authenticated_client.post(
        _amendment_request_list_url(draft.id),
        data={"reason": "Should fail"},
        content_type="application/json",
    )

    assert response.status_code == 400
    payload = response.json()
    assert payload["code"] == "draft_not_confirmed_for_amendment"
    assert HahitantsoaEventDraftAmendmentRequest.objects.count() == 0
    assert InventoryAvailability.objects.count() == inventory_availability_count
    draft.refresh_from_db()
    assert draft.status == "draft"


def test_amendment_request_creation_requires_reservation_sensitive_staff(
    authenticated_client,
) -> None:
    user = authenticated_client.test_user
    draft = _confirmed_draft(user=user, item=_item(kind="article"))

    response = authenticated_client.post(
        _amendment_request_list_url(draft.id),
        data={"reason": "Needs staff boundary"},
        content_type="application/json",
    )

    assert response.status_code == 403
    assert (
        response.json()["detail"]
        == "Actor is not allowed to perform a reservation-sensitive write."
    )
    assert HahitantsoaEventDraftAmendmentRequest.objects.count() == 0


def test_amendment_request_creation_returns_404_for_deleted_original(authenticated_client) -> None:
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=user, item=_item(kind="article"))
    draft.is_deleted = True
    draft.deleted_at = timezone.now()
    draft.save(update_fields=["is_deleted", "deleted_at"])

    response = authenticated_client.post(
        _amendment_request_list_url(draft.id),
        data={"reason": "Should stay hidden"},
        content_type="application/json",
    )

    assert response.status_code == 404
    assert HahitantsoaEventDraftAmendmentRequest.objects.count() == 0


def test_second_user_with_same_role_can_access_and_create_amendment_requests(
    authenticated_client,
    authenticated_client_two,
) -> None:
    from django.contrib.auth.models import Group

    from apps.identity.roles import IdentityRole

    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    peer = authenticated_client_two.test_user
    sensitive_group, _ = Group.objects.get_or_create(
        name=IdentityRole.RESERVATION_SENSITIVE_OPERATOR.value
    )
    peer.groups.add(sensitive_group)
    draft = _confirmed_draft(user=owner, item=_item(kind="article"))
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=draft,
        reason="Owner-only change",
        created_by=owner,
    )

    list_response = authenticated_client_two.get(_amendment_request_list_url(draft.id))
    create_response = authenticated_client_two.post(
        _amendment_request_list_url(draft.id),
        data={"reason": "Peer change"},
        content_type="application/json",
    )
    detail_response = authenticated_client_two.get(
        _amendment_request_detail_url(draft.id, amendment_request.id)
    )

    assert list_response.status_code == 200
    assert len(list_response.json()) == 1
    assert create_response.status_code == 201
    assert detail_response.status_code == 200
    assert detail_response.json()["id"] == str(amendment_request.id)


def test_owner_can_update_amendment_request_metadata_without_side_effects(
    authenticated_client,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=owner, item=_item(kind="article"))
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=draft,
        reason="Initial reason",
        notes="Initial notes",
        created_by=owner,
    )
    inventory_availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()
    original_updated_at = amendment_request.updated_at

    response = authenticated_client.patch(
        _amendment_request_detail_url(draft.id, amendment_request.id),
        data={
            "reason": "Updated reason",
            "notes": "Updated notes",
            "status": "confirmed",
            "event_draft_id": str(uuid.uuid4()),
        },
        content_type="application/json",
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == str(amendment_request.id)
    assert payload["reason"] == "Updated reason"
    assert payload["notes"] == "Updated notes"
    assert payload["status"] == "draft"
    assert payload["event_draft_id"] == str(draft.id)
    assert payload["lines"] == []
    amendment_request.refresh_from_db()
    draft.refresh_from_db()
    assert amendment_request.reason == "Updated reason"
    assert amendment_request.notes == "Updated notes"
    assert amendment_request.status == "draft"
    assert amendment_request.event_draft_id == draft.id
    assert amendment_request.updated_by == owner
    assert amendment_request.updated_at >= original_updated_at
    assert draft.status == "confirmed"
    assert InventoryAvailability.objects.count() == inventory_availability_count
    assert ReservationDraft.objects.count() == reservation_count


def test_amendment_request_responses_include_proposed_lines(
    authenticated_client,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=owner, item=_item(kind="article"))
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=draft,
        reason="Need proposed line changes",
        created_by=owner,
    )
    first_item = _item(name="Updated article", kind="article")
    second_item = _item(name="Updated material", kind="material")
    HahitantsoaEventDraftAmendmentRequestLine.objects.create(
        amendment_request=amendment_request,
        inventory_item=first_item,
        quantity=4,
        notes="Increase quantity",
        created_by=owner,
    )
    HahitantsoaEventDraftAmendmentRequestLine.objects.create(
        amendment_request=amendment_request,
        inventory_item=second_item,
        quantity=1,
        notes="Add shared material",
        created_by=owner,
    )

    list_response = authenticated_client.get(_amendment_request_list_url(draft.id))
    detail_response = authenticated_client.get(
        _amendment_request_detail_url(draft.id, amendment_request.id)
    )

    assert list_response.status_code == 200
    assert detail_response.status_code == 200

    list_payload = list_response.json()
    assert len(list_payload) == 1
    assert [line["inventory_item_kind"] for line in list_payload[0]["lines"]] == [
        "article",
        "material",
    ]
    assert [line["quantity"] for line in list_payload[0]["lines"]] == [4, 1]

    detail_payload = detail_response.json()
    assert [line["inventory_item_name"] for line in detail_payload["lines"]] == [
        "Updated article",
        "Updated material",
    ]


def test_owner_can_create_list_read_update_and_soft_delete_amendment_request_lines(
    authenticated_client,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=owner, item=_item(kind="article"))
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=draft,
        reason="Need proposal lines",
        created_by=owner,
    )
    original_line = draft.lines.get()
    first_item = _item(name="Proposal article", kind="article")
    restored_item = _item(name="Proposal material", kind="material")
    inventory_availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()

    create_response = authenticated_client.post(
        _amendment_request_line_list_url(draft.id, amendment_request.id),
        data={
            "inventory_item_id": str(first_item.id),
            "quantity": 2,
            "notes": "First proposal",
        },
        content_type="application/json",
    )

    assert create_response.status_code == 201
    line_id = create_response.json()["id"]
    line = HahitantsoaEventDraftAmendmentRequestLine.objects.get(pk=line_id)
    assert line.created_by == owner
    assert line.updated_by == owner

    list_response = authenticated_client.get(
        _amendment_request_line_list_url(draft.id, amendment_request.id)
    )
    detail_response = authenticated_client.get(
        _amendment_request_line_detail_url(draft.id, amendment_request.id, line.id)
    )

    assert list_response.status_code == 200
    assert detail_response.status_code == 200
    assert [item["id"] for item in list_response.json()] == [str(line.id)]
    assert detail_response.json()["inventory_item_id"] == str(first_item.id)

    update_response = authenticated_client.patch(
        _amendment_request_line_detail_url(draft.id, amendment_request.id, line.id),
        data={
            "inventory_item_id": str(restored_item.id),
            "quantity": 5,
            "notes": "Updated proposal",
        },
        content_type="application/json",
    )

    assert update_response.status_code == 200
    line.refresh_from_db()
    assert line.inventory_item_id == restored_item.id
    assert line.quantity == 5
    assert line.notes == "Updated proposal"
    assert line.updated_by == owner

    delete_response = authenticated_client.delete(
        _amendment_request_line_detail_url(draft.id, amendment_request.id, line.id)
    )
    assert delete_response.status_code == 204
    line.refresh_from_db()
    assert line.is_deleted is True
    assert line.deleted_at is not None
    assert line.updated_by == owner

    restore_response = authenticated_client.post(
        _amendment_request_line_list_url(draft.id, amendment_request.id),
        data={
            "inventory_item_id": str(restored_item.id),
            "quantity": 7,
            "notes": "Restored proposal",
        },
        content_type="application/json",
    )
    assert restore_response.status_code == 201
    assert restore_response.json()["id"] == str(line.id)
    line.refresh_from_db()
    assert line.is_deleted is False
    assert line.deleted_at is None
    assert line.quantity == 7
    assert line.notes == "Restored proposal"

    draft.refresh_from_db()
    original_line.refresh_from_db()
    assert draft.status == "confirmed"
    assert draft.lines.filter(is_deleted=False).count() == 1
    assert original_line.is_deleted is False
    assert InventoryAvailability.objects.count() == inventory_availability_count
    assert ReservationDraft.objects.count() == reservation_count


def test_second_user_with_same_role_can_access_amendment_request_lines(
    authenticated_client,
    authenticated_client_two,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=owner, item=_item(kind="article"))
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=draft,
        created_by=owner,
    )
    line = HahitantsoaEventDraftAmendmentRequestLine.objects.create(
        amendment_request=amendment_request,
        inventory_item=_item(kind="article"),
        quantity=1,
        created_by=owner,
    )

    list_response = authenticated_client_two.get(
        _amendment_request_line_list_url(draft.id, amendment_request.id)
    )
    create_response = authenticated_client_two.post(
        _amendment_request_line_list_url(draft.id, amendment_request.id),
        data={"inventory_item_id": str(_item(kind="material").id), "quantity": 1},
        content_type="application/json",
    )
    detail_response = authenticated_client_two.get(
        _amendment_request_line_detail_url(draft.id, amendment_request.id, line.id)
    )
    update_response = authenticated_client_two.patch(
        _amendment_request_line_detail_url(draft.id, amendment_request.id, line.id),
        data={"quantity": 2},
        content_type="application/json",
    )
    delete_response = authenticated_client_two.delete(
        _amendment_request_line_detail_url(draft.id, amendment_request.id, line.id)
    )

    assert list_response.status_code == 200
    assert create_response.status_code == 201
    assert detail_response.status_code == 200
    assert update_response.status_code == 200
    assert delete_response.status_code == 204


def test_wrong_event_draft_amendment_request_path_returns_404_for_line_endpoints(
    authenticated_client,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    first_draft = _confirmed_draft(user=owner, item=_item(kind="article"))
    second_draft = _confirmed_draft(user=owner, item=_item(kind="material"))
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=first_draft,
        created_by=owner,
    )
    line = HahitantsoaEventDraftAmendmentRequestLine.objects.create(
        amendment_request=amendment_request,
        inventory_item=_item(kind="article"),
        quantity=1,
        created_by=owner,
    )

    list_response = authenticated_client.get(
        _amendment_request_line_list_url(second_draft.id, amendment_request.id)
    )
    detail_response = authenticated_client.get(
        _amendment_request_line_detail_url(second_draft.id, amendment_request.id, line.id)
    )

    assert list_response.status_code == 404
    assert detail_response.status_code == 404


def test_owner_can_read_amendment_request_availability_preflight_without_side_effects(
    authenticated_client,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    original_item = _item(name="Original article", kind="article")
    draft = _confirmed_draft(user=owner, item=original_item)
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=draft,
        reason="Availability preview",
        created_by=owner,
    )
    available_item = _item(name="Available material", kind="material")
    unavailable_item = _item(name="Unavailable article", kind="article")
    HahitantsoaEventDraftAmendmentRequestLine.objects.create(
        amendment_request=amendment_request,
        inventory_item=available_item,
        quantity=2,
        notes="Should stay available",
        created_by=owner,
    )
    previewed_line = HahitantsoaEventDraftAmendmentRequestLine.objects.create(
        amendment_request=amendment_request,
        inventory_item=unavailable_item,
        quantity=1,
        notes="Should conflict",
        created_by=owner,
    )
    InventoryAvailability.objects.create(
        inventory_item=unavailable_item,
        status="reserved",
        start_at=draft.start_at,
        end_at=draft.end_at,
        notes="Blocking availability",
    )
    inventory_availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()
    original_line = draft.lines.get()

    response = authenticated_client.get(
        _amendment_request_availability_preflight_url(draft.id, amendment_request.id)
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["amendment_request_id"] == str(amendment_request.id)
    assert payload["event_draft_id"] == str(draft.id)
    assert payload["public_reference"] == draft.public_reference
    assert payload["status"] == amendment_request.status
    assert payload["line_count"] == 2
    assert payload["available_line_count"] == 1
    assert payload["unavailable_line_count"] == 1
    assert [line["inventory_item_name"] for line in payload["lines"]] == [
        "Available material",
        "Unavailable article",
    ]
    assert [line["status"] for line in payload["lines"]] == ["available", "unavailable"]
    assert payload["lines"][1]["amendment_request_line_id"] == str(previewed_line.id)
    assert payload["lines"][1]["conflict_count"] >= 1
    draft.refresh_from_db()
    original_line.refresh_from_db()
    assert draft.status == "confirmed"
    assert original_line.inventory_item_id == original_item.id
    assert original_line.quantity == 1
    assert original_line.is_deleted is False
    assert InventoryAvailability.objects.count() == inventory_availability_count
    assert ReservationDraft.objects.count() == reservation_count


def test_second_user_with_same_role_can_access_amendment_request_availability_preflight(
    authenticated_client,
    authenticated_client_two,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=owner, item=_item(kind="article"))
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=draft,
        created_by=owner,
    )

    response = authenticated_client_two.get(
        _amendment_request_availability_preflight_url(draft.id, amendment_request.id)
    )

    assert response.status_code == 200
    assert response.json()["amendment_request_id"] == str(amendment_request.id)


def test_wrong_event_draft_amendment_request_path_returns_404_for_availability_preflight(
    authenticated_client,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    first_draft = _confirmed_draft(user=owner, item=_item(kind="article"))
    second_draft = _confirmed_draft(user=owner, item=_item(kind="material"))
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=first_draft,
        created_by=owner,
    )

    response = authenticated_client.get(
        _amendment_request_availability_preflight_url(second_draft.id, amendment_request.id)
    )

    assert response.status_code == 404


def test_amendment_request_availability_preflight_rejects_write_methods(
    authenticated_client,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=owner, item=_item(kind="article"))
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=draft,
        created_by=owner,
    )

    response = authenticated_client.post(
        _amendment_request_availability_preflight_url(draft.id, amendment_request.id)
    )

    assert response.status_code == 405


def test_second_user_with_same_role_can_update_another_users_amendment_request(
    authenticated_client,
    authenticated_client_two,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=owner, item=_item(kind="article"))
    amendment_request = HahitantsoaEventDraftAmendmentRequest.objects.create(
        event_draft=draft,
        reason="Owner-only",
        created_by=owner,
    )

    response = authenticated_client_two.patch(
        _amendment_request_detail_url(draft.id, amendment_request.id),
        data={"reason": "Updated by peer"},
        content_type="application/json",
    )

    assert response.status_code == 200
    amendment_request.refresh_from_db()
    assert amendment_request.reason == "Updated by peer"
    assert amendment_request.created_by == owner
    assert amendment_request.updated_by == authenticated_client_two.test_user


def test_authenticated_user_can_confirm_own_event_draft(
    authenticated_client,
    django_user_model,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    actor = django_user_model.objects.create_user(
        username="hahitantsoa-confirm-api-user",
        password="test-password",
    )
    item = _item(name="Confirmable shared article", kind="article")
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Confirm via API",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=item,
        quantity=1,
        created_by=user,
    )
    _create_confirmation_truth(event_draft=draft, actor=actor)
    availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()

    response = authenticated_client.post(f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirm/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "confirmed"
    assert payload["public_reference"] == draft.public_reference
    assert payload["blocked_item_count"] == 1
    assert payload["event_draft"]["id"] == str(draft.id)
    assert payload["event_draft"]["status"] == "confirmed"
    draft.refresh_from_db()
    assert draft.status == "confirmed"
    assert draft.confirmed_at is not None
    assert InventoryAvailability.objects.count() == availability_count + 1
    assert InventoryAvailability.objects.get(hahitantsoa_event_draft=draft).status == "reserved"
    assert ReservationDraft.objects.count() == reservation_count


def test_event_draft_confirm_returns_preflight_blockers_without_mutating_state(
    authenticated_client,
    django_user_model,
) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    actor = django_user_model.objects.create_user(
        username="hahitantsoa-confirm-blocker-user",
        password="test-password",
    )
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Blocked confirm API",
        rental_type="logistics",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=_item(kind="article"),
        quantity=1,
        created_by=user,
    )
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract.v1",
        actor=actor,
    )
    from apps.documents.runtime import generate_document_instance_html

    generate_document_instance_html(document_instance=instance, actor=actor)
    _mark_contract_signed_for_test(event_draft=draft, actor=actor)
    availability_count = InventoryAvailability.objects.count()

    response = authenticated_client.post(f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirm/")

    assert response.status_code == 400
    payload = response.json()
    assert payload["code"] == "confirmation_preflight_failed"
    assert payload["blockers"] == [RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DEPOSIT]
    draft.refresh_from_db()
    assert draft.status == "draft"
    assert draft.confirmed_at is None
    assert InventoryAvailability.objects.count() == availability_count


def test_confirmed_event_draft_patch_is_rejected_without_inventory_mutation(
    authenticated_client,
) -> None:
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    item = _item(name="Confirmed shared article", kind="article")
    draft = _confirmed_draft(user=user, item=item)
    availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()

    response = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data={"event_name": "Should not update"},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json()["code"] == "confirmed_draft_is_immutable"
    draft.refresh_from_db()
    assert draft.event_name == "Confirmed event"
    assert draft.status == "confirmed"
    assert draft.is_deleted is False
    assert InventoryAvailability.objects.count() == availability_count
    assert ReservationDraft.objects.count() == reservation_count


def test_confirmed_event_draft_put_is_rejected_without_inventory_mutation(
    authenticated_client,
) -> None:
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    original_item = _item(name="Original confirmed article", kind="article")
    replacement_item = _item(name="Replacement confirmed material", kind="material")
    draft = _confirmed_draft(user=user, item=original_item)
    availability_count = InventoryAvailability.objects.count()

    response = authenticated_client.put(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data=_payload(draft.customer, replacement_item),
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json()["code"] == "confirmed_draft_is_immutable"
    draft.refresh_from_db()
    assert draft.status == "confirmed"
    assert draft.event_name == "Confirmed event"
    assert InventoryAvailability.objects.count() == availability_count
    assert draft.lines.filter(is_deleted=False).count() == 1
    assert draft.lines.get().inventory_item_id == original_item.id


def test_confirmed_event_draft_delete_is_rejected_without_inventory_mutation(
    authenticated_client,
) -> None:
    user = authenticated_client.test_user
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=user, item=_item())
    availability_count = InventoryAvailability.objects.count()
    reservation_count = ReservationDraft.objects.count()

    response = authenticated_client.delete(f"{EVENT_DRAFT_LIST_URL}{draft.id}/")

    assert response.status_code == 400
    assert response.json()["code"] == "confirmed_draft_is_immutable"
    draft.refresh_from_db()
    assert draft.status == "confirmed"
    assert draft.is_deleted is False
    assert draft.deleted_at is None
    assert draft.lines.filter(is_deleted=False).count() == 1
    assert InventoryAvailability.objects.count() == availability_count
    assert ReservationDraft.objects.count() == reservation_count


def test_second_user_sees_confirmed_draft_and_gets_lifecycle_error_for_direct_mutation(
    authenticated_client,
    authenticated_client_two,
) -> None:
    owner = authenticated_client.test_user
    owner.is_staff = True
    owner.save(update_fields=["is_staff"])
    draft = _confirmed_draft(user=owner, item=_item())

    detail_response = authenticated_client_two.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/")
    update_response = authenticated_client_two.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data={"event_name": "Hidden"},
        content_type="application/json",
    )
    delete_response = authenticated_client_two.delete(f"{EVENT_DRAFT_LIST_URL}{draft.id}/")

    assert detail_response.status_code == 200
    assert detail_response.json()["id"] == str(draft.id)
    assert update_response.status_code == 400
    assert update_response.json()["code"] == "confirmed_draft_is_immutable"
    assert delete_response.status_code == 403


def test_second_user_with_same_role_can_list_read_update_and_preview_draft(
    authenticated_client,
    authenticated_client_two,
) -> None:
    from django.contrib.auth.models import Group

    from apps.identity.roles import IdentityRole

    start_at, end_at = _period()
    owner = authenticated_client.test_user
    other_user = authenticated_client_two.test_user
    sensitive_group, _ = Group.objects.get_or_create(
        name=IdentityRole.RESERVATION_SENSITIVE_OPERATOR.value
    )
    other_user.groups.add(sensitive_group)
    item = _item()
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Shared event",
        start_at=start_at,
        end_at=end_at,
        created_by=owner,
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=item,
        quantity=1,
    )

    list_response = authenticated_client_two.get(EVENT_DRAFT_LIST_URL)
    detail_response = authenticated_client_two.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/")
    update_response = authenticated_client_two.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data={"event_name": "Updated by peer"},
        content_type="application/json",
    )
    delete_response = authenticated_client_two.delete(f"{EVENT_DRAFT_LIST_URL}{draft.id}/")
    preview_response = authenticated_client_two.get(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/availability-preview/"
    )
    preflight_response = authenticated_client_two.get(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirmation-preflight/"
    )
    amendment_preflight_response = authenticated_client_two.get(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/amendment-preflight/"
    )
    confirm_response = authenticated_client_two.post(f"{EVENT_DRAFT_LIST_URL}{draft.id}/confirm/")

    assert list_response.status_code == 200
    assert len(list_response.json()) == 1
    assert list_response.json()[0]["id"] == str(draft.id)
    assert detail_response.status_code == 200
    assert update_response.status_code == 200
    assert delete_response.status_code == 403
    assert preview_response.status_code == 200
    assert preflight_response.status_code == 200
    assert amendment_preflight_response.status_code == 200
    assert confirm_response.status_code == 400
    assert confirm_response.json()["code"] == "confirmation_preflight_failed"
    assert "missing_signed_contract" in confirm_response.json()["blockers"]
    draft.refresh_from_db()
    assert draft.created_by == owner
    assert draft.updated_by == other_user
    assert draft.event_name == "Updated by peer"
    assert draft.is_deleted is False


def test_unauthenticated_client_cannot_access_event_drafts() -> None:
    from rest_framework.test import APIClient

    unauthenticated = APIClient()
    list_response = unauthenticated.get(EVENT_DRAFT_LIST_URL)
    assert list_response.status_code in (401, 403)


def test_event_draft_detail_hides_soft_deleted_lines_after_update(authenticated_client) -> None:
    start_at, end_at = _period()
    user = authenticated_client.test_user
    first_item = _item(name="Shared article", kind="article")
    second_item = _item(name="Shared material", kind="material")
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Line replacement event",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    original_line = HahitantsoaEventDraftLine.objects.create(
        event_draft=draft,
        inventory_item=first_item,
        quantity=1,
    )

    response = authenticated_client.put(
        f"{EVENT_DRAFT_LIST_URL}{draft.id}/",
        data=_payload(draft.customer, second_item),
        content_type="application/json",
    )

    assert response.status_code == 200
    payload = response.json()
    assert len(payload["lines"]) == 1
    assert payload["lines"][0]["inventory_item_id"] == str(second_item.id)
    original_line.refresh_from_db()
    assert original_line.is_deleted is True
    assert original_line.deleted_at is not None
    detail_response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}{draft.id}/")
    assert detail_response.status_code == 200
    assert len(detail_response.json()["lines"]) == 1
    assert detail_response.json()["lines"][0]["inventory_item_id"] == str(second_item.id)


def test_event_draft_list_filter_by_status(authenticated_client) -> None:
    user = authenticated_client.test_user
    start_at, end_at = _period()
    matching = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Confirmed event",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
        status="confirmed",
    )
    HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Draft event",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
        status="draft",
    )
    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}?status=confirmed")
    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    assert results[0]["id"] == str(matching.id)


def test_event_draft_list_filter_by_customer(authenticated_client) -> None:
    user = authenticated_client.test_user
    start_at, end_at = _period()
    customer_a = _customer("Customer A")
    customer_b = _customer("Customer B")
    matching = HahitantsoaEventDraft.objects.create(
        customer=customer_a,
        event_name="Event A",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    HahitantsoaEventDraft.objects.create(
        customer=customer_b,
        event_name="Event B",
        start_at=start_at,
        end_at=end_at,
        created_by=user,
    )
    response = authenticated_client.get(f"{EVENT_DRAFT_LIST_URL}?customer={str(customer_a.id)}")
    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    assert results[0]["id"] == str(matching.id)


@pytest.mark.parametrize(
    ("field", "value"),
    [("rental_type", "logistics"), ("required_deposit_amount", "1.00")],
)
def test_signed_draft_rejects_direct_commercial_patch(authenticated_client, field, value):
    start_at, end_at = _period()
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Contrat signé",
        start_at=start_at,
        end_at=end_at,
        created_by=authenticated_client.test_user,
        contract_signed_at=timezone.now(),
        contract_signed_by=authenticated_client.test_user,
    )
    initial_value = getattr(draft, field)
    response = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.pk}/",
        data={field: value},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert "conditions signées" in str(response.json()[field])
    assert "avenant" in str(response.json()[field])
    draft.refresh_from_db()
    assert getattr(draft, field) == initial_value


def test_signed_draft_saving_same_guest_count_keeps_historical_amounts(authenticated_client):
    start_at, end_at = _period()
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Contrat signé à un tarif historique",
        start_at=start_at,
        end_at=end_at,
        guest_count=50,
        space_rental_amount=1_234_567,
        total_amount=1_234_567,
        created_by=authenticated_client.test_user,
        contract_signed_at=timezone.now(),
        contract_signed_by=authenticated_client.test_user,
    )
    response = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.pk}/",
        data={"guest_count": draft.guest_count},
        content_type="application/json",
    )

    assert response.status_code == 200
    draft.refresh_from_db()
    assert draft.space_rental_amount == 1_234_567
    assert draft.total_amount == 1_234_567


def test_unsigned_draft_rejects_arbitrary_deposit_and_recalculates_on_rental_type_change(
    authenticated_client,
):
    start_at, end_at = _period()
    draft = HahitantsoaEventDraft.objects.create(
        customer=_customer(),
        event_name="Brouillon bare vers logistics",
        start_at=start_at,
        end_at=end_at,
        rental_type="bare",
        required_deposit_amount=1_000_000,
        created_by=authenticated_client.test_user,
    )
    bad = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.pk}/",
        data={"required_deposit_amount": "1.00"},
        content_type="application/json",
    )
    assert bad.status_code == 400
    assert "required_deposit_amount" in bad.json()

    to_logistics = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.pk}/",
        data={"rental_type": "logistics"},
        content_type="application/json",
    )
    assert to_logistics.status_code == 200
    assert to_logistics.json()["required_deposit_amount"] == "1500000.00"

    to_bare = authenticated_client.patch(
        f"{EVENT_DRAFT_LIST_URL}{draft.pk}/",
        data={"rental_type": "bare"},
        content_type="application/json",
    )
    assert to_bare.status_code == 200
    assert to_bare.json()["required_deposit_amount"] == "1000000.00"


def test_unsigned_draft_create_rejects_arbitrary_deposit_amount(authenticated_client):
    start_at, end_at = _period()
    response = authenticated_client.post(
        EVENT_DRAFT_LIST_URL,
        data={
            "customer_id": str(_customer().id),
            "event_name": "Dépôt arbitraire interdit",
            "event_type": "other",
            "rental_type": "bare",
            "required_deposit_amount": "1.00",
            "start_at": start_at.isoformat(),
            "end_at": end_at.isoformat(),
            "guest_count": 50,
            "lines": [],
        },
        content_type="application/json",
    )
    assert response.status_code == 400
    assert "required_deposit_amount" in response.json()
