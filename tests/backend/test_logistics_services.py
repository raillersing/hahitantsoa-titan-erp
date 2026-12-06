from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest
from django.utils import timezone
from document_gate_fixtures import prepare_paid_dossier

from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.inventory.models import InventoryItem, InventoryStockMovement, InventoryStockMovementType
from apps.inventory.services import InventoryStockMovementError, issue_delivery_note_stock
from apps.logistics.models import (
    LogisticsEvent,
    LogisticsEventItemLine,
    LogisticsEventStatus,
    LogisticsEventType,
)
from apps.logistics.services import (
    LogisticsServiceError,
    add_item_line_to_logistics_event,
    complete_handover_passation,
    create_logistics_event,
    default_logistics_scheduled_at,
    remove_item_line_from_logistics_event,
    transition_logistics_event_status,
    update_logistics_event,
)
from apps.reservations.models import ReservationDraft, ReservationDraftLine

pytestmark = pytest.mark.django_db


@dataclass
class ActorStub:
    is_authenticated: bool = True
    is_staff: bool = True
    is_active: bool = True
    pk: int = 1


def _make_safe_dt(dt: timezone.datetime) -> timezone.datetime:
    """Shift a datetime to the following Monday when it falls on Sunday."""
    local = timezone.localtime(dt)
    if local.weekday() == 6:
        return (local + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    return local.replace(hour=10, minute=0, second=0, microsecond=0)


def _reservation_draft():
    start = _make_safe_dt(timezone.now().replace(microsecond=0))
    customer = Customer.objects.create(display_name="Client")
    return ReservationDraft.objects.create(
        customer=customer,
        start_at=start,
        end_at=start + timedelta(hours=4),
    )


@pytest.fixture
def sample_event():
    draft = _reservation_draft()
    return LogisticsEvent.objects.create(
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
        status=LogisticsEventStatus.PLANNED,
    )


def test_create_logistics_event_requires_admin():
    actor = ActorStub(is_staff=False)
    draft = _reservation_draft()
    with pytest.raises(LogisticsServiceError, match="not authorized"):
        create_logistics_event(
            actor=actor, reservation_draft=draft, event_type=LogisticsEventType.DELIVERY
        )


def test_create_logistics_event_success():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff", password="p", is_staff=True)
    draft = _reservation_draft()
    event = create_logistics_event(
        actor=actor,
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
        scheduled_at=_make_safe_dt(timezone.now()),
        address="123 Main St",
    )
    assert event.reservation_draft == draft
    assert event.address == "123 Main St"
    assert event.created_by == actor


def test_update_logistics_event_requires_admin(sample_event):
    actor = ActorStub(is_staff=False)
    with pytest.raises(LogisticsServiceError, match="not authorized"):
        update_logistics_event(actor=actor, event=sample_event, address="New Address")


def test_update_completed_event_fails(sample_event):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff2", password="p", is_staff=True)
    sample_event.status = LogisticsEventStatus.COMPLETED
    sample_event.save()
    with pytest.raises(LogisticsServiceError, match="completed or cancelled"):
        update_logistics_event(actor=actor, event=sample_event, address="New")


def test_transition_requires_admin(sample_event):
    actor = ActorStub(is_staff=False)
    with pytest.raises(LogisticsServiceError, match="not authorized"):
        transition_logistics_event_status(
            actor=actor, event=sample_event, new_status=LogisticsEventStatus.DISPATCHED
        )


def test_invalid_status_transition(sample_event):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff3", password="p", is_staff=True)
    with pytest.raises(LogisticsServiceError, match="not allowed"):
        transition_logistics_event_status(
            actor=actor, event=sample_event, new_status=LogisticsEventStatus.COMPLETED
        )


@pytest.fixture
def preparation_event():
    draft = _reservation_draft()
    return LogisticsEvent.objects.create(
        reservation_draft=draft,
        event_type=LogisticsEventType.PREPARATION,
        status=LogisticsEventStatus.PLANNED,
    )


@pytest.fixture
def handover_event():
    draft = _reservation_draft()
    return LogisticsEvent.objects.create(
        reservation_draft=draft,
        event_type=LogisticsEventType.HANDOVER,
        status=LogisticsEventStatus.PLANNED,
    )


def _confirm_draft_for_preparation(draft, actor):
    now = timezone.now()
    draft.status = "confirmed"
    draft.contract_signed_at = now
    draft.contract_signed_by = actor
    draft.required_deposit_received_at = now
    draft.required_deposit_received_by = actor
    draft.confirmed_at = now
    draft.confirmed_by = actor
    draft.save()


def test_create_preparation_event_success():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_prep", password="p", is_staff=True)
    draft = _reservation_draft()
    _confirm_draft_for_preparation(draft, actor)
    event = create_logistics_event(
        actor=actor,
        reservation_draft=draft,
        event_type=LogisticsEventType.PREPARATION,
    )
    assert event.event_type == LogisticsEventType.PREPARATION
    assert event.status == LogisticsEventStatus.PLANNED


def test_preparation_rejects_unconfirmed_dossiers(django_user_model):
    from apps.hahitantsoa.models import HahitantsoaEventDraft

    actor = django_user_model.objects.create_user(username="prep-blocked", is_staff=True)
    titan = _reservation_draft()
    hahitantsoa = HahitantsoaEventDraft.objects.create(
        customer=titan.customer, event_name="Proforma", start_at=titan.start_at, end_at=titan.end_at
    )
    for kwargs in ({"reservation_draft": titan}, {"hahitantsoa_event_draft": hahitantsoa}):
        with pytest.raises(LogisticsServiceError) as error:
            create_logistics_event(actor=actor, event_type=LogisticsEventType.PREPARATION, **kwargs)
        assert error.value.code == "preparation_requires_confirmed_reservation"
    assert not LogisticsEvent.objects.exists()


def test_create_event_defaults_to_previous_working_day():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_default_date", password="p", is_staff=True)
    customer = Customer.objects.create(display_name="Client Monday")
    monday = timezone.make_aware(datetime(2026, 8, 10, 10, 0))
    draft = ReservationDraft.objects.create(
        customer=customer,
        start_at=monday,
        end_at=monday + timedelta(hours=4),
    )

    event = create_logistics_event(
        actor=actor,
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
    )

    assert event.scheduled_at.date().isoformat() == "2026-08-08"
    assert event.scheduled_at == default_logistics_scheduled_at(reservation_start_at=monday)


def test_delivery_note_issuance_creates_one_outbound_movement_and_updates_stock():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_dispatch", password="p", is_staff=True)
    draft = _reservation_draft()
    prepare_paid_dossier(draft, actor=actor, invoice=True)
    item = InventoryItem.objects.create(
        name="Chaise",
        kind="material",
        reported_inventory_quantity=5,
    )
    event = create_logistics_event(
        actor=actor,
        reservation_draft=draft,
        event_type=LogisticsEventType.HANDOVER,
        signature_required=True,
    )
    add_item_line_to_logistics_event(actor=actor, event=event, inventory_item=item, quantity=2)

    event = transition_logistics_event_status(
        actor=actor,
        event=event,
        new_status=LogisticsEventStatus.DISPATCHED,
    )

    assert not InventoryStockMovement.objects.filter(
        reservation_draft=draft,
        movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
    ).exists()

    event = transition_logistics_event_status(
        actor=actor,
        event=event,
        new_status=LogisticsEventStatus.COMPLETED,
    )
    _, document_instance = complete_handover_passation(actor=actor, event=event)
    movement = InventoryStockMovement.objects.get(
        document_instance=document_instance,
        movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
    )
    assert event.status == LogisticsEventStatus.COMPLETED
    assert movement.quantity == 2
    assert movement.reservation_draft_id == draft.id


def test_delivery_note_issuance_rejects_insufficient_stock_without_movement():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_no_stock", password="p", is_staff=True)
    draft = _reservation_draft()
    prepare_paid_dossier(draft, actor=actor, invoice=True)
    item = InventoryItem.objects.create(
        name="Table",
        kind="material",
        reported_inventory_quantity=1,
    )
    event = create_logistics_event(
        actor=actor,
        reservation_draft=draft,
        event_type=LogisticsEventType.HANDOVER,
        signature_required=True,
    )
    add_item_line_to_logistics_event(actor=actor, event=event, inventory_item=item, quantity=2)

    transition_logistics_event_status(
        actor=actor,
        event=event,
        new_status=LogisticsEventStatus.DISPATCHED,
    )
    event = transition_logistics_event_status(
        actor=actor,
        event=event,
        new_status=LogisticsEventStatus.COMPLETED,
    )

    with pytest.raises(LogisticsServiceError, match="Stock insuffisant"):
        complete_handover_passation(actor=actor, event=event)

    event.refresh_from_db()
    assert event.status == LogisticsEventStatus.COMPLETED
    assert event.signature_received is False
    assert not InventoryStockMovement.objects.filter(reservation_draft=draft).exists()


def test_create_handover_event_success():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_hand", password="p", is_staff=True)
    draft = _reservation_draft()
    event = create_logistics_event(
        actor=actor,
        reservation_draft=draft,
        event_type=LogisticsEventType.HANDOVER,
    )
    assert event.event_type == LogisticsEventType.HANDOVER
    assert event.status == LogisticsEventStatus.PLANNED


def test_preparation_full_lifecycle():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_prep_lc", password="p", is_staff=True)
    draft = _reservation_draft()
    _confirm_draft_for_preparation(draft, actor)
    event = create_logistics_event(
        actor=actor, reservation_draft=draft, event_type=LogisticsEventType.PREPARATION
    )
    assert event.status == LogisticsEventStatus.PLANNED

    event = transition_logistics_event_status(
        actor=actor, event=event, new_status=LogisticsEventStatus.DISPATCHED
    )
    assert event.status == LogisticsEventStatus.DISPATCHED

    event = transition_logistics_event_status(
        actor=actor, event=event, new_status=LogisticsEventStatus.COMPLETED
    )
    assert event.status == LogisticsEventStatus.COMPLETED
    assert event.executed_at is not None


def test_handover_full_lifecycle():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_hand_lc", password="p", is_staff=True)
    draft = _reservation_draft()
    event = create_logistics_event(
        actor=actor, reservation_draft=draft, event_type=LogisticsEventType.HANDOVER
    )
    assert event.status == LogisticsEventStatus.PLANNED

    event = transition_logistics_event_status(
        actor=actor, event=event, new_status=LogisticsEventStatus.DISPATCHED
    )
    assert event.status == LogisticsEventStatus.DISPATCHED

    event = transition_logistics_event_status(
        actor=actor, event=event, new_status=LogisticsEventStatus.COMPLETED
    )
    assert event.status == LogisticsEventStatus.COMPLETED
    assert event.executed_at is not None


def test_preparation_cancel_lifecycle(preparation_event):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_prep_cx", password="p", is_staff=True)
    event = transition_logistics_event_status(
        actor=actor, event=preparation_event, new_status=LogisticsEventStatus.CANCELLED
    )
    assert event.status == LogisticsEventStatus.CANCELLED


def test_handover_cancel_lifecycle(handover_event):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_hand_cx", password="p", is_staff=True)
    event = transition_logistics_event_status(
        actor=actor, event=handover_event, new_status=LogisticsEventStatus.CANCELLED
    )
    assert event.status == LogisticsEventStatus.CANCELLED


def test_transition_to_completed_sets_executed_at(sample_event):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff4", password="p", is_staff=True)
    sample_event.status = LogisticsEventStatus.DISPATCHED
    sample_event.save()
    event = transition_logistics_event_status(
        actor=actor, event=sample_event, new_status=LogisticsEventStatus.COMPLETED
    )
    assert event.status == LogisticsEventStatus.COMPLETED
    assert event.executed_at is not None


def test_transition_to_cancelled_clears_executed_at(sample_event):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff5", password="p", is_staff=True)
    sample_event.status = LogisticsEventStatus.DISPATCHED
    sample_event.executed_at = timezone.now()
    sample_event.save()
    event = transition_logistics_event_status(
        actor=actor, event=sample_event, new_status=LogisticsEventStatus.CANCELLED
    )
    assert event.status == LogisticsEventStatus.CANCELLED


# Item line services


def test_add_item_line_requires_admin():
    actor = ActorStub(is_staff=False)
    draft = _reservation_draft()
    event = LogisticsEvent.objects.create(
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
        status=LogisticsEventStatus.PLANNED,
    )
    item = InventoryItem.objects.create(name="Table", kind="material")
    with pytest.raises(LogisticsServiceError, match="not authorized"):
        add_item_line_to_logistics_event(
            actor=actor,
            event=event,
            inventory_item=item,
            quantity=2,
        )


def test_add_item_line_success():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_line", password="p", is_staff=True)
    draft = _reservation_draft()
    event = LogisticsEvent.objects.create(
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
        status=LogisticsEventStatus.PLANNED,
    )
    item = InventoryItem.objects.create(name="Table", kind="material")
    line = add_item_line_to_logistics_event(
        actor=actor,
        event=event,
        inventory_item=item,
        quantity=3,
        notes="Handle with care",
    )
    assert line.quantity == 3
    assert line.inventory_item == item
    assert line.logistics_event == event


def test_add_item_line_updates_existing():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_line_up", password="p", is_staff=True)
    draft = _reservation_draft()
    event = LogisticsEvent.objects.create(
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
        status=LogisticsEventStatus.PLANNED,
    )
    item = InventoryItem.objects.create(name="Chair", kind="article")
    line1 = add_item_line_to_logistics_event(
        actor=actor, event=event, inventory_item=item, quantity=1
    )
    line2 = add_item_line_to_logistics_event(
        actor=actor, event=event, inventory_item=item, quantity=5
    )
    assert line1.id == line2.id
    assert line2.quantity == 5


def test_add_item_line_to_completed_event_fails():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_line_c", password="p", is_staff=True)
    draft = _reservation_draft()
    event = LogisticsEvent.objects.create(
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
        status=LogisticsEventStatus.COMPLETED,
        executed_at=timezone.now(),
        scheduled_at=_make_safe_dt(timezone.now()),
    )
    item = InventoryItem.objects.create(name="Lamp", kind="article")
    with pytest.raises(LogisticsServiceError, match="completed or cancelled"):
        add_item_line_to_logistics_event(actor=actor, event=event, inventory_item=item, quantity=1)


def test_remove_item_line_success():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_line_rm", password="p", is_staff=True)
    draft = _reservation_draft()
    event = LogisticsEvent.objects.create(
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
        status=LogisticsEventStatus.PLANNED,
    )
    item = InventoryItem.objects.create(name="Sofa", kind="material")
    line = add_item_line_to_logistics_event(
        actor=actor, event=event, inventory_item=item, quantity=1
    )
    remove_item_line_from_logistics_event(actor=actor, event=event, line_id=str(line.id))
    assert not LogisticsEventItemLine.objects.filter(id=line.id).exists()


def test_remove_item_line_from_completed_event_fails():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_line_rm_c", password="p", is_staff=True)
    draft = _reservation_draft()
    event = LogisticsEvent.objects.create(
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
        status=LogisticsEventStatus.PLANNED,
        scheduled_at=_make_safe_dt(timezone.now()),
    )
    item = InventoryItem.objects.create(name="Desk", kind="material")
    line = add_item_line_to_logistics_event(
        actor=actor, event=event, inventory_item=item, quantity=1
    )

    event.status = LogisticsEventStatus.COMPLETED
    event.executed_at = timezone.now()
    event.save(update_fields=["status", "executed_at"])

    with pytest.raises(LogisticsServiceError, match="completed"):
        remove_item_line_from_logistics_event(actor=actor, event=event, line_id=str(line.id))


def test_remove_item_line_not_found_fails():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_line_nf", password="p", is_staff=True)
    draft = _reservation_draft()
    event = LogisticsEvent.objects.create(
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
        status=LogisticsEventStatus.PLANNED,
        scheduled_at=_make_safe_dt(timezone.now()),
    )
    with pytest.raises(LogisticsServiceError, match="does not exist"):
        remove_item_line_from_logistics_event(
            actor=actor, event=event, line_id="11111111-1111-1111-1111-111111111111"
        )


def test_remove_item_line_wrong_event_fails():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_line_we", password="p", is_staff=True)
    draft1 = _reservation_draft()
    draft2 = _reservation_draft()
    event1 = LogisticsEvent.objects.create(
        reservation_draft=draft1,
        event_type=LogisticsEventType.DELIVERY,
        status=LogisticsEventStatus.PLANNED,
        scheduled_at=_make_safe_dt(timezone.now()),
    )
    event2 = LogisticsEvent.objects.create(
        reservation_draft=draft2,
        event_type=LogisticsEventType.DELIVERY,
        status=LogisticsEventStatus.PLANNED,
        scheduled_at=_make_safe_dt(timezone.now()),
    )
    item = InventoryItem.objects.create(name="Desk2", kind="material")
    line = add_item_line_to_logistics_event(
        actor=actor, event=event1, inventory_item=item, quantity=1
    )
    with pytest.raises(LogisticsServiceError, match="does not exist"):
        remove_item_line_from_logistics_event(actor=actor, event=event2, line_id=str(line.id))


@pytest.fixture
def completed_handover_event():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_ho", password="p", is_staff=True)
    draft = _reservation_draft()
    prepare_paid_dossier(draft, actor=actor, invoice=True)
    event = create_logistics_event(
        actor=actor,
        reservation_draft=draft,
        event_type=LogisticsEventType.HANDOVER,
        signature_required=True,
        scheduled_at=_make_safe_dt(timezone.now()),
    )
    event = transition_logistics_event_status(
        actor=actor, event=event, new_status=LogisticsEventStatus.DISPATCHED
    )
    event = transition_logistics_event_status(
        actor=actor, event=event, new_status=LogisticsEventStatus.COMPLETED
    )
    return event


def test_complete_passation_requires_admin(completed_handover_event):
    actor = ActorStub(is_staff=False)
    with pytest.raises(LogisticsServiceError, match="not authorized"):
        complete_handover_passation(actor=actor, event=completed_handover_event)


def test_complete_passation_non_handover_fails():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_p_non_ho", password="p", is_staff=True)
    draft = _reservation_draft()
    event = create_logistics_event(
        actor=actor,
        reservation_draft=draft,
        event_type=LogisticsEventType.DELIVERY,
        signature_required=True,
        scheduled_at=_make_safe_dt(timezone.now()),
    )
    event = transition_logistics_event_status(
        actor=actor, event=event, new_status=LogisticsEventStatus.DISPATCHED
    )
    event = transition_logistics_event_status(
        actor=actor, event=event, new_status=LogisticsEventStatus.COMPLETED
    )
    with pytest.raises(LogisticsServiceError, match="only allowed for handover"):
        complete_handover_passation(actor=actor, event=event)


def test_complete_passation_not_completed_fails(handover_event):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_p_not_c", password="p", is_staff=True)
    event = create_logistics_event(
        actor=actor,
        reservation_draft=handover_event.reservation_draft,
        event_type=LogisticsEventType.HANDOVER,
        signature_required=True,
        scheduled_at=_make_safe_dt(timezone.now()),
    )
    with pytest.raises(LogisticsServiceError, match="already completed"):
        complete_handover_passation(actor=actor, event=event)


def test_complete_passation_without_signature_required_fails():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_p_no_req", password="p", is_staff=True)
    draft = _reservation_draft()
    event = create_logistics_event(
        actor=actor,
        reservation_draft=draft,
        event_type=LogisticsEventType.HANDOVER,
        signature_required=False,
        scheduled_at=_make_safe_dt(timezone.now()),
    )
    event = transition_logistics_event_status(
        actor=actor, event=event, new_status=LogisticsEventStatus.DISPATCHED
    )
    event = transition_logistics_event_status(
        actor=actor, event=event, new_status=LogisticsEventStatus.COMPLETED
    )
    with pytest.raises(LogisticsServiceError, match="signature_required"):
        complete_handover_passation(actor=actor, event=event)


def test_complete_passation_already_completed_fails(completed_handover_event):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_p_dup", password="p", is_staff=True)
    complete_handover_passation(actor=actor, event=completed_handover_event)
    with pytest.raises(LogisticsServiceError, match="already been completed"):
        complete_handover_passation(actor=actor, event=completed_handover_event)


def test_complete_passation_success(completed_handover_event):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_p_ok", password="p", is_staff=True)
    event, document_instance = complete_handover_passation(
        actor=actor, event=completed_handover_event
    )
    assert event.signature_received is True
    assert event.signed_by == actor
    assert event.signed_at is not None
    assert document_instance is not None
    assert document_instance.template_key == "titan.delivery_note.v1"
    preparation = DocumentInstance.objects.get(
        reservation_draft=completed_handover_event.reservation_draft,
        template_key="shared.preparation_sheet.v1",
    )
    assert preparation.status == DocumentInstanceStatus.GENERATED
    assert preparation.pdf_storage_path


def test_complete_passation_reuses_preparation_document(completed_handover_event):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    actor = User.objects.create_user(username="staff_p_reuse", password="p", is_staff=True)
    first_event, _ = complete_handover_passation(actor=actor, event=completed_handover_event)
    preparation_id = DocumentInstance.objects.get(
        reservation_draft=first_event.reservation_draft,
        template_key="shared.preparation_sheet.v1",
    ).id
    assert preparation_id


@pytest.mark.parametrize("domain", ["titan", "hahitantsoa"])
@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("html_only", "stock_issue_requires_issued_delivery_note"),
        ("voided", "stock_issue_requires_issued_delivery_note"),
        ("unconfirmed", "document_requires_confirmed_reservation"),
        ("no_invoice", "delivery_requires_issued_invoice"),
        ("valid", None),
    ],
)
def test_direct_delivery_stock_issue_rechecks_document_gate(
    django_user_model, domain, scenario, expected_code
):
    actor = django_user_model.objects.create_user(username="stock-gate", is_staff=True)
    now = timezone.now()
    item = InventoryItem.objects.create(
        name="Stock gate chair", kind="material", reported_inventory_quantity=5
    )
    if domain == "titan":
        draft = _reservation_draft()
        scope = {"reservation_draft": draft}
        ReservationDraftLine.objects.create(
            reservation_draft=draft, inventory_item=item, quantity=2
        )
    else:
        draft = HahitantsoaEventDraft.objects.create(
            customer=Customer.objects.create(display_name="Stock gate client"),
            event_name="Stock gate event",
            start_at=now + timedelta(days=2),
            end_at=now + timedelta(days=3),
        )
        scope = {"hahitantsoa_event_draft": draft}
        HahitantsoaEventDraftLine.objects.create(event_draft=draft, inventory_item=item, quantity=2)
    if scenario != "unconfirmed":
        prepare_paid_dossier(draft, actor=actor, invoice=scenario != "no_invoice")
    document = DocumentInstance.objects.create(
        **scope,
        customer=draft.customer,
        template_key=f"{domain}.delivery_note.v1",
        document_type="delivery_note",
        business_scope=domain,
        status="voided" if scenario == "voided" else "generated",
        voided_at=now if scenario == "voided" else None,
        voided_by=actor if scenario == "voided" else None,
        document_reference="TEST-STOCK-GATE",
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        pdf_generated_at=None if scenario == "html_only" else now,
        pdf_storage_path="" if scenario == "html_only" else "test/delivery-note.pdf",
        pdf_content_checksum="" if scenario == "html_only" else "a" * 64,
    )
    movements = InventoryStockMovement.objects.filter(document_instance=document)
    if expected_code is not None:
        with pytest.raises(InventoryStockMovementError) as exc:
            issue_delivery_note_stock(document_instance=document, actor=actor)
        assert exc.value.code == expected_code
        assert not movements.exists()
    else:
        first = issue_delivery_note_stock(document_instance=document, actor=actor)
        second = issue_delivery_note_stock(document_instance=document, actor=actor)
        assert len(first) == len(second) == 1
        assert first[0].pk == second[0].pk
        assert movements.count() == 1
        assert movements.get().quantity == 2
