import json
from datetime import timedelta
from hashlib import sha256
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.customers.models import Customer
from apps.documents.models import (
    ContractRevisionApplication,
    ContractRevisionProposal,
    DocumentInstance,
)
from apps.inventory.management.commands.audit_stock_sync import Command
from apps.inventory.models import InventoryAvailability, InventoryItem, InventoryStockMovement
from apps.material_package.models import MaterialPackage, MaterialPackageLine
from apps.reservations.models import ReservationDraft, ReservationDraftLine


@pytest.fixture
def audit_period():
    now = timezone.now()
    start, end = now + timedelta(days=1), now + timedelta(days=2)
    customer = Customer.objects.create(display_name="Synthetic customer")

    def item(**fields):
        return InventoryItem.objects.create(name="Synthetic reference", kind="article", **fields)

    def reserve(reference, quantity=None, *, orphan=False):
        draft = None
        if not orphan:
            draft = ReservationDraft.objects.create(
                customer=customer, start_at=start, end_at=end, status="confirmed"
            )
            if quantity is not None:
                ReservationDraftLine.objects.create(
                    reservation_draft=draft, inventory_item=reference, quantity=quantity
                )
        InventoryAvailability.objects.create(
            reservation_draft=draft,
            inventory_item=reference,
            start_at=start,
            end_at=end,
            status="reserved",
        )

    def decrease(reference, quantity):
        InventoryStockMovement.objects.create(
            inventory_item=reference,
            direction="outbound",
            movement_type="adjustment_out",
            quantity=quantity,
            effective_at=now,
            source_label="synthetic",
            notes="synthetic",
        )

    item()
    decrease(item(reported_inventory_quantity=1), 1)
    decrease(item(reported_inventory_quantity=1), 2)
    reserve(item(reported_inventory_quantity=10), 11)
    reserve(item(reported_inventory_quantity=10), 2)
    reserve(item(reported_inventory_quantity=10))
    reserve(item(reported_inventory_quantity=10), orphan=True)
    InventoryAvailability.objects.create(
        inventory_item=item(reported_inventory_quantity=10),
        start_at=start,
        end_at=end,
        status="blocked",
    )
    return now, end


@pytest.mark.django_db
def test_aggregate_stock_anomalies_without_writing(audit_period):
    with CaptureQueriesContext(connection) as statements:
        report = Command().collect(*audit_period)
    assert statements.captured_queries
    for entry in statements:
        sql = entry["sql"].lstrip().upper()
        assert sql.startswith("SELECT ") or (
            sql.startswith("DECLARE ") and " CURSOR " in sql and " FOR SELECT " in sql
        ), sql
    assert report["counts"] == {
        "references": 8,
        "zero_without_stock_evidence": 1,
        "zero_with_stock_evidence": 2,
        "negative_ledger_balance": 1,
        "reported_damage_exceeds_on_hand": 0,
        "returns_exceed_outbound": 0,
        "excess_commitment_references": 1,
        "off_on_difference_references": 1,
        "manual_blocked_rows": 1,
        "orphan_reserved_blocks": 1,
        "reserved_blocks_without_live_line": 1,
    }
    assert "Synthetic" not in json.dumps(report)


@pytest.mark.django_db(transaction=True)
def test_audit_command_reports_json_in_read_only_transaction(audit_period, monkeypatch):
    collect = Command.collect

    def check_snapshot(command, at, end):
        with connection.cursor() as cursor:
            cursor.execute("SHOW transaction_read_only")
            assert cursor.fetchone() == ("on",)
            cursor.execute("SHOW transaction_isolation")
            assert cursor.fetchone() == ("repeatable read",)
        return collect(command, at, end)

    monkeypatch.setattr(Command, "collect", check_snapshot)
    output = StringIO()
    with CaptureQueriesContext(connection) as statements:
        call_command("audit_stock_sync", days=2, commercial_summary=True, stdout=output)
    assert any("REPEATABLE READ, READ ONLY" in entry["sql"] for entry in statements)
    report = json.loads(output.getvalue())
    assert report["counts"]["references"] == 8
    assert report["commercial_counts"]["titan_dossiers"] == 3
    assert report["commercial_counts"]["hahitantsoa_dossiers"] == 0
    assert report["commercial_counts"]["dossier_payments"] == 0
    assert "Synthetic" not in output.getvalue()


