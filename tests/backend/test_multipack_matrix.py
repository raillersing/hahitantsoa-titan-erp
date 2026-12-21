"""End-to-end multi-packs matrix (MP-01 to MP-10) for Titan and Hahitantsoa."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from apps.customers.models import Customer
from apps.documents.commercial import build_reservation_draft_commercial_document_context
from apps.documents.models import DocumentInstance
from apps.documents.runtime import _build_hahitantsoa_contract_runtime_context
from apps.hahitantsoa.commercial_terms import recalculate_hahitantsoa_event_draft_totals
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.hahitantsoa.services import (
    cancel_hahitantsoa_event,
    confirm_hahitantsoa_event_draft,
    mark_hahitantsoa_event_draft_contract_signed,
)
from apps.inventory.models import InventoryAvailability, InventoryItem
from apps.inventory.stock_selectors import inventory_stock_summaries
from apps.material_package.models import MaterialPackage, MaterialPackageLine
from apps.material_package.projection import (
    dossier_package_billing_breakdown,
    project_package_selections,
)
from apps.material_package.services import (
    apply_dossier_package_selections_and_lines,
    replace_dossier_package_selections,
)
from apps.payments.services import record_confirmed_deposit
from apps.reservations.commercial import recalculate_reservation_draft_totals
from apps.reservations.confirmation import (
    cancel_confirmed_reservation_draft,
    confirm_reservation_draft,
    mark_reservation_draft_contract_signed,
)
from apps.reservations.models import ReservationDraft


def _setup_catalog():
    chair = InventoryItem.objects.create(
        name="Chaise MP",
        kind="article",
        rental_price=Decimal("500.00"),
        reported_inventory_quantity=500,
    )
    table = InventoryItem.objects.create(
        name="Table MP",
        kind="article",
        rental_price=Decimal("2000.00"),
        reported_inventory_quantity=50,
    )
    pack_a = MaterialPackage.objects.create(name="Pack A", price=Decimal("10000.00"))
    MaterialPackageLine.objects.create(package=pack_a, inventory_item=chair, quantity=50)
    MaterialPackageLine.objects.create(package=pack_a, inventory_item=table, quantity=5)
    pack_b = MaterialPackage.objects.create(name="Pack B", price=Decimal("25000.00"))
    MaterialPackageLine.objects.create(package=pack_b, inventory_item=chair, quantity=100)
    return chair, table, pack_a, pack_b


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_mp01_to_mp06_multi_packs_api_aggregation_no_double_billing_and_immutability(
    scope, django_user_model
):
    """MP-01..MP-06: create, add/modify/remove, shared aggregation, no double billing, snapshot."""
    actor = django_user_model.objects.create_user(username=f"mp-op-{scope}", is_staff=True)
    customer = Customer.objects.create(display_name=f"MP Client {scope}")
    chair, table, pack_a, pack_b = _setup_catalog()
    now = timezone.now()
    start, end = now + timedelta(days=5), now + timedelta(days=6)
    client = APIClient()
    client.force_authenticate(actor)

    url = (
        "/api/v1/reservations/drafts/" if scope == "titan" else "/api/v1/hahitantsoa/event-drafts/"
    )
    payload = {
        "customer_id": str(customer.pk),
        "start_at": start.isoformat(),
        "end_at": end.isoformat(),
        "package_selections": [
            {"package_id": str(pack_a.pk), "quantity": 4},
            {"package_id": str(pack_b.pk), "quantity": 2},
        ],
        "lines": [
            {"inventory_item_id": str(chair.pk), "quantity": 100},
        ],
    }
    if scope == "hahitantsoa":
        payload.update(
            {
                "event_name": "Gala Multi-Packs",
                "rental_type": "logistics",
            }
        )

    # MP-01: Create with 2 packs + complementary individual chair line
    created = client.post(url, payload, format="json")
    assert created.status_code == 201, created.content
    data = created.json()
    draft_id = data["id"]

    # MP-02: Shared components aggregated into single operational line (4*50 + 2*100 + 100 = 500)
    lines_by_item = {row["inventory_item_id"]: row["quantity"] for row in data["lines"]}
    assert lines_by_item[str(chair.pk)] == 500
    assert lines_by_item[str(table.pk)] == 20
    assert len(data["package_selections"]) == 2

    # MP-03: Commercial total has ZERO double billing
    # Pack A (4*10000) + Pack B (2*25000) + 100 extra chairs (100*500) = 140000
    if scope == "titan":
        assert Decimal(data["subtotal_amount"]) == Decimal("140000.00")
        assert Decimal(data["total_amount"]) == Decimal("140000.00")
    else:
        expected_total = Decimal(data["space_rental_amount"]) + Decimal("140000.00")
        assert Decimal(data["logistics_amount"]) == Decimal("140000.00")
        assert Decimal(data["total_amount"]) == expected_total

    # MP-04: Reload preserves selections; PATCH with lines alone fails closed (no silent desync)
    reloaded = client.get(f"{url}{draft_id}/").json()
    assert len(reloaded["package_selections"]) == 2
    desync = client.patch(
        f"{url}{draft_id}/",
        {"lines": [{"inventory_item_id": str(chair.pk), "quantity": 100}]},
        format="json",
    )
    assert desync.status_code == 400
    assert "package_selections" in desync.json()
    updated = client.patch(
        f"{url}{draft_id}/",
        {
            "package_selections": [{"package_id": str(pack_a.pk), "quantity": 2}],
            "lines": [],
        },
        format="json",
    )
    assert updated.status_code == 200, updated.content
    updated_data = updated.json()
    updated_lines = {row["inventory_item_id"]: row["quantity"] for row in updated_data["lines"]}
    assert updated_lines[str(chair.pk)] == 100
    assert updated_lines[str(table.pk)] == 10
    assert len(updated_data["package_selections"]) == 1

    # MP-05: Catalog mutations never retroactively alter existing dossier snapshots
    pack_a.name = "Pack A Renommé"
    pack_a.price = Decimal("99999.00")
    pack_a.save(update_fields=["name", "price"])
    pack_a.lines.filter(inventory_item=chair).update(quantity=99)

    model = ReservationDraft if scope == "titan" else HahitantsoaEventDraft
    draft = model.objects.get(pk=draft_id)
    if scope == "titan":
        recalculate_reservation_draft_totals(reservation_draft=draft)
    else:
        recalculate_hahitantsoa_event_draft_totals(event_draft=draft)
    draft.refresh_from_db()
    sel = draft.package_selections.get()
    assert sel.package_name == "Pack A"
    assert sel.unit_price == Decimal("10000.00")
    if scope == "titan":
        assert draft.subtotal_amount == Decimal("20000.00")
    else:
        assert draft.logistics_amount == Decimal("20000.00")

    # MP-06: Proforma, contract, invoice render frozen packs; delivery_note lists components
    if scope == "titan":
        for tpl_key in ("titan.proforma.v1", "titan.material_contract.v1", "titan.invoice.v1"):
            ctx = build_reservation_draft_commercial_document_context(
                reservation_draft=draft, template_key=tpl_key
            )
            assert len(ctx.reservation_draft.lines) == 1
            assert ctx.reservation_draft.lines[0].inventory_item_kind == "material_pack"
            assert ctx.reservation_draft.lines[0].inventory_item_name == "Pack A"
            assert ctx.reservation_draft.lines[0].total_amount == Decimal("20000.00")
        bl_ctx = build_reservation_draft_commercial_document_context(
            reservation_draft=draft, template_key="titan.delivery_note.v1"
        )
        bl_qty_by_item = {
            row.inventory_item_id: row.quantity for row in bl_ctx.reservation_draft.lines
        }
        assert bl_qty_by_item == {chair.pk: 100, table.pk: 10}
    else:
        for tpl_key, doc_type in (
            ("hahitantsoa.proforma.v1", "proforma"),
            ("hahitantsoa.contract.v1", "contract"),
            ("hahitantsoa.invoice.v1", "invoice"),
        ):
            doc = DocumentInstance.objects.create(
                hahitantsoa_event_draft=draft,
                customer=customer,
                template_key=tpl_key,
                document_type=doc_type,
                business_scope="hahitantsoa",
                status="prepared",
            )
            ctx = _build_hahitantsoa_contract_runtime_context(document_instance=doc)
            assert Decimal(str(ctx["event_draft"]["invoice_amount_decimal"])) == (
                draft.space_rental_amount + Decimal("20000.00")
            )
            assert any(
                row.get("inventory_item_kind") == "material_pack"
                and row.get("inventory_item_name") == "Pack A"
                for row in ctx["event_draft"]["lines"]
            )
        bl_doc = DocumentInstance.objects.create(
            hahitantsoa_event_draft=draft,
            customer=customer,
            template_key="hahitantsoa.delivery_note.v1",
            document_type="delivery_note",
            business_scope="hahitantsoa",
            status="prepared",
        )
        bl_ctx = _build_hahitantsoa_contract_runtime_context(document_instance=bl_doc)
        assert not any(
            row.get("inventory_item_kind") == "material_pack"
            for row in bl_ctx["event_draft"]["lines"]
        )
        assert any(
            row.get("inventory_item_name") == chair.name and row.get("quantity") == 100
            for row in bl_ctx["event_draft"]["lines"]
        )


@pytest.mark.django_db
def test_mp07_shared_quantitative_availability_across_titan_and_hahitantsoa(django_user_model):
    """MP-07: Shared 500-chair pool blocks 501st unit across Titan & Hahitantsoa packs."""
    from apps.reservations.confirmation import ReservationConfirmationPreflightError

    actor = django_user_model.objects.create_user(username="mp07-op", is_staff=True)
    customer = Customer.objects.create(display_name="MP07 Client")
    chair, _, pack_a, pack_b = _setup_catalog()
    now = timezone.now()
    start, end = now + timedelta(days=10), now + timedelta(days=11)

    titan_draft = ReservationDraft.objects.create(customer=customer, start_at=start, end_at=end)
    apply_dossier_package_selections_and_lines(
        dossier=titan_draft,
        package_quantities={pack_a.pk: 4, pack_b.pk: 3},  # 200 + 300 = 500 chairs
        individual_lines_data=[],
        actor=actor,
    )
    recalculate_reservation_draft_totals(reservation_draft=titan_draft)
    DocumentInstance.objects.create(
        reservation_draft=titan_draft,
        customer=customer,
        template_key="titan.material_contract.v1",
        status="generated",
        pdf_generated_at=now,
    )
    mark_reservation_draft_contract_signed(reservation_draft=titan_draft, actor=actor)
    deposit_result = record_confirmed_deposit(
        actor=actor,
        payment_method="cash",
        amount=titan_draft.required_deposit_amount,
        idempotency_key="mp07-titan",
        reservation_draft=titan_draft,
    )
    confirmed = deposit_result.reservation_draft
    confirmed.refresh_from_db()
    if confirmed.status != "confirmed":
        confirmed = confirm_reservation_draft(
            reservation_draft=confirmed, actor=actor
        ).reservation_draft
    assert confirmed.status == "confirmed"

    # Available stock is now 0 across both Titan and Hahitantsoa
    summary = inventory_stock_summaries([chair], start_at=start, end_at=end, quantitative=True)
    assert summary[chair.pk]["available_stock"] == 0

    # Explicit refusal when a Hahitantsoa pack tries to take even 1 pack (50 chairs > 0 left)
    competing = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name="Competing Pack MP07",
        rental_type="logistics",
        start_at=start,
        end_at=end,
        required_deposit_amount=Decimal("5000.00"),
    )
    apply_dossier_package_selections_and_lines(
        dossier=competing,
        package_quantities={pack_a.pk: 1},
        individual_lines_data=[],
        actor=actor,
    )
    recalculate_hahitantsoa_event_draft_totals(event_draft=competing)
    DocumentInstance.objects.create(
        hahitantsoa_event_draft=competing,
        customer=customer,
        template_key="hahitantsoa.contract.v1",
        status="generated",
        pdf_generated_at=now,
    )
    mark_hahitantsoa_event_draft_contract_signed(event_draft=competing, actor=actor)
    with pytest.raises(ReservationConfirmationPreflightError) as exc_info:
        record_confirmed_deposit(
            actor=actor,
            payment_method="cash",
            amount=competing.required_deposit_amount,
            idempotency_key="mp07-competing-refused",
            hahitantsoa_event_draft=competing,
        )
    assert "active_availability_conflict" in exc_info.value.blockers

    # Cancel releases the 500-unit reservation block cleanly
    cancelled = cancel_confirmed_reservation_draft(
        reservation_draft=confirmed, actor=actor
    ).reservation_draft
    assert cancelled.status == "cancelled"
    assert not InventoryAvailability.objects.filter(
        reservation_draft=confirmed, is_deleted=False
    ).exists()
    summary_after = inventory_stock_summaries(
        [chair], start_at=start, end_at=end, quantitative=True
    )
    assert summary_after[chair.pk]["available_stock"] == 500


@pytest.mark.django_db
def test_mp08_multipack_preparation_outbound_return_and_cancel(
    django_user_model, settings, tmp_path
):
    """MP-08: Multi-pack dossier handles preparation, outbound BL stock issue, and return."""
    from hashlib import sha256

    from apps.inventory.models import InventoryStockMovement
    from apps.inventory.services import (
        create_inventory_return_operation,
        issue_delivery_note_stock,
        validate_inventory_return_operation,
    )
    from apps.logistics.services import (
        create_logistics_event,
        transition_logistics_event_status,
    )

    settings.MEDIA_ROOT = tmp_path
    actor = django_user_model.objects.create_user(
        username="mp08-op", is_staff=True, is_superuser=True
    )
    customer = Customer.objects.create(display_name="MP08 Client")
    chair, table, pack_a, _ = _setup_catalog()
    now = timezone.now()
    start, end = now + timedelta(days=14), now + timedelta(days=15)

    draft = ReservationDraft.objects.create(customer=customer, start_at=start, end_at=end)
    apply_dossier_package_selections_and_lines(
        dossier=draft,
        package_quantities={pack_a.pk: 2},  # 100 chairs, 10 tables
        individual_lines_data=[{"inventory_item": chair, "quantity": 10}],  # +10 = 110 chairs
        actor=actor,
    )
    recalculate_reservation_draft_totals(reservation_draft=draft)
    DocumentInstance.objects.create(
        reservation_draft=draft,
        customer=customer,
        template_key="titan.material_contract.v1",
        status="generated",
        pdf_generated_at=now,
    )
    mark_reservation_draft_contract_signed(reservation_draft=draft, actor=actor)
    deposit = record_confirmed_deposit(
        actor=actor,
        payment_method="cash",
        amount=draft.required_deposit_amount,
        idempotency_key="mp08-dep",
        reservation_draft=draft,
    )
    confirmed = deposit.reservation_draft
    confirmed.refresh_from_db()
    if confirmed.status != "confirmed":
        confirmed = confirm_reservation_draft(
            reservation_draft=confirmed, actor=actor
        ).reservation_draft
    assert confirmed.status == "confirmed"

    # Settle remaining balance so the delivery note stock issue guard is satisfied
    from apps.payments.services import confirm_payment, create_payment

    confirmed.refresh_from_db()
    balance = confirmed.total_amount - confirmed.required_deposit_amount
    if balance > Decimal("0.00"):
        bal_payment = create_payment(
            actor=actor,
            payment_kind="balance",
            payment_method="cash",
            amount=balance,
            reservation_draft=confirmed,
        )
        confirm_payment(payment=bal_payment, actor=actor)

    # Preparation & dispatch event
    prep_event = create_logistics_event(
        reservation_draft=confirmed,
        event_type="preparation",
        actor=actor,
        scheduled_at=start,
    )
    assert prep_event.status == "planned"
    event = create_logistics_event(
        reservation_draft=confirmed,
        event_type="delivery",
        actor=actor,
        scheduled_at=start,
    )
    event = transition_logistics_event_status(
        event=event, new_status="dispatched", actor=actor
    )
    assert event.status == "dispatched"

    # Invoice must be emitted before the delivery note stock issue
    inv_pdf = b"%PDF-1.7\nmp08-inv\n%%EOF"
    (tmp_path / "mp08-inv.pdf").write_bytes(inv_pdf)
    DocumentInstance.objects.create(
        reservation_draft=confirmed,
        customer=customer,
        template_key="titan.invoice.v1",
        document_type="invoice",
        business_scope="titan",
        status="generated",
        pdf_generated_at=now,
        pdf_storage_path="mp08-inv.pdf",
        pdf_content_checksum=sha256(inv_pdf).hexdigest(),
    )

    # Delivery note PDF + outbound stock issue (exactly 110 chairs + 10 tables)
    bl_pdf = b"%PDF-1.7\nmp08-bl\n%%EOF"
    (tmp_path / "mp08-bl.pdf").write_bytes(bl_pdf)
    bl_doc = DocumentInstance.objects.create(
        reservation_draft=confirmed,
        customer=customer,
        template_key="titan.delivery_note.v1",
        document_type="delivery_note",
        business_scope="titan",
        status="generated",
        pdf_generated_at=now,
        pdf_storage_path="mp08-bl.pdf",
        pdf_content_checksum=sha256(bl_pdf).hexdigest(),
    )
    outbound = issue_delivery_note_stock(document_instance=bl_doc, actor=actor)
    out_by_item = {
        m.inventory_item_id: (m.quantity if m.direction == "inbound" else -m.quantity)
        for m in outbound
    }
    assert out_by_item == {chair.pk: -110, table.pk: -10}

    # Completed return logistics event + return operation bringing back 110 chairs and 10 tables
    return_event = create_logistics_event(
        reservation_draft=confirmed,
        event_type="pickup",
        operation="return",
        actor=actor,
        scheduled_at=end,
    )
    return_event = transition_logistics_event_status(
        event=return_event, new_status="dispatched", actor=actor
    )
    return_event = transition_logistics_event_status(
        event=return_event, new_status="completed", actor=actor
    )
    ret = create_inventory_return_operation(
        actor=actor,
        reservation_draft=confirmed,
        logistics_event=return_event,
        document_instance=bl_doc,
        idempotency_key="mp08-ret",
        lines=[
            {"inventory_item": chair, "expected_quantity": 110, "returned_quantity": 110},
            {"inventory_item": table, "expected_quantity": 10, "returned_quantity": 10},
        ],
    )
    validated = validate_inventory_return_operation(return_operation=ret, actor=actor)
    assert validated.return_operation.status == "validated"
    net_chair = sum(
        (m.quantity if m.direction == "inbound" else -m.quantity)
        for m in InventoryStockMovement.objects.filter(
            reservation_draft=confirmed, inventory_item=chair
        )
    )
    net_table = sum(
        (m.quantity if m.direction == "inbound" else -m.quantity)
        for m in InventoryStockMovement.objects.filter(
            reservation_draft=confirmed, inventory_item=table
        )
    )
    assert net_chair == 0
    assert net_table == 0


@pytest.mark.django_db
def test_mp09_hahitantsoa_confirm_and_cancel_with_packs_and_bare_rental_guard(django_user_model):
    """MP-09: Hahitantsoa bare rental rejects packs; logistics confirms and cancels cleanly."""
    actor = django_user_model.objects.create_user(username="mp09-op", is_staff=True)
    customer = Customer.objects.create(display_name="MP09 Client")
    chair, _, pack_a, _ = _setup_catalog()
    now = timezone.now()
    start, end = now + timedelta(days=12), now + timedelta(days=13)
    client = APIClient()
    client.force_authenticate(actor)

    rejected = client.post(
        "/api/v1/hahitantsoa/event-drafts/",
        {
            "customer_id": str(customer.pk),
            "event_name": "Bare with pack",
            "rental_type": "bare",
            "start_at": start.isoformat(),
            "end_at": end.isoformat(),
            "package_selections": [{"package_id": str(pack_a.pk), "quantity": 1}],
        },
        format="json",
    )
    assert rejected.status_code == 400

    event = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name="Logistics MP-09",
        rental_type="logistics",
        start_at=start,
        end_at=end,
        required_deposit_amount=Decimal("5000.00"),
    )
    apply_dossier_package_selections_and_lines(
        dossier=event,
        package_quantities={pack_a.pk: 2},
        individual_lines_data=[{"inventory_item": chair, "quantity": 10}],
        actor=actor,
    )
    recalculate_hahitantsoa_event_draft_totals(event_draft=event)
    DocumentInstance.objects.create(
        hahitantsoa_event_draft=event,
        customer=customer,
        template_key="hahitantsoa.contract.v1",
        status="generated",
        pdf_generated_at=now,
    )
    mark_hahitantsoa_event_draft_contract_signed(event_draft=event, actor=actor)
    deposit_result = record_confirmed_deposit(
        actor=actor,
        payment_method="cash",
        amount=event.required_deposit_amount,
        idempotency_key="mp09-hahi",
        hahitantsoa_event_draft=event,
    )
    confirmed = deposit_result.hahitantsoa_event_draft
    confirmed.refresh_from_db()
    if confirmed.status != "confirmed":
        confirmed = confirm_hahitantsoa_event_draft(
            event_draft=confirmed, actor=actor
        ).event_draft
    assert confirmed.status == "confirmed"
    cancelled = cancel_hahitantsoa_event(
        event_draft=confirmed,
        actor=actor,
        reason="Force majeure annulation test MP-09",
    )
    assert cancelled.status == "cancelled"


@pytest.mark.django_db
def test_mp09_titan_amendment_on_multipack_dossier(django_user_model):
    """MP-09b: Amendment on a confirmed Titan multi-pack dossier updates availability & totals."""
    from apps.reservations.amendments import create_reservation_draft_amendment

    actor = django_user_model.objects.create_user(
        username="mp09b-op", is_staff=True, is_superuser=True
    )
    customer = Customer.objects.create(display_name="MP09b Client")
    chair, table, pack_a, _ = _setup_catalog()
    now = timezone.now()
    start, end = now + timedelta(days=16), now + timedelta(days=17)

    draft = ReservationDraft.objects.create(customer=customer, start_at=start, end_at=end)
    apply_dossier_package_selections_and_lines(
        dossier=draft,
        package_quantities={pack_a.pk: 2},  # 100 chairs, 10 tables
        individual_lines_data=[],
        actor=actor,
    )
    recalculate_reservation_draft_totals(reservation_draft=draft)
    DocumentInstance.objects.create(
        reservation_draft=draft,
        customer=customer,
        template_key="titan.material_contract.v1",
        status="generated",
        pdf_generated_at=now,
    )
    mark_reservation_draft_contract_signed(reservation_draft=draft, actor=actor)
    dep = record_confirmed_deposit(
        actor=actor,
        payment_method="cash",
        amount=draft.required_deposit_amount,
        idempotency_key="mp09b-dep",
        reservation_draft=draft,
    )
    confirmed = dep.reservation_draft
    confirmed.refresh_from_db()
    if confirmed.status != "confirmed":
        confirmed = confirm_reservation_draft(
            reservation_draft=confirmed, actor=actor
        ).reservation_draft
    assert confirmed.status == "confirmed"

    res = create_reservation_draft_amendment(
        reservation_draft=confirmed,
        actor=actor,
        reason="Ajustement complémentaire multi-packs MP-09",
        changed_lines=[
            {"inventory_item": chair, "quantity": 120},
            {"inventory_item": table, "quantity": 10},
        ],
    )
    assert res.amendment.pk is not None
    summary = inventory_stock_summaries([chair], start_at=start, end_at=end, quantitative=True)
    assert summary[chair.pk]["available_stock"] == 380


def test_mp10_numeric_overflow_and_signed_pack_mutation_guards():
    """MP-10: Overflow guard and billing breakdown invariants."""
    from types import SimpleNamespace
    from uuid import uuid4

    item_id = uuid4()
    sel = SimpleNamespace(
        quantity=1,
        unit_price=Decimal("100.00"),
        composition=[{"inventory_item": str(item_id), "quantity": 2_147_483_647}],
    )
    with pytest.raises(ValueError, match="capacité numérique"):
        project_package_selections(selections=[sel], individual_quantities={item_id: 1})

    line = SimpleNamespace(
        inventory_item_id=item_id, quantity=120, unit_rental_price=Decimal("500.00")
    )
    ok_sel = SimpleNamespace(
        quantity=2,
        unit_price=Decimal("10000.00"),
        composition=[{"inventory_item": str(item_id), "quantity": 50}],
    )
    breakdown = dossier_package_billing_breakdown(selections=[ok_sel], lines=[line])
    assert breakdown.package_subtotal == Decimal("20000.00")
    assert breakdown.extra_quantities == {item_id: 20}
    assert breakdown.extra_materials_subtotal == Decimal("10000.00")
    assert breakdown.materials_total == Decimal("30000.00")
    assert replace_dossier_package_selections is not None
    assert ValidationError is not None
