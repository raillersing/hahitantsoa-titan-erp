"""SYNC-04 / SYNC-06 / SYNC-08 tests for post-dispatch amendment logistics corrections."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from threading import Barrier
from uuid import uuid4

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.db import close_old_connections, connections, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.billing.models import (
    BillingInvoice,
    BillingInvoiceSourceKind,
    BillingInvoiceStatus,
)
from apps.customers.models import Customer
from apps.documents.contract_revision_proposals import persist_contract_revision_proposal
from apps.documents.models import ContractRevisionApplication, DocumentInstance
from apps.hahitantsoa.models import (
    HahitantsoaEventCloseout,
    HahitantsoaEventDraft,
    HahitantsoaEventDraftLine,
)
from apps.inventory.models import (
    InventoryItem,
    InventoryReturnOperation,
    InventoryReturnOperationLineConditionStatus,
    InventoryStockMovement,
    InventoryStockMovementType,
)
from apps.inventory.services import (
    RETURN_OPERATION_QUANTITY_EXCEEDED,
    InventoryStockMovementError,
    create_inventory_return_operation,
    create_inventory_stock_movement,
    get_current_inventory_stock,
    validate_inventory_return_operation,
)
from apps.logistics.amendment_corrections import (
    AMENDMENT_LOGISTICS_DOSSIER_CLOSED,
    AMENDMENT_LOGISTICS_INSUFFICIENT_STOCK,
    AMENDMENT_LOGISTICS_INVALID_APPLICATION,
    AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
    AMENDMENT_LOGISTICS_NO_COMPLEMENTARY_OUTBOUND,
    AMENDMENT_LOGISTICS_NO_CORRECTIVE_RETURN,
    AMENDMENT_LOGISTICS_NO_PRIOR_DISPATCH,
    AMENDMENT_LOGISTICS_REQUIRES_FULL_PAYMENT,
    AMENDMENT_LOGISTICS_RETURN_DETAILS_REQUIRED,
    compute_post_dispatch_amendment_deltas,
    execute_complementary_outbound_for_amendment,
    execute_corrective_return_for_amendment,
)
from apps.logistics.models import LogisticsAmendmentCorrectionKind, LogisticsEvent
from apps.logistics.services import LogisticsServiceError
from apps.payments.models import Payment, PaymentKind, PaymentStatus
from apps.reservations.models import (
    ReservationCloseout,
    ReservationDraft,
    ReservationDraftLine,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _isolate_document_storage(tmp_path, monkeypatch):
    storage = FileSystemStorage(location=str(tmp_path))
    monkeypatch.setattr("django.core.files.storage.default_storage", storage)
    monkeypatch.setattr("apps.documents.runtime.default_storage", storage)
    return storage


def _make_user(django_user_model, username: str, *, is_staff: bool = True):
    return django_user_model.objects.create_user(
        username=f"{username}-{uuid4().hex[:6]}",
        password="test-password-123",
        is_staff=is_staff,
    )


def _auth_client(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _make_item(name: str, *, total_quantity: int, unit_price: Decimal, actor):
    return InventoryItem.objects.create(
        name=f"{name}-{uuid4().hex[:4]}",
        code=f"SKU-{uuid4().hex[:8].upper()}",
        kind="material",
        reported_inventory_quantity=total_quantity,
        rental_price=unit_price,
        is_active=True,
        created_by=actor,
        updated_by=actor,
    )


def _make_dossier(scope: str, *, actor):
    customer = Customer.objects.create(
        display_name=f"SYNC-04 client {scope}",
        email="sync04@example.test",
        created_by=actor,
    )
    start = timezone.now() + timedelta(days=5)
    end = start + timedelta(hours=8)
    now = timezone.now()
    if scope == "titan":
        draft = ReservationDraft.objects.create(
            customer=customer,
            start_at=start,
            end_at=end,
            subtotal_amount=Decimal("500000.00"),
            total_amount=Decimal("500000.00"),
            status="confirmed",
            contract_signed_at=now,
            contract_signed_by=actor,
            required_deposit_received_at=now,
            required_deposit_received_by=actor,
            confirmed_at=now,
            confirmed_by=actor,
            created_by=actor,
        )
        owner = {"reservation_draft": draft}
    else:
        draft = HahitantsoaEventDraft.objects.create(
            customer=customer,
            event_name="SYNC-04 event",
            start_at=start,
            end_at=end,
            total_amount=Decimal("500000.00"),
            status="confirmed",
            contract_signed_at=now,
            contract_signed_by=actor,
            required_deposit_received_at=now,
            required_deposit_received_by=actor,
            confirmed_at=now,
            confirmed_by=actor,
            created_by=actor,
        )
        owner = {"hahitantsoa_event_draft": draft}
    return draft, owner


def _regularize_commercial_and_invoice(scope: str, draft, owner: dict, actor, amount: Decimal):
    """Ensure confirmed commercial payment, stored invoice PDF, and billing invoice cover amount."""
    from django.core.files.storage import default_storage

    now = timezone.now()
    receipt = DocumentInstance.objects.create(**owner)
    Payment.objects.create(
        **owner,
        payment_kind=PaymentKind.BALANCE,
        payment_method="cash",
        payment_status=PaymentStatus.CONFIRMED,
        amount=amount,
        receipt_document=receipt,
        paid_at=now,
    )
    pdf_path = f"documents/{scope}/inv-{uuid4().hex[:8]}.pdf"
    pdf_bytes = b"%PDF-1.4\nsynthetic invoice\n%%EOF\n"
    pdf_path = default_storage.save(pdf_path, ContentFile(pdf_bytes))
    invoice_doc = DocumentInstance.objects.create(
        **owner,
        customer=draft.customer,
        template_key=f"{scope}.invoice.v1",
        template_version="v1",
        template_label="Facture finale",
        business_scope=scope,
        document_type="invoice",
        status="generated",
        pdf_generated_at=now,
        pdf_storage_path=pdf_path,
        pdf_content_checksum=sha256(pdf_bytes).hexdigest(),
        invoice_amount_snapshot=amount,
    )
    BillingInvoice.objects.create(
        **owner,
        document_instance=invoice_doc,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        invoice_status=BillingInvoiceStatus.SETTLED,
        amount=amount,
        issued_at=now,
        settled_at=now,
        settled_by=actor,
        created_by=actor,
        updated_by=actor,
    )


def _set_dossier_lines(scope: str, draft, items_and_quantities: list[tuple[InventoryItem, int]]):
    if scope == "titan":
        ReservationDraftLine.objects.filter(reservation_draft=draft).delete()
        for item, qty in items_and_quantities:
            ReservationDraftLine.objects.create(
                reservation_draft=draft,
                inventory_item=item,
                quantity=qty,
                unit_rental_price=item.rental_price or Decimal("0.00"),
            )
    else:
        HahitantsoaEventDraftLine.objects.filter(event_draft=draft).delete()
        for item, qty in items_and_quantities:
            HahitantsoaEventDraftLine.objects.create(
                event_draft=draft,
                inventory_item=item,
                quantity=qty,
                unit_rental_price=item.rental_price or Decimal("0.00"),
            )


def _dispatch_initial_stock(owner: dict, items_and_quantities, actor):
    for item, qty in items_and_quantities:
        create_inventory_stock_movement(
            actor=actor,
            inventory_item=item,
            **owner,
            movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
            quantity=qty,
            source_label="initial-dispatch-fixture",
            notes="Initial outbound dispatch",
        )


def _apply_revisions(scope: str, draft, owner: dict, actor, count: int = 2):
    apps: list[ContractRevisionApplication] = []
    pred_prop = None
    pred_app = None
    for idx in range(1, count + 1):
        prop = persist_contract_revision_proposal(
            scope=scope,
            dossier_id=draft.pk,
            predecessor_id=pred_prop.pk if pred_prop else None,
            content={"revision_step": idx},
            actor=actor,
        )
        app = ContractRevisionApplication.objects.create(
            **owner,
            proposal=prop,
            revision_number=prop.revision_number,
            predecessor_application=pred_app,
            operation_id=uuid4(),
            provider="synthetic-sync04",
            proof_id=str(uuid4()),
            signed_pdf_sha256="e" * 64,
            applied_by=actor,
        )
        pred_prop = prop
        pred_app = app
        apps.append(app)
    return apps


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_complementary_outbound_after_dispatch_and_idempotent_replay(scope, django_user_model):
    actor = _make_user(django_user_model, f"log-out-{scope}")
    chairs = _make_item("Chaise", total_quantity=50, unit_price=Decimal("5000.00"), actor=actor)
    tables = _make_item("Table", total_quantity=20, unit_price=Decimal("15000.00"), actor=actor)
    draft, owner = _make_dossier(scope, actor=actor)

    # Initial contract rev 1: 10 chairs dispatched
    _set_dossier_lines(scope, draft, [(chairs, 10)])
    _dispatch_initial_stock(owner, [(chairs, 10)], actor)
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 40
    assert get_current_inventory_stock(inventory_item_id=tables.id) == 20

    # Signed amendment rev 2: 15 chairs (+5) and 4 tables (+4)
    apps = _apply_revisions(scope, draft, owner, actor, count=2)
    amendment = apps[-1]
    _set_dossier_lines(scope, draft, [(chairs, 15), (tables, 4)])

    client = _auth_client(actor)

    # F03: Without payment/invoice regularization, complementary outbound MUST be rejected (0 moves)
    blocked_unpaid = client.post(
        f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/complementary-outbound/",
        {"application_id": str(amendment.pk)},
        format="json",
    )
    assert blocked_unpaid.status_code == 400
    assert blocked_unpaid.data["code"] == AMENDMENT_LOGISTICS_REQUIRES_FULL_PAYMENT
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 40
    assert LogisticsEvent.objects.filter(contract_revision_application=amendment).count() == 0

    _regularize_commercial_and_invoice(scope, draft, owner, actor, draft.total_amount)
    delta_resp = client.get(f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/")
    assert delta_resp.status_code == 200, delta_resp.data
    assert delta_resp.data["has_prior_dispatch"] is True
    assert delta_resp.data["corrective_return_lines"] == []
    out_by_item = {
        row["inventory_item_id"]: row["quantity"]
        for row in delta_resp.data["complementary_outbound_lines"]
    }
    assert out_by_item == {str(chairs.id): 5, str(tables.id): 4}

    exec_resp = client.post(
        f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/complementary-outbound/",
        {"application_id": str(amendment.pk), "notes": "Livraison complémentaire avenant #2"},
        format="json",
    )
    assert exec_resp.status_code == 200, exec_resp.data
    assert exec_resp.data["replayed"] is False
    assert (
        exec_resp.data["correction_kind"] == LogisticsAmendmentCorrectionKind.COMPLEMENTARY_OUTBOUND
    )
    assert len(exec_resp.data["stock_movement_ids"]) == 2
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 35
    assert get_current_inventory_stock(inventory_item_id=tables.id) == 16

    # Deltas are now zero
    after = compute_post_dispatch_amendment_deltas(scope=scope, draft=draft)
    assert after["complementary_outbound_lines"] == []
    assert after["corrective_return_lines"] == []

    # Idempotent replay returns same event and movements without changing stock
    replay_resp = client.post(
        f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/complementary-outbound/",
        {"application_id": str(amendment.pk)},
        format="json",
    )
    assert replay_resp.status_code == 200
    assert replay_resp.data["replayed"] is True
    assert replay_resp.data["event"]["id"] == exec_resp.data["event"]["id"]
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 35
    assert get_current_inventory_stock(inventory_item_id=tables.id) == 16
    assert (
        LogisticsEvent.objects.filter(
            contract_revision_application=amendment,
            correction_kind=LogisticsAmendmentCorrectionKind.COMPLEMENTARY_OUTBOUND,
        ).count()
        == 1
    )


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_complementary_outbound_rolls_back_atomically_on_insufficient_stock(
    scope, django_user_model
):
    actor = _make_user(django_user_model, f"log-stock-{scope}")
    chairs = _make_item("Chaise", total_quantity=30, unit_price=Decimal("5000.00"), actor=actor)
    scarce = _make_item("Tente", total_quantity=2, unit_price=Decimal("50000.00"), actor=actor)
    draft, owner = _make_dossier(scope, actor=actor)

    _set_dossier_lines(scope, draft, [(chairs, 10)])
    _dispatch_initial_stock(owner, [(chairs, 10)], actor)
    _regularize_commercial_and_invoice(scope, draft, owner, actor, draft.total_amount)
    apps = _apply_revisions(scope, draft, owner, actor, count=2)
    amendment = apps[-1]
    # Chairs +5 is available, but scarce +5 exceeds stock 2 => entire transaction must reject!
    _set_dossier_lines(scope, draft, [(chairs, 15), (scarce, 5)])

    with pytest.raises(LogisticsServiceError) as exc_info:
        execute_complementary_outbound_for_amendment(
            scope=scope, dossier_id=draft.pk, application_id=amendment.pk, actor=actor
        )
    assert exc_info.value.code == AMENDMENT_LOGISTICS_INSUFFICIENT_STOCK
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 20
    assert get_current_inventory_stock(inventory_item_id=scarce.id) == 2
    assert LogisticsEvent.objects.filter(contract_revision_application=amendment).count() == 0


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_corrective_return_after_dispatch_with_breakage_and_replay(scope, django_user_model):
    actor = _make_user(django_user_model, f"log-ret-{scope}")
    chairs = _make_item("Chaise", total_quantity=50, unit_price=Decimal("5000.00"), actor=actor)
    tables = _make_item("Table", total_quantity=20, unit_price=Decimal("15000.00"), actor=actor)
    draft, owner = _make_dossier(scope, actor=actor)

    # Dispatched: 10 chairs (stock 40), 6 tables (stock 14)
    _set_dossier_lines(scope, draft, [(chairs, 10), (tables, 6)])
    _dispatch_initial_stock(owner, [(chairs, 10), (tables, 6)], actor)
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 40
    assert get_current_inventory_stock(inventory_item_id=tables.id) == 14

    # Signed amendment rev 2: reduce chairs to 6 (-4) and remove tables (-6)
    apps = _apply_revisions(scope, draft, owner, actor, count=2)
    amendment = apps[-1]
    _set_dossier_lines(scope, draft, [(chairs, 6)])

    client = _auth_client(actor)

    # F04: Omitting explicit lines MUST be rejected (no silent assumption of 100% conforming)
    missing_lines = client.post(
        f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/corrective-return/",
        {"application_id": str(amendment.pk)},
        format="json",
    )
    assert missing_lines.status_code == 400
    with pytest.raises(LogisticsServiceError) as exc_missing:
        execute_corrective_return_for_amendment(
            scope=scope, dossier_id=draft.pk, application_id=amendment.pk, actor=actor
        )
    assert exc_missing.value.code == AMENDMENT_LOGISTICS_RETURN_DETAILS_REQUIRED
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 40

    # Invalid breakdown rejected (conforming + breakage != expected)
    bad_resp = client.post(
        f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/corrective-return/",
        {
            "application_id": str(amendment.pk),
            "lines": [
                {
                    "inventory_item_id": str(chairs.id),
                    "conforming_quantity": 2,
                    "breakage_quantity": 1,
                },
                {
                    "inventory_item_id": str(tables.id),
                    "conforming_quantity": 6,
                    "breakage_quantity": 0,
                },
            ],
        },
        format="json",
    )
    assert bad_resp.status_code == 400
    assert bad_resp.data["code"] == AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN

    # Valid corrective return: 3 conforming + 1 breakage on chairs, 6 conforming on tables
    ok_resp = client.post(
        f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/corrective-return/",
        {
            "application_id": str(amendment.pk),
            "notes": "Reprise partielle suite à l'avenant",
            "lines": [
                {
                    "inventory_item_id": str(chairs.id),
                    "conforming_quantity": 3,
                    "breakage_quantity": 1,
                    "notes": "1 pied cassé",
                },
                {
                    "inventory_item_id": str(tables.id),
                    "conforming_quantity": 6,
                    "breakage_quantity": 0,
                },
            ],
        },
        format="json",
    )
    assert ok_resp.status_code == 200, ok_resp.data
    assert ok_resp.data["replayed"] is False
    assert ok_resp.data["return_operation_id"] is not None

    # Only conforming units re-enter stock (40+3=43 chairs, 14+6=20 tables); breakage stays out
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 43
    assert get_current_inventory_stock(inventory_item_id=tables.id) == 20

    ret_op = InventoryReturnOperation.objects.get(pk=ok_resp.data["return_operation_id"])
    by_item = {line.inventory_item_id: line for line in ret_op.lines.all()}
    assert by_item[chairs.id].condition_status == InventoryReturnOperationLineConditionStatus.MIXED
    assert by_item[chairs.id].conforming_quantity == 3
    assert by_item[chairs.id].breakage_quantity == 1
    assert by_item[tables.id].condition_status == InventoryReturnOperationLineConditionStatus.INTACT

    # Remaining deltas are zero (breakage is accounted for, no phantom return loop!)
    after = compute_post_dispatch_amendment_deltas(scope=scope, draft=draft)
    assert after["complementary_outbound_lines"] == []
    assert after["corrective_return_lines"] == []

    # Idempotent replay with matching lines succeeds; conflicting lines rejected
    replay = client.post(
        f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/corrective-return/",
        {
            "application_id": str(amendment.pk),
            "lines": [
                {
                    "inventory_item_id": str(chairs.id),
                    "conforming_quantity": 3,
                    "breakage_quantity": 1,
                },
                {
                    "inventory_item_id": str(tables.id),
                    "conforming_quantity": 6,
                    "breakage_quantity": 0,
                },
            ],
        },
        format="json",
    )
    assert replay.status_code == 200
    assert replay.data["replayed"] is True
    assert replay.data["event"]["id"] == ok_resp.data["event"]["id"]
    assert replay.data["return_operation_id"] == ok_resp.data["return_operation_id"]
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 43

    conflicting_replay = client.post(
        f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/corrective-return/",
        {
            "application_id": str(amendment.pk),
            "lines": [
                {
                    "inventory_item_id": str(chairs.id),
                    "conforming_quantity": 4,
                    "breakage_quantity": 0,
                },
                {
                    "inventory_item_id": str(tables.id),
                    "conforming_quantity": 6,
                    "breakage_quantity": 0,
                },
            ],
        },
        format="json",
    )
    assert conflicting_replay.status_code == 400
    assert conflicting_replay.data["code"] == AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_mixed_amendment_allows_both_complementary_outbound_and_corrective_return(
    scope, django_user_model
):
    actor = _make_user(django_user_model, f"log-mix-{scope}")
    chairs = _make_item("Chaise", total_quantity=50, unit_price=Decimal("5000.00"), actor=actor)
    tables = _make_item("Table", total_quantity=20, unit_price=Decimal("15000.00"), actor=actor)
    draft, owner = _make_dossier(scope, actor=actor)

    _set_dossier_lines(scope, draft, [(chairs, 10), (tables, 8)])
    _dispatch_initial_stock(owner, [(chairs, 10), (tables, 8)], actor)
    _regularize_commercial_and_invoice(scope, draft, owner, actor, draft.total_amount)

    # Same revision rev 2 increases chairs (10->14) AND decreases tables (8->5)
    apps = _apply_revisions(scope, draft, owner, actor, count=2)
    amendment = apps[-1]
    _set_dossier_lines(scope, draft, [(chairs, 14), (tables, 5)])

    out_res = execute_complementary_outbound_for_amendment(
        scope=scope, dossier_id=draft.pk, application_id=amendment.pk, actor=actor
    )
    ret_res = execute_corrective_return_for_amendment(
        scope=scope,
        dossier_id=draft.pk,
        application_id=amendment.pk,
        actor=actor,
        lines=[
            {
                "inventory_item_id": tables.id,
                "conforming_quantity": 3,
                "breakage_quantity": 0,
            }
        ],
    )
    assert out_res.logistics_event.pk != ret_res.logistics_event.pk
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 36
    assert get_current_inventory_stock(inventory_item_id=tables.id) == 15
    after = compute_post_dispatch_amendment_deltas(scope=scope, draft=draft)
    assert after["complementary_outbound_lines"] == []
    assert after["corrective_return_lines"] == []


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_sync04_guards_rbac_no_prior_dispatch_stale_revision_and_closed_dossier(
    scope, django_user_model
):
    logistics_user = _make_user(django_user_model, f"log-guard-{scope}", is_staff=True)
    plain_user = _make_user(django_user_model, f"plain-log-{scope}", is_staff=False)
    chairs = _make_item(
        "Chaise", total_quantity=30, unit_price=Decimal("5000.00"), actor=logistics_user
    )
    draft, owner = _make_dossier(scope, actor=logistics_user)
    _set_dossier_lines(scope, draft, [(chairs, 10)])
    apps = _apply_revisions(scope, draft, owner, logistics_user, count=3)
    stale_app = apps[1]
    effective_app = apps[2]

    # Non-logistics actor gets 403 on GET and POST
    plain_client = _auth_client(plain_user)
    assert (
        plain_client.get(f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/").status_code
        == 403
    )
    assert (
        plain_client.post(
            f"/api/v1/logistics/amendment-corrections/{scope}/{draft.pk}/complementary-outbound/",
            {"application_id": str(effective_app.pk)},
            format="json",
        ).status_code
        == 403
    )

    # Before any dispatch => no_prior_dispatch
    with pytest.raises(LogisticsServiceError) as exc_no_dispatch:
        execute_complementary_outbound_for_amendment(
            scope=scope,
            dossier_id=draft.pk,
            application_id=effective_app.pk,
            actor=logistics_user,
        )
    assert exc_no_dispatch.value.code == AMENDMENT_LOGISTICS_NO_PRIOR_DISPATCH

    # Stale revision rejected
    with pytest.raises(LogisticsServiceError) as exc_stale:
        execute_corrective_return_for_amendment(
            scope=scope,
            dossier_id=draft.pk,
            application_id=stale_app.pk,
            actor=logistics_user,
        )
    assert exc_stale.value.code == AMENDMENT_LOGISTICS_INVALID_APPLICATION

    # After matching dispatch => neither outbound nor return needed
    _dispatch_initial_stock(owner, [(chairs, 10)], logistics_user)
    with pytest.raises(LogisticsServiceError) as exc_no_out:
        execute_complementary_outbound_for_amendment(
            scope=scope,
            dossier_id=draft.pk,
            application_id=effective_app.pk,
            actor=logistics_user,
        )
    assert exc_no_out.value.code == AMENDMENT_LOGISTICS_NO_COMPLEMENTARY_OUTBOUND
    with pytest.raises(LogisticsServiceError) as exc_no_ret:
        execute_corrective_return_for_amendment(
            scope=scope,
            dossier_id=draft.pk,
            application_id=effective_app.pk,
            actor=logistics_user,
        )
    assert exc_no_ret.value.code == AMENDMENT_LOGISTICS_NO_CORRECTIVE_RETURN

    # Closed dossier rejected
    if scope == "titan":
        ReservationCloseout.objects.create(
            reservation_draft=draft, closed_at=timezone.now(), closed_by=logistics_user
        )
    else:
        HahitantsoaEventCloseout.objects.create(
            event_draft=draft, closed_at=timezone.now(), closed_by=logistics_user
        )
    with pytest.raises(LogisticsServiceError) as exc_closed:
        execute_complementary_outbound_for_amendment(
            scope=scope,
            dossier_id=draft.pk,
            application_id=effective_app.pk,
            actor=logistics_user,
        )
    assert exc_closed.value.code == AMENDMENT_LOGISTICS_DOSSIER_CLOSED


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_concurrent_sync04_complementary_outbound_and_corrective_return_are_idempotent(
    scope, django_user_model
):
    actor = _make_user(django_user_model, f"log-conc-{scope}")
    chairs = _make_item("Chaise", total_quantity=50, unit_price=Decimal("5000.00"), actor=actor)
    tables = _make_item("Table", total_quantity=30, unit_price=Decimal("15000.00"), actor=actor)
    draft, owner = _make_dossier(scope, actor=actor)

    _set_dossier_lines(scope, draft, [(chairs, 10), (tables, 10)])
    _dispatch_initial_stock(owner, [(chairs, 10), (tables, 10)], actor)
    _regularize_commercial_and_invoice(scope, draft, owner, actor, draft.total_amount)
    apps = _apply_revisions(scope, draft, owner, actor, count=2)
    amendment = apps[-1]
    _set_dossier_lines(scope, draft, [(chairs, 16), (tables, 6)])

    out_barrier = Barrier(2)

    def out_worker():
        close_old_connections()
        try:
            out_barrier.wait(timeout=10)
            return execute_complementary_outbound_for_amendment(
                scope=scope, dossier_id=draft.pk, application_id=amendment.pk, actor=actor
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        out_results = [f.result() for f in (pool.submit(out_worker), pool.submit(out_worker))]

    assert out_results[0].logistics_event.pk == out_results[1].logistics_event.pk
    assert sorted(r.replayed for r in out_results) == [False, True]
    with transaction.atomic():
        assert get_current_inventory_stock(inventory_item_id=chairs.id) == 34
    assert (
        AuditEvent.objects.filter(
            action="logistics.amendment_complementary_outbound_executed",
            target_id=str(out_results[0].logistics_event.pk),
        ).count()
        == 1
    )

    ret_barrier = Barrier(2)

    def ret_worker():
        close_old_connections()
        try:
            ret_barrier.wait(timeout=10)
            return execute_corrective_return_for_amendment(
                scope=scope,
                dossier_id=draft.pk,
                application_id=amendment.pk,
                actor=actor,
                lines=[
                    {
                        "inventory_item_id": tables.id,
                        "conforming_quantity": 4,
                        "breakage_quantity": 0,
                    }
                ],
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        ret_results = [f.result() for f in (pool.submit(ret_worker), pool.submit(ret_worker))]

    assert ret_results[0].logistics_event.pk == ret_results[1].logistics_event.pk
    assert ret_results[0].return_operation.pk == ret_results[1].return_operation.pk
    assert sorted(r.replayed for r in ret_results) == [False, True]
    with transaction.atomic():
        assert get_current_inventory_stock(inventory_item_id=tables.id) == 24
    assert (
        InventoryStockMovement.objects.filter(
            return_operation=ret_results[0].return_operation
        ).count()
        == 1
    )
    assert (
        AuditEvent.objects.filter(
            action="logistics.amendment_corrective_return_executed",
            target_id=str(ret_results[0].logistics_event.pk),
        ).count()
        == 1
    )


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_full_breakage_corrective_return_idor_and_closeout_unreturned_blocker(
    scope, django_user_model
):
    """Cover 100% breakage return, cross-scope 404 IDOR, and closeout unreturned stock blocker."""
    actor = _make_user(django_user_model, f"log-edge-{scope}")
    chairs = _make_item("Chaise", total_quantity=30, unit_price=Decimal("5000.00"), actor=actor)
    draft, owner = _make_dossier(scope, actor=actor)

    _set_dossier_lines(scope, draft, [(chairs, 10)])
    _dispatch_initial_stock(owner, [(chairs, 10)], actor)
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 20

    apps = _apply_revisions(scope, draft, owner, actor, count=2)
    amendment = apps[-1]
    _set_dossier_lines(scope, draft, [(chairs, 6)])

    # Cross-scope IDOR returns 404
    client = _auth_client(actor)
    opposite = "hahitantsoa" if scope == "titan" else "titan"
    assert (
        client.get(f"/api/v1/logistics/amendment-corrections/{opposite}/{draft.pk}/").status_code
        == 404
    )

    # 100% breakage return of 4 chairs => 0 INBOUND_RETURN movements, stock stays 20, delta = 0
    res = execute_corrective_return_for_amendment(
        scope=scope,
        dossier_id=draft.pk,
        application_id=amendment.pk,
        actor=actor,
        lines=[
            {
                "inventory_item_id": chairs.id,
                "conforming_quantity": 0,
                "breakage_quantity": 4,
                "notes": "Casse totale",
            }
        ],
    )
    assert res.stock_movements == ()
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 20
    after = compute_post_dispatch_amendment_deltas(scope=scope, draft=draft)
    assert after["corrective_return_lines"] == []

    # 6 chairs remain out at client => closeout MUST stay blocked!
    if scope == "titan":
        from apps.reservations.closeout import validate_reservation_closeable

        blockers = validate_reservation_closeable(reservation_draft=draft)
    else:
        from apps.hahitantsoa.closeout import validate_hahitantsoa_event_closeable

        blockers = validate_hahitantsoa_event_closeable(event_draft=draft)
    assert "unreturned_dispatched_stock:6" in blockers


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_delivery_note_scoped_final_return_deducts_corrective_return_and_blocks_phantom_stock(
    scope, django_user_model
):
    """F04 stock truth: DN-scoped final return deducts SYNC-04 corrective returns cleanly."""
    actor = _make_user(django_user_model, f"dn-ret-{scope}")
    chairs = _make_item("Chaise", total_quantity=20, unit_price=Decimal("5000.00"), actor=actor)
    draft, owner = _make_dossier(scope, actor=actor)
    _set_dossier_lines(scope, draft, [(chairs, 10)])

    now = timezone.now()
    dn = DocumentInstance.objects.create(
        **owner,
        customer=draft.customer,
        template_key=f"{scope}.delivery_note.v1",
        template_version="v1",
        template_label="Bon de livraison",
        business_scope=scope,
        document_type="delivery_note",
        status="generated",
        pdf_generated_at=now,
        pdf_storage_path=f"documents/{scope}/dn-{uuid4().hex[:6]}.pdf",
        pdf_content_checksum="d" * 64,
    )
    create_inventory_stock_movement(
        actor=actor,
        inventory_item=chairs,
        document_instance=dn,
        movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
        quantity=10,
        source_label=f"document_instance:{dn.pk}",
        notes="Sortie initiale BL",
        **owner,
    )
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 10

    # V2 reduces chairs 10 -> 8; SYNC-04 corrective return brings back 2 conforming (stock 10 -> 12)
    apps = _apply_revisions(scope, draft, owner, actor, count=2)
    amendment = apps[-1]
    _set_dossier_lines(scope, draft, [(chairs, 8)])
    execute_corrective_return_for_amendment(
        scope=scope,
        dossier_id=draft.pk,
        application_id=amendment.pk,
        actor=actor,
        lines=[{"inventory_item_id": chairs.id, "conforming_quantity": 2, "breakage_quantity": 0}],
    )
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 12

    # Attempting DN-scoped final return for original 10 chairs MUST fail (would create phantom +2)
    bad_final = create_inventory_return_operation(
        actor=actor,
        document_instance=dn,
        lines=[
            {
                "inventory_item_id": chairs.id,
                "expected_quantity": 10,
                "conforming_quantity": 10,
                "breakage_quantity": 0,
            }
        ],
        **owner,
    )
    with pytest.raises(InventoryStockMovementError) as exc_over:
        validate_inventory_return_operation(return_operation=bad_final, actor=actor)
    assert exc_over.value.code == RETURN_OPERATION_QUANTITY_EXCEEDED
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 12

    # Validating DN-scoped final return for exact remaining 8 chairs succeeds (stock 12 -> 20)
    ok_final = create_inventory_return_operation(
        actor=actor,
        document_instance=dn,
        lines=[
            {
                "inventory_item_id": chairs.id,
                "expected_quantity": 8,
                "conforming_quantity": 8,
                "breakage_quantity": 0,
            }
        ],
        **owner,
    )
    validate_inventory_return_operation(return_operation=ok_final, actor=actor)
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 20