@pytest.mark.django_db
def test_commercial_counts_report_metadata_anomalies_without_identity(audit_period):
    now, end = audit_period
    draft = ReservationDraft.objects.first()
    DocumentInstance.objects.create(
        reservation_draft=draft,
        customer=draft.customer,
        template_key="titan.proforma.v1",
        document_type="proforma",
        status="generated",
        valid_until=now - timedelta(days=1),
        pdf_generated_at=now - timedelta(days=2),
        customer_display_name="Synthetic private customer",
    )
    inactive = InventoryItem.objects.create(
        name="Synthetic inactive component", kind="article", is_active=False
    )
    package = MaterialPackage.objects.create(name="Synthetic pack")
    MaterialPackageLine.objects.create(package=package, inventory_item=inactive, quantity=2)
    MaterialPackageLine.objects.create(
        package=MaterialPackage.objects.create(name="Retired pack", is_active=False),
        inventory_item=inactive,
        quantity=1,
    )

    with CaptureQueriesContext(connection) as statements:
        report = Command().collect_commercial(now, end)

    assert all(entry["sql"].lstrip().upper().startswith("SELECT ") for entry in statements)
    assert report["titan_dossiers"] == 3
    assert report["reservation_documents"] == 1
    assert report["expired_proformas"] == 1
    assert report["generated_pdfs_without_recorded_hash"] == 1
    assert report["active_pack_lines_with_unavailable_component"] == 1
    assert "Synthetic" not in json.dumps(report)


