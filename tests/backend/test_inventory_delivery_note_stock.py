from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from django.db import close_old_connections, connection, transaction
from django.utils import timezone
from document_gate_fixtures import prepare_paid_dossier

from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.inventory.models import (
    InventoryAvailability,
    InventoryItem,
    InventoryStockMovement,
    InventoryStockMovementType,
)
from apps.inventory.services import InventoryStockMovementError, issue_delivery_note_stock
from apps.inventory.stock_selectors import inventory_stock_summaries
from apps.reservations.confirmation import cancel_confirmed_reservation_draft
from apps.reservations.models import ReservationDraft, ReservationDraftLine

pytestmark = pytest.mark.django_db


def _actor(django_user_model):
    return django_user_model.objects.create_user(
        username="delivery-stock-actor", password="test", is_staff=True
    )


def _document(*, actor, draft=None, event=None):
    owner = draft or event
    prepare_paid_dossier(owner, actor=actor, invoice=True)
    return DocumentInstance.objects.create(
        reservation_draft=draft,
        hahitantsoa_event_draft=event,
        customer=owner.customer,
        template_key=("titan.delivery_note.v1" if draft else "hahitantsoa.delivery_note.v1"),
        template_version="v1",
        template_label="Bon de livraison",
        business_scope=("titan" if draft else "hahitantsoa"),
        document_type="delivery_note",
        template_status="validated_source_template",
        template_source_kind="source_backed",
        template_source_reference="test",
        template_path="test.html",
        template_preview_path="test.pdf",
        reservation_public_reference=owner.public_reference,
        reservation_status=owner.status,
        customer_display_name=owner.customer.display_name,
        status=DocumentInstanceStatus.GENERATED,
        storage_path="test/delivery-note.html",
        content_checksum="a" * 64,
        generated_content_size_bytes=1,
        pdf_generated_at=timezone.now(),
        pdf_storage_path="test/delivery-note.pdf",
        pdf_content_checksum="b" * 64,
    )


def test_issue_delivery_note_stock_is_idempotent_for_titan(django_user_model):
    actor = _actor(django_user_model)
    customer = Customer.objects.create(display_name="Titan customer")
    start = timezone.now().replace(microsecond=0)
    draft = ReservationDraft.objects.create(
        customer=customer, start_at=start, end_at=start + timedelta(hours=2)
    )
    item = InventoryItem.objects.create(
        name="Chair", kind="material", reported_inventory_quantity=5
    )
    ReservationDraftLine.objects.create(reservation_draft=draft, inventory_item=item, quantity=2)
    document = _document(actor=actor, draft=draft)

    first = issue_delivery_note_stock(document_instance=document, actor=actor)
    second = issue_delivery_note_stock(document_instance=document, actor=actor)

    assert len(first) == len(second) == 1
    assert InventoryStockMovement.objects.filter(document_instance=document).count() == 1
    assert InventoryStockMovement.objects.get(document_instance=document).quantity == 2


def test_issue_delivery_note_stock_supports_hahitantsoa_without_reservation_link(
    django_user_model,
):
    actor = _actor(django_user_model)
    customer = Customer.objects.create(display_name="Hahitantsoa customer")
    start = timezone.now().replace(microsecond=0)
    event = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name="Event",
        start_at=start,
        end_at=start + timedelta(hours=2),
    )
    item = InventoryItem.objects.create(name="Table", kind="article", reported_inventory_quantity=4)
    HahitantsoaEventDraftLine.objects.create(event_draft=event, inventory_item=item, quantity=1)
    document = _document(actor=actor, event=event)

    issue_delivery_note_stock(document_instance=document, actor=actor)

    movement = InventoryStockMovement.objects.get(document_instance=document)
    assert movement.reservation_draft_id is None
    assert movement.movement_type == InventoryStockMovementType.OUTBOUND_DELIVERY


def test_issue_delivery_note_stock_rolls_back_when_stock_is_insufficient(django_user_model):
    actor = _actor(django_user_model)
    customer = Customer.objects.create(display_name="Stock customer")
    start = timezone.now().replace(microsecond=0)
    draft = ReservationDraft.objects.create(
        customer=customer, start_at=start, end_at=start + timedelta(hours=2)
    )
    item = InventoryItem.objects.create(
        name="Limited chair", kind="material", reported_inventory_quantity=1
    )
    ReservationDraftLine.objects.create(reservation_draft=draft, inventory_item=item, quantity=2)
    document = _document(actor=actor, draft=draft)

    with pytest.raises(InventoryStockMovementError) as error:
        issue_delivery_note_stock(document_instance=document, actor=actor)

    assert error.value.code == "insufficient_stock_for_dispatch"
    assert InventoryStockMovement.objects.filter(document_instance=document).count() == 0


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("cancel_first", [True, False], ids=["cancel-first", "dispatch-first"])
def test_titan_cancellation_serializes_with_delivery_note_stock(django_user_model, cancel_first):
    if connection.vendor != "postgresql":
        pytest.skip("Requires real PostgreSQL row locks")
    actor = _actor(django_user_model)
    customer = Customer.objects.create(display_name="Concurrent delivery customer")
    start = timezone.now() + timedelta(days=1)
    draft = ReservationDraft.objects.create(
        customer=customer, start_at=start, end_at=start + timedelta(hours=2)
    )
    item = InventoryItem.objects.create(
        name="Concurrent delivery stock", kind="article", reported_inventory_quantity=500
    )
    ReservationDraftLine.objects.create(reservation_draft=draft, inventory_item=item, quantity=200)
    document = _document(actor=actor, draft=draft)
    block = InventoryAvailability.objects.create(
        inventory_item=item,
        reservation_draft=draft,
        start_at=draft.start_at,
        end_at=draft.end_at,
        status="reserved",
    )
    locked = Event()
    competing = Event()

    def cancel():
        return cancel_confirmed_reservation_draft(reservation_draft=draft, actor=actor)

    def dispatch():
        try:
            return len(issue_delivery_note_stock(document_instance=document, actor=actor))
        except InventoryStockMovementError as error:
            assert error.code == "document_requires_confirmed_reservation"
            return 0

    def first(action):
        close_old_connections()
        try:
            with transaction.atomic():
                ReservationDraft.objects.select_for_update().get(pk=draft.pk)
                locked.set()
                assert competing.wait(timeout=15)
                return action()
        finally:
            connection.close()

    def second(action):
        close_old_connections()
        try:
            assert locked.wait(timeout=15)
            competing.set()
            return action()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        if cancel_first:
            cancelled = executor.submit(first, cancel)
            delivered = executor.submit(second, dispatch)
        else:
            delivered = executor.submit(first, dispatch)
            cancelled = executor.submit(second, cancel)
        assert cancelled.result(timeout=30).released_block_count == 1
        assert delivered.result(timeout=30) == (0 if cancel_first else 1)

    block.refresh_from_db()
    draft.refresh_from_db()
    assert block.is_deleted
    assert draft.status == "cancelled"
    expected_out = 0 if cancel_first else 200
    stock = inventory_stock_summaries(
        [item], start_at=start, end_at=draft.end_at, quantitative=True
    )
    assert stock[item.pk]["out_stock"] == expected_out
    assert stock[item.pk]["available_stock"] == 500 - expected_out
    assert list(
        InventoryStockMovement.objects.filter(document_instance=document).values_list(
            "quantity", flat=True
        )
    ) == ([] if cancel_first else [200])
