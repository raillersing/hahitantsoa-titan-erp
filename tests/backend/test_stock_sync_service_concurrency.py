"""Exercise both real confirmation services against one shared stock row."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from time import monotonic, sleep

import pytest
from django.db import connection, connections, transaction
from django.utils import timezone
from test_hahitantsoa_confirmation import _create_confirmation_truth
from test_reservations_confirmation import (
    _confirmed_deposit_payment,
    _generated_contract_document,
)

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.documents.models import DocumentInstance
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.hahitantsoa.services import cancel_hahitantsoa_event, confirm_hahitantsoa_event_draft
from apps.inventory.models import InventoryAvailability, InventoryItem, InventoryStockMovement
from apps.inventory.stock_selectors import inventory_stock_summaries
from apps.payments.models import Payment
from apps.reservations.confirmation import (
    ReservationConfirmationPreflightError,
    cancel_confirmed_reservation_draft,
    confirm_reservation_draft,
    mark_reservation_draft_contract_signed,
    mark_reservation_draft_required_deposit_received,
)
from apps.reservations.models import ReservationDraft, ReservationDraftLine


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("second_quantity", "accepted_count"), [(300, 2), (301, 1)])
@pytest.mark.parametrize("event_first", [False, True])
def test_real_confirmation_services_share_capacity(
    settings, django_user_model, second_quantity, accepted_count, event_first
):
    assert connection.vendor == "postgresql"
    settings.INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED = True
    actor = django_user_model.objects.create_user(username="shared-stock-operator", is_staff=True)
    item = InventoryItem.objects.create(
        name="Shared stock", kind="article", reported_inventory_quantity=500
    )
    start = timezone.now() + timedelta(days=1)
    end = start + timedelta(hours=4)
    common = {"start_at": start, "end_at": end, "created_by": actor}
    titan = ReservationDraft.objects.create(
        customer=Customer.objects.create(display_name="Synthetic Titan"), **common
    )
    event = HahitantsoaEventDraft.objects.create(
        customer=Customer.objects.create(display_name="Synthetic event"),
        event_name="Synthetic event",
        rental_type="logistics",
        **common,
    )
    titan_quantity, event_quantity = (
        (second_quantity, 200) if event_first else (200, second_quantity)
    )
    ReservationDraftLine.objects.create(
        reservation_draft=titan, inventory_item=item, quantity=titan_quantity
    )
    HahitantsoaEventDraftLine.objects.create(
        event_draft=event, inventory_item=item, quantity=event_quantity
    )

    _generated_contract_document(reservation_draft=titan)
    mark_reservation_draft_contract_signed(reservation_draft=titan, actor=actor)
    _confirmed_deposit_payment(reservation_draft=titan, actor=actor)
    mark_reservation_draft_required_deposit_received(reservation_draft=titan, actor=actor)
    _create_confirmation_truth(event_draft=event, actor=actor, mark_prerequisites=True)
    titan.refresh_from_db()
    event.refresh_from_db()
    release_first = Event()
    first_holds_stock = Event()
    second_started = Event()
    pids = {}

    def confirm(service, draft_argument, draft, *, first):
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '15s'")
                    cursor.execute("SET LOCAL statement_timeout = '20s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    (pid,) = cursor.fetchone()
                pids[first] = pid
                if not first:
                    second_started.set()
                service(actor=actor, **{draft_argument: draft})
                if first:
                    first_holds_stock.set()
                    assert release_first.wait(timeout=12)
            return True
        except ReservationConfirmationPreflightError as error:
            assert error.blockers == ("active_availability_conflict",)
            return False
        finally:
            connections.close_all()

    cases = [
        (titan, titan_quantity, "reservation_draft", "reservation.confirmed"),
        (
            event,
            event_quantity,
            "hahitantsoa_event_draft",
            "hahitantsoa.event_draft.confirmed",
        ),
    ]
    initial_docs = {
        field: DocumentInstance.objects.filter(**{field: draft}).count()
        for draft, _, field, _ in cases
    }
    initial_payments = {
        field: list(Payment.objects.filter(**{field: draft}).order_by("pk").values())
        for draft, _, field, _ in cases
    }
    calls = [
        (confirm_reservation_draft, "reservation_draft", titan),
        (confirm_hahitantsoa_event_draft, "event_draft", event),
    ]
    order = (1, 0) if event_first else (0, 1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first_task = pool.submit(confirm, *calls[order[0]], first=True)
        try:
            assert first_holds_stock.wait(timeout=12), "First service did not reach pre-commit"
            second_task = pool.submit(confirm, *calls[order[1]], first=False)
            assert second_started.wait(timeout=3)
            assert pids[True] != pids[False]
            deadline = monotonic() + 5
            with connection.cursor() as cursor:
                while True:
                    cursor.execute("SELECT pg_blocking_pids(%s)", [pids[False]])
                    (blockers,) = cursor.fetchone()
                    if pids[True] in blockers:
                        break
                    assert monotonic() < deadline, "Second service did not wait for the first"
                    sleep(0.02)
        finally:
            release_first.set()
        outcomes = {
            order[0]: first_task.result(timeout=25),
            order[1]: second_task.result(timeout=25),
        }

    assert outcomes[order[0]] is True
    assert sum(outcomes.values()) == accepted_count
    committed = 0
    for index, (draft, quantity, field, action) in enumerate(cases):
        accepted = outcomes[index]
        draft.refresh_from_db()
        assert draft.status == ("confirmed" if accepted else "draft")
        assert draft.confirmed_by_id == (actor.pk if accepted else None)
        assert (draft.confirmed_at is not None) is accepted
        blocks = InventoryAvailability.objects.filter(inventory_item=item, **{field: draft})
        assert blocks.count() == int(accepted)
        assert blocks.filter(is_deleted=False, status="reserved").count() == int(accepted)
        assert AuditEvent.objects.filter(action=action, target_id=str(draft.pk)).count() == int(
            accepted
        )
        assert (
            list(Payment.objects.filter(**{field: draft}).order_by("pk").values())
            == initial_payments[field]
        )
        if accepted:
            committed += quantity
        else:
            assert DocumentInstance.objects.filter(**{field: draft}).count() == initial_docs[field]
    assert committed <= 500
    assert not InventoryStockMovement.objects.filter(inventory_item=item).exists()
    summary = inventory_stock_summaries([item], start_at=start, end_at=end)[item.pk]
    assert summary["available_stock"] == 500 - committed
    assert summary["reserved_stock"] == committed
    active_blocks = InventoryAvailability.objects.filter(inventory_item=item, is_deleted=False)
    committed_blocks = list(active_blocks.order_by("pk").values())
    assert len(committed_blocks) == accepted_count
    settings.INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED = False
    legacy = inventory_stock_summaries([item], start_at=start, end_at=end)[item.pk]
    assert legacy["available_stock"] == 0
    assert list(active_blocks.order_by("pk").values()) == committed_blocks

    settings.INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED = True
    if event_first:
        cancel_hahitantsoa_event(
            event_draft=event, actor=actor, reason="Synthetic cancellation for stock qualification"
        )
    else:
        result = cancel_confirmed_reservation_draft(reservation_draft=titan, actor=actor)
        assert result.released_block_count == 1

    cancelled = cases[order[0]][0]
    cancelled.refresh_from_db()
    assert cancelled.status == "cancelled"
    assert cancelled.cancelled_by_id == actor.pk
    released = inventory_stock_summaries([item], start_at=start, end_at=end)[item.pk]
    assert released["available_stock"] == 700 - committed
    assert released["reserved_stock"] == committed - 200
    assert not InventoryStockMovement.objects.filter(inventory_item=item).exists()
    for draft, _, field, _ in cases:
        assert (
            list(Payment.objects.filter(**{field: draft}).order_by("pk").values())
            == initial_payments[field]
        )