def test_pdf_media_check_distinguishes_missing_unverified_and_mismatched(tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    (tmp_path / "valid.pdf").write_bytes(b"synthetic PDF")
    expected = sha256(b"synthetic PDF").hexdigest()

    assert Command.check_pdf_media(
        [
            ("valid.pdf", expected),
            ("valid.pdf", ""),
            ("valid.pdf", "b" * 64),
            ("missing.pdf", expected),
            ("", expected),
            ("../outside.pdf", expected),
        ]
    ) == {
        "verified": 1,
        "no_recorded_hash": 1,
        "missing_file": 1,
        "hash_mismatch": 1,
        "not_verified": 3,
    }


@pytest.mark.django_db
def test_signature_outbox_counts_exclusive_states(settings):
    from apps.signatures.outbox_store import outbox_schema_statement

    settings.TITANSIGN_SCHEMA = "audit_outbox_fixture"
    at = timezone.now()
    assert Command.collect_signature_outbox(at) == {"status": "table_absent"}
    with connection.cursor() as cursor:
        cursor.execute("CREATE SCHEMA audit_outbox_fixture")
        cursor.execute(outbox_schema_statement(settings.TITANSIGN_SCHEMA))
        cursor.execute(
            """
            INSERT INTO audit_outbox_fixture.titansign_finalization_outbox (
                event_id, tenant_id, request_id, revision_id,
                original_sha256, final_sha256, manifest_sha256,
                state, attempts, available_at, delivered_at
            )
            SELECT gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(),
                   repeat('a', 64), repeat('b', 64), repeat('c', 64), state, attempts,
                   %s + delay, CASE WHEN state = 'delivered' THEN CURRENT_TIMESTAMP END
            FROM (VALUES ('pending', 0, interval '0 seconds'),
                         ('pending', 2, interval '1 hour'),
                         ('quarantined', 5, interval '0 seconds'),
                         ('delivered', 1, interval '0 seconds'))
                AS samples(state, attempts, delay)
            """,
            [at],
        )
    assert Command.collect_signature_outbox(at) == {
        "status": "verified",
        "waiting": 1,
        "retrying": 1,
        "quarantined": 1,
        "delivered": 1,
        "pending_due": 1,
        "pending_deferred": 1,
    }


@pytest.mark.django_db
def test_payment_receipt_owner_check(audit_period):
    from apps.payments.models import Payment

    draft, other = ReservationDraft.objects.order_by("pk")[:2]
    for owner in (draft, other):
        receipt = DocumentInstance.objects.create(
            reservation_draft=owner, template_key="titan.payment_receipt.v1"
        )
        Payment.objects.create(
            reservation_draft=draft,
            receipt_document=receipt,
            payment_kind="deposit",
            payment_method="cash",
            amount=10,
        )
    report = Command().collect_commercial(*audit_period)
    assert report["dossier_payments"] == 2
    assert report["payment_receipts_with_mismatched_owner"] == 1


@pytest.mark.django_db
def test_commercial_summary_preserves_revision_link_guard(audit_period, django_user_model):
    from uuid import uuid4

    draft, other = ReservationDraft.objects.order_by("pk")[:2]
    actor = django_user_model.objects.create_user(username="Synthetic audit operator")
    original = ContractRevisionProposal.objects.create(
        reservation_draft=draft,
        revision_number=1,
        canonical_content=b"fixture",
        content_sha256="a" * 64,
        created_by=actor,
    )
    alternative = ContractRevisionProposal.objects.create(
        reservation_draft=draft,
        revision_number=1,
        canonical_content=b"alternative",
        content_sha256="b" * 64,
        created_by=actor,
    )
    amended = ContractRevisionProposal.objects.create(
        reservation_draft=draft,
        revision_number=2,
        predecessor=alternative,
        canonical_content=b"amendment",
        content_sha256="c" * 64,
        created_by=actor,
    )
    receipt = ContractRevisionApplication.objects.create(
        reservation_draft=draft,
        proposal=original,
        revision_number=1,
        operation_id=uuid4(),
        provider="synthetic",
        proof_id="original",
        signed_pdf_sha256="d" * 64,
        applied_by=actor,
    )
    with (
        pytest.raises(IntegrityError, match="Application must extend the same dossier"),
        transaction.atomic(),
    ):
        ContractRevisionApplication.objects.create(
            reservation_draft=other,
            proposal=amended,
            predecessor_application=receipt,
            revision_number=2,
            operation_id=uuid4(),
            provider="synthetic",
            proof_id="amended",
            signed_pdf_sha256="e" * 64,
            applied_by=actor,
        )

    report = Command().collect_commercial(*audit_period)
    assert report["contract_revision_proposals"] == 3
    assert report["contract_revision_proposals_without_application"] == 2
    assert report["contract_application_receipts"] == 1
    assert report["contract_application_receipts_with_inconsistent_link"] == 0


@pytest.mark.django_db
def test_audit_detects_amount_mismatch_underallocated_pack_and_payment_on_active_revision(
    audit_period, django_user_model
):
    from decimal import Decimal

    from apps.documents.models import PreconfirmationContractRevision
    from apps.material_package.models import DossierPackageSelection
    from apps.payments.models import Payment

    now, end = audit_period
    actor = django_user_model.objects.create_user(username="lot-d-auditor")
    draft = ReservationDraft.objects.first()
    # Force a contract amount mismatch without mutating historical data via audit
    ReservationDraft.objects.filter(pk=draft.pk).update(total_amount=Decimal("999999.00"))
    item = InventoryItem.objects.create(name="Pack comp", kind="article")
    pack = MaterialPackage.objects.create(name="Audit Pack", price=Decimal("100.00"))
    DossierPackageSelection.objects.create(
        reservation_draft=draft,
        package=pack,
        quantity=2,
        unit_price=Decimal("100.00"),
        package_name="Audit Pack",
        composition=[{"inventory_item": str(item.pk), "quantity": 100}],
    )
    doc = DocumentInstance.objects.create(
        reservation_draft=draft, template_key="titan.material_contract.v1", status="generated"
    )
    PreconfirmationContractRevision.objects.create(
        predecessor_document=doc,
        requested_by=actor,
        reason="En attente",
        previous_terms={},
        requested_lines={str(item.pk): 10},
    )
    Payment.objects.create(
        reservation_draft=draft,
        payment_kind="deposit",
        payment_method="cash",
        amount=Decimal("50.00"),
    )

    with CaptureQueriesContext(connection) as statements:
        report = Command().collect_commercial(now, end)

    assert all(entry["sql"].lstrip().upper().startswith("SELECT ") for entry in statements)
    assert report["contract_vs_projected_mismatch_dossiers"] >= 1
    assert report["dossier_package_selections_count"] == 1
    assert report["dossier_package_underallocated_dossiers"] == 1
    assert report["payments_on_active_preconfirmation_revision"] == 1
    assert report["preconfirmation_active"] == 1
    assert report["preconfirmation_issued_unapplied"] == 0
    assert report["preconfirmation_applied"] == 0
