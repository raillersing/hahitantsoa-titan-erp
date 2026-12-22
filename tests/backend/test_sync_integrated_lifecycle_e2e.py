"""Real integrated end-to-end SYNC qualification (Titan & Hahitantsoa) without synthetic receipts.

Exercises the full production lifecycle:
1. Dossier creation + real V1 contract proposal, scan review, and application.
2. Real payments, confirmation, and automatic final invoice posting.
3. Real handover passation dispatch and stock issue.
4. Explicit corrective amendment preparation (F01) while standard guards stay enforced.
5. Distinct reviewer scan approval and real V2 application.
6. Financial & logistics corrections including explicit corrective return validation (F04).
7. Real V3 application superseding obsolete pending V2 refund obligation (F02) + invoice
   regularization gate before complementary outbound (F03).
8. Replay, rollback, real multi-threaded V3-vs-V2-refund concurrency, and final closeout.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from importlib.util import find_spec
from threading import Barrier
from uuid import uuid4

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.db import close_old_connections, connections, transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.billing.amendment_projection import project_amendment_finance
from apps.billing.amendment_settlement import (
    AMENDMENT_DOCUMENT_GENERATION_FAILED,
    issue_amendment_credit_note,
    issue_amendment_invoice_correction,
)
from apps.billing.models import (
    BillingCreditNote,
    BillingInvoice,
    BillingInvoiceSourceKind,
    BillingInvoiceStatus,
    BillingRefundObligation,
    BillingRefundObligationStatus,
)
from apps.billing.services import (
    REFUND_OBLIGATION_SUPERSEDED,
    BillingLifecycleError,
    cancel_credit_note,
    execute_billing_refund_obligation,
    issue_billing_invoice_for_excess_receivable,
    settle_billing_invoice,
)
from apps.customers.models import Customer
from apps.documents.contract_hahitantsoa_amendment import (
    apply_hahitantsoa_approved_amendment,
    prepare_hahitantsoa_corrective_amendment,
    prepare_hahitantsoa_signed_amendment,
)
from apps.documents.contract_initial_application import apply_initial_approved_paper_contract
from apps.documents.contract_revision_binding import prepare_initial_contract_proposal
from apps.documents.contract_scan_review import review_paper_contract_scan
from apps.documents.contract_titan_amendment import (
    apply_titan_approved_amendment,
    prepare_titan_corrective_amendment,
    prepare_titan_signed_amendment,
)
from apps.documents.models import ContractRevisionApplication, DocumentInstance, UploadedAttachment
from apps.documents.pdf import DocumentPDFGenerationError, DocumentPDFGenerator
from apps.documents.runtime import generate_document_instance_html
from apps.documents.services import (
    create_document_instance_from_hahitantsoa_event_draft,
    create_document_instance_from_reservation_draft,
    generate_document_instance_pdf,
)
from apps.hahitantsoa.closeout import (
    HahitantsoaCloseoutValidationError,
    closeout_hahitantsoa_event_draft,
    validate_hahitantsoa_event_closeable,
)
from apps.hahitantsoa.models import (
    HahitantsoaEventDraft,
    HahitantsoaEventDraftAmendmentRequestLine,
    HahitantsoaEventDraftLine,
)
from apps.hahitantsoa.services import (
    confirm_hahitantsoa_event_draft,
    create_hahitantsoa_event_draft_amendment_request,
)
from apps.inventory.models import (
    InventoryDamageLossExcessReceivable,
    InventoryDamageLossSettlement,
    InventoryDamageLossSettlementExecution,
    InventoryDamageLossSettlementExecutionStatus,
    InventoryDamageLossSettlementStatus,
    InventoryItem,
    InventoryStockMovement,
    InventoryStockMovementType,
)
from apps.inventory.services import (
    create_inventory_return_operation,
    get_current_inventory_stock,
    validate_inventory_return_operation,
)
from apps.logistics.amendment_corrections import (
    AMENDMENT_LOGISTICS_DELIVERY_NOTE_FAILED,
    AMENDMENT_LOGISTICS_DOCUMENT_PDF_MISSING,
    AMENDMENT_LOGISTICS_DOCUMENT_REVISION_MISMATCH,
    AMENDMENT_LOGISTICS_INVOICE_REGULARIZATION_REQUIRED,
    AMENDMENT_LOGISTICS_OPEN_INVOICE_UNSETTLED,
    AMENDMENT_LOGISTICS_REQUIRES_FULL_PAYMENT,
    AMENDMENT_LOGISTICS_RETURN_DETAILS_REQUIRED,
    execute_complementary_outbound_for_amendment,
    execute_corrective_return_for_amendment,
)
from apps.logistics.models import (
    LogisticsEvent,
    LogisticsEventStatus,
    LogisticsEventType,
    LogisticsOperationKind,
)
from apps.logistics.services import (
    LogisticsServiceError,
    add_item_line_to_logistics_event,
    complete_handover_passation,
    create_logistics_event,
    transition_logistics_event_status,
)
from apps.payments.models import Payment, PaymentKind, PaymentMethod
from apps.payments.services import reconcile_payment, record_confirmed_deposit
from apps.reservations.closeout import (
    ReservationCloseoutError,
    closeout_reservation_draft,
    validate_reservation_closeable,
)
from apps.reservations.confirmation import ReservationLifecycleStateError, confirm_reservation_draft
from apps.reservations.models import ReservationDraft, ReservationDraftLine

pytestmark = pytest.mark.django_db


class _DeterministicTestPDFGenerator(DocumentPDFGenerator):
    """Fallback only when WeasyPrint is absent locally; CI always uses WeasyPrintPDFGenerator."""

    def generate_pdf(self, html_content: str) -> bytes:
        digest = sha256(html_content.encode("utf-8")).hexdigest().encode("ascii")
        return (
            b"%PDF-1.4\n"
            b"% deterministic-test-pdf:" + digest + b"\n"
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>\nendobj\n"
            b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"
        )


def _upload_and_approve_scan(
    *, scope: str, draft, owner: dict, proposal, actor, reviewer, label: str
):
    """Upload a distinct signed scan PDF and obtain distinct-reviewer approval."""
    signed_bytes = f"%PDF-1.7\nsigned scan fixture {label} {proposal.pk}\n%%EOF".encode()
    attachment = UploadedAttachment(
        **owner,
        customer=draft.customer,
        category="other",
        original_name=f"{label}.pdf",
        content_type="application/pdf",
        size_bytes=len(signed_bytes),
        sha256=sha256(signed_bytes).hexdigest(),
        created_by=actor,
        updated_by=actor,
    )
    attachment.file.save(f"{label}-{uuid4().hex[:6]}.pdf", ContentFile(signed_bytes), save=False)
    attachment.save()
    return review_paper_contract_scan(
        scope=scope,
        dossier_id=draft.pk,
        proposal_id=proposal.pk,
        attachment_id=attachment.pk,
        expected_scan_sha256=attachment.sha256,
        expected_proposal_sha256=proposal.content_sha256,
        approved=True,
        compared_all_pages=True,
        signer_identity_checked=True,
        review_note=f"Approved {label} by distinct reviewer.",
        actor=reviewer,
    )


def _setup_v1_paid_invoiced_dispatched(
    *, scope: str, actor, reviewer, tmp_path, monkeypatch, settings
):
    """Steps 1-3: Create dossier, apply real V1, pay 1M, post final invoice, and dispatch stock."""
    storage = FileSystemStorage(location=str(tmp_path))
    monkeypatch.setattr("apps.documents.runtime.default_storage", storage)
    monkeypatch.setattr("django.core.files.storage.default_storage", storage)
    if find_spec("weasyprint") is not None:
        settings.DOCUMENT_PDF_GENERATOR_CLASS = "apps.documents.pdf.WeasyPrintPDFGenerator"
    else:
        settings.DOCUMENT_PDF_GENERATOR_CLASS = f"{__name__}._DeterministicTestPDFGenerator"

    customer = Customer.objects.create(
        display_name=f"E2E Client {scope}",
        email=f"e2e-{scope}@example.test",
        created_by=actor,
    )
    chairs = InventoryItem.objects.create(
        name=f"Chaise-{scope}-{uuid4().hex[:4]}",
        code=f"CH-{uuid4().hex[:6].upper()}",
        kind="material",
        reported_inventory_quantity=50,
        rental_price=Decimal("50000.00"),
        is_active=True,
        created_by=actor,
        updated_by=actor,
    )
    tables = InventoryItem.objects.create(
        name=f"Table-{scope}-{uuid4().hex[:4]}",
        code=f"TB-{uuid4().hex[:6].upper()}",
        kind="material",
        reported_inventory_quantity=30,
        rental_price=Decimal("50000.00"),
        is_active=True,
        created_by=actor,
        updated_by=actor,
    )
    # Choose a future weekday at 10:00 local time so Titan operating hours & non-Sunday rules pass
    base_day = (timezone.localtime(timezone.now()) + timedelta(days=5)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    while base_day.weekday() == 6:  # Sunday
        base_day += timedelta(days=1)
    start = base_day
    end = start + timedelta(hours=8)

    if scope == "titan":
        # 20 chairs * 50,000 = 1,000,000 Ar
        initial_chairs = 20
        draft = ReservationDraft.objects.create(
            customer=customer,
            start_at=start,
            end_at=end,
            subtotal_amount=Decimal("1000000.00"),
            total_amount=Decimal("1000000.00"),
            required_deposit_amount=Decimal("250000.00"),
            created_by=actor,
        )
        ReservationDraftLine.objects.create(
            reservation_draft=draft,
            inventory_item=chairs,
            quantity=initial_chairs,
            unit_rental_price=Decimal("50000.00"),
            created_by=actor,
        )
        owner = {"reservation_draft": draft}
    else:
        # space 500,000 + 10 chairs * 50,000 = 1,000,000 Ar
        initial_chairs = 10
        draft = HahitantsoaEventDraft.objects.create(
            customer=customer,
            event_name=f"Gala E2E {uuid4().hex[:4]}",
            rental_type="logistics",
            space_rental_amount=Decimal("500000.00"),
            logistics_amount=Decimal("500000.00"),
            total_amount=Decimal("1000000.00"),
            required_deposit_amount=Decimal("250000.00"),
            start_at=start,
            end_at=end,
            created_by=actor,
        )
        HahitantsoaEventDraftLine.objects.create(
            event_draft=draft,
            inventory_item=chairs,
            quantity=initial_chairs,
            unit_rental_price=Decimal("50000.00"),
            created_by=actor,
        )
        owner = {"hahitantsoa_event_draft": draft}

    # Step 1: Real V1 proposal, scan review by distinct reviewer, and real application
    v1_proposal = prepare_initial_contract_proposal(scope=scope, dossier_id=draft.pk, actor=actor)
    v1_review = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=v1_proposal,
        actor=actor,
        reviewer=reviewer,
        label="v1-initial",
    )
    v1_receipt = apply_initial_approved_paper_contract(
        scope=scope,
        dossier_id=draft.pk,
        proposal_id=v1_proposal.pk,
        review_id=v1_review.pk,
        operation_id=uuid4(),
        actor=actor,
    )
    assert v1_receipt.revision_number == 1
    draft.refresh_from_db()
    assert draft.contract_signed_at is not None

    # Step 2: Real deposit, confirmation, balance payment, and real final invoice posting
    record_confirmed_deposit(
        actor=actor,
        payment_method=PaymentMethod.CASH,
        amount=Decimal("250000.00"),
        idempotency_key=f"e2e-dep-{draft.pk}",
        payment_kind=PaymentKind.DEPOSIT,
        **owner,
    )
    draft.refresh_from_db()
    if draft.status != "confirmed":
        if scope == "titan":
            confirm_reservation_draft(reservation_draft=draft, actor=actor)
        else:
            confirm_hahitantsoa_event_draft(event_draft=draft, actor=actor)
        draft.refresh_from_db()
    assert draft.status == "confirmed"

    record_confirmed_deposit(
        actor=actor,
        payment_method=PaymentMethod.CASH,
        amount=Decimal("750000.00"),
        idempotency_key=f"e2e-bal-{draft.pk}",
        payment_kind=PaymentKind.BALANCE,
        **owner,
    )
    if scope == "titan":
        inv_doc = create_document_instance_from_reservation_draft(
            reservation_draft=draft, template_key="titan.invoice.v1", actor=actor
        )
    else:
        inv_doc = create_document_instance_from_hahitantsoa_event_draft(
            event_draft=draft, template_key="hahitantsoa.invoice.v1", actor=actor
        )
    inv_doc = generate_document_instance_html(
        document_instance=inv_doc, actor=actor
    ).document_instance
    generate_document_instance_pdf(document_instance=inv_doc, actor=actor)
    v1_invoice = BillingInvoice.objects.get(
        **owner, source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT
    )
    assert v1_invoice.invoice_status == BillingInvoiceStatus.SETTLED
    assert v1_invoice.amount == Decimal("1000000.00")

    # Step 3: Real handover dispatch -> delivery note PDF + OUTBOUND_DELIVERY stock issue
    event = create_logistics_event(
        actor=actor,
        event_type=LogisticsEventType.HANDOVER,
        operation=LogisticsOperationKind.OUTBOUND,
        scheduled_at=start - timedelta(hours=1),
        signature_required=True,
        **owner,
    )
    add_item_line_to_logistics_event(
        actor=actor, event=event, inventory_item=chairs, quantity=initial_chairs
    )
    event = transition_logistics_event_status(
        actor=actor,
        event=event,
        new_status=LogisticsEventStatus.DISPATCHED,
    )
    event = transition_logistics_event_status(
        actor=actor,
        event=event,
        new_status=LogisticsEventStatus.COMPLETED,
        executed_at=timezone.now(),
    )
    event, delivery_note = complete_handover_passation(actor=actor, event=event)
    assert delivery_note.pdf_generated_at is not None
    with transaction.atomic():
        assert get_current_inventory_stock(inventory_item_id=chairs.id) == 50 - initial_chairs

    return {
        "draft": draft,
        "owner": owner,
        "chairs": chairs,
        "tables": tables,
        "initial_chairs": initial_chairs,
        "v1_receipt": v1_receipt,
        "v1_invoice": v1_invoice,
        "v1_delivery_note": delivery_note,
        "storage": storage,
    }


def _prepare_hahitantsoa_request(
    *, draft, actor, reason: str, lines: list[tuple[InventoryItem, int]], corrective: bool
):
    req_res = create_hahitantsoa_event_draft_amendment_request(
        event_draft=draft,
        actor=actor,
        reason=reason,
        notes=reason,
        corrective=corrective,
    )
    req = req_res.amendment_request
    for item, qty in lines:
        HahitantsoaEventDraftAmendmentRequestLine.objects.create(
            amendment_request=req,
            inventory_item=item,
            quantity=qty,
            created_by=actor,
            updated_by=actor,
        )
    return req


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_real_integrated_sync_lifecycle_v1_v2_v3_and_closeout(
    scope, tmp_path, monkeypatch, settings, django_user_model, django_assert_num_queries
):
    actor = django_user_model.objects.create_user(
        username=f"e2e-op-{scope}-{uuid4().hex[:5]}", is_staff=True
    )
    reviewer = django_user_model.objects.create_user(
        username=f"e2e-rev-{scope}-{uuid4().hex[:5]}", is_staff=True
    )
    ctx = _setup_v1_paid_invoiced_dispatched(
        scope=scope,
        actor=actor,
        reviewer=reviewer,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        settings=settings,
    )
    draft = ctx["draft"]
    owner = ctx["owner"]
    chairs = ctx["chairs"]
    tables = ctx["tables"]
    initial_chairs = ctx["initial_chairs"]
    v1_invoice = ctx["v1_invoice"]
    v1_invoice_doc = v1_invoice.document_instance
    v1_invoice_pdf_checksum = v1_invoice_doc.pdf_content_checksum
    v1_dn = ctx["v1_delivery_note"]
    v1_dn_pdf_checksum = v1_dn.pdf_content_checksum
    storage = ctx["storage"]

    # Step 4 (F01): Standard non-corrective amendment MUST remain blocked after billing/dispatch
    v2_chairs_qty = initial_chairs - 4  # -200,000 Ar -> 800,000 Ar
    if scope == "titan":
        v2_req = {
            "reason": "Réduction 4 chaises après livraison",
            "notes": "Avenant correctif V2",
            "lines": [
                {"inventory_item_id": str(chairs.pk), "quantity": v2_chairs_qty, "notes": ""}
            ],
        }
        with pytest.raises(ValueError, match="not eligible"):
            prepare_titan_signed_amendment(dossier_id=draft.pk, request=v2_req, actor=actor)
        v2_proposal = prepare_titan_corrective_amendment(
            dossier_id=draft.pk, request=v2_req, actor=actor
        )
    else:
        v2_req_obj = _prepare_hahitantsoa_request(
            draft=draft,
            actor=actor,
            reason="Réduction 4 chaises après livraison",
            lines=[(chairs, v2_chairs_qty)],
            corrective=True,
        )
        with pytest.raises(ValueError, match="not eligible"):
            prepare_hahitantsoa_signed_amendment(
                dossier_id=draft.pk, request_id=v2_req_obj.pk, actor=actor
            )
        v2_proposal = prepare_hahitantsoa_corrective_amendment(
            dossier_id=draft.pk, request_id=v2_req_obj.pk, actor=actor
        )

    # Step 5: Distinct reviewer approves V2 scan + real V2 application + idempotent replay
    v2_review = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=v2_proposal,
        actor=actor,
        reviewer=reviewer,
        label="v2-corrective",
    )
    v2_op_id = uuid4()
    if scope == "titan":
        v2_receipt = apply_titan_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_proposal.pk,
            review_id=v2_review.pk,
            operation_id=v2_op_id,
            actor=actor,
        )
        v2_replay = apply_titan_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_proposal.pk,
            review_id=v2_review.pk,
            operation_id=v2_op_id,
            actor=actor,
        )
    else:
        v2_receipt = apply_hahitantsoa_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_proposal.pk,
            review_id=v2_review.pk,
            operation_id=v2_op_id,
            actor=actor,
        )
        v2_replay = apply_hahitantsoa_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_proposal.pk,
            review_id=v2_review.pk,
            operation_id=v2_op_id,
            actor=actor,
        )
    assert v2_receipt.revision_number == 2
    assert v2_replay.pk == v2_receipt.pk
    draft.refresh_from_db()
    assert draft.total_amount == Decimal("800000.00")

    v2_obligation = BillingRefundObligation.objects.get(contract_revision_application=v2_receipt)
    assert v2_obligation.status == BillingRefundObligationStatus.PENDING
    assert v2_obligation.refund_amount == Decimal("200000.00")

    # Step 6: F04 explicit return validation + corrective return + V2 credit note
    with pytest.raises(LogisticsServiceError) as exc_f04:
        execute_corrective_return_for_amendment(
            scope=scope, dossier_id=draft.pk, application_id=v2_receipt.pk, actor=actor
        )
    assert exc_f04.value.code == AMENDMENT_LOGISTICS_RETURN_DETAILS_REQUIRED
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 50 - initial_chairs

    ret_res = execute_corrective_return_for_amendment(
        scope=scope,
        dossier_id=draft.pk,
        application_id=v2_receipt.pk,
        actor=actor,
        lines=[
            {
                "inventory_item_id": chairs.id,
                "conforming_quantity": 4,
                "breakage_quantity": 0,
                "notes": "4 chaises conformes reprises sur avenant V2",
            }
        ],
    )
    assert ret_res.return_operation is not None
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 50 - initial_chairs + 4

    v2_corr = issue_amendment_invoice_correction(
        invoice_id=v1_invoice.pk, application_id=v2_receipt.pk, actor=actor
    )
    assert v2_corr.direction == "downward"
    assert v2_corr.credit_note is not None
    assert v2_corr.credit_note.amount == Decimal("200000.00")
    assert v2_corr.credit_note.document_instance is not None
    assert v2_corr.credit_note.document_instance.effective_contract_application_id == v2_receipt.pk
    assert storage.exists(v2_corr.credit_note.document_instance.pdf_storage_path)
    assert v2_corr.refund_obligation.pk == v2_obligation.pk
    # Historical V1 invoice PDF & checksum remain strictly untouched
    v1_invoice_doc.refresh_from_db()
    assert v1_invoice_doc.pdf_content_checksum == v1_invoice_pdf_checksum

    # Step 7 (F02 + F03): V3 restores total to 1,000,000 (+4 tables) BEFORE executing V2 refund!
    if scope == "titan":
        v3_req = {
            "reason": "Ajout 4 tables après avenant V2",
            "notes": "Avenant correctif V3",
            "lines": [
                {"inventory_item_id": str(chairs.pk), "quantity": v2_chairs_qty, "notes": ""},
                {"inventory_item_id": str(tables.pk), "quantity": 4, "notes": ""},
            ],
        }
        v3_proposal = prepare_titan_corrective_amendment(
            dossier_id=draft.pk, request=v3_req, actor=actor
        )
    else:
        v3_req_obj = _prepare_hahitantsoa_request(
            draft=draft,
            actor=actor,
            reason="Ajout 4 tables après avenant V2",
            lines=[(chairs, v2_chairs_qty), (tables, 4)],
            corrective=True,
        )
        v3_proposal = prepare_hahitantsoa_corrective_amendment(
            dossier_id=draft.pk, request_id=v3_req_obj.pk, actor=actor
        )
    v3_review = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=v3_proposal,
        actor=actor,
        reviewer=reviewer,
        label="v3-corrective",
    )
    if scope == "titan":
        v3_receipt = apply_titan_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v3_proposal.pk,
            review_id=v3_review.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    else:
        v3_receipt = apply_hahitantsoa_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v3_proposal.pk,
            review_id=v3_review.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    assert v3_receipt.revision_number == 3
    draft.refresh_from_db()
    assert draft.total_amount == Decimal("1000000.00")

    # F02: V2's 200k obligation MUST now be SUPERSEDED, audited, and impossible to execute!
    v2_obligation.refresh_from_db()
    assert v2_obligation.status == BillingRefundObligationStatus.SUPERSEDED
    assert v2_obligation.superseded_by_application_id == v3_receipt.pk
    assert v2_obligation.superseded_at is not None
    assert (
        BillingRefundObligation.objects.filter(contract_revision_application=v3_receipt).count()
        == 0
    )
    with pytest.raises(BillingLifecycleError) as exc_sup:
        execute_billing_refund_obligation(obligation=v2_obligation, actor=actor)
    assert exc_sup.value.code == REFUND_OBLIGATION_SUPERSEDED
    assert Payment.objects.filter(**owner, payment_kind=PaymentKind.REFUND).count() == 0

    with django_assert_num_queries(1):
        proj_v3 = project_amendment_finance(draft=draft, proposed_total=Decimal("1000000.00"))
    assert proj_v3["requires_review"] is False
    assert proj_v3["commercial_net"] == Decimal("1000000.00")
    assert proj_v3["pending_billing_refunds"] == Decimal("0.00")
    assert proj_v3["projected_overpayment"] == Decimal("0.00")

    # F03: Complementary outbound (+4 tables) MUST fail while net invoiced (800k) < V3 (1M)!
    moves_before = InventoryStockMovement.objects.filter(**owner).count()
    events_before = LogisticsEvent.objects.filter(**owner).count()
    with pytest.raises(LogisticsServiceError) as exc_f03:
        execute_complementary_outbound_for_amendment(
            scope=scope, dossier_id=draft.pk, application_id=v3_receipt.pk, actor=actor
        )
    assert exc_f03.value.code == AMENDMENT_LOGISTICS_INVOICE_REGULARIZATION_REQUIRED
    assert InventoryStockMovement.objects.filter(**owner).count() == moves_before
    assert LogisticsEvent.objects.filter(**owner).count() == events_before
    assert get_current_inventory_stock(inventory_item_id=tables.id) == 30

    # Regularize invoicing by cancelling V2's unrefunded credit note -> net invoiced = 1,000,000 Ar
    cancel_credit_note(
        credit_note=v2_corr.credit_note,
        actor=actor,
        notes="Annulation avoir non remboursé suite à V3",
    )
    assert BillingCreditNote.objects.filter(invoice=v1_invoice, status="cancelled").count() == 1

    # Now complementary outbound (+4 tables) SUCCEEDS, emits complementary delivery note,
    # links movements to it, preserves V1 delivery note PDF, and replays idempotently
    out_res = execute_complementary_outbound_for_amendment(
        scope=scope, dossier_id=draft.pk, application_id=v3_receipt.pk, actor=actor
    )
    assert out_res.replayed is False
    assert out_res.delivery_note_document is not None
    assert out_res.delivery_note_document.pk != v1_dn.pk
    assert out_res.delivery_note_document.effective_contract_application_id == v3_receipt.pk
    assert storage.exists(out_res.delivery_note_document.pdf_storage_path)
    assert out_res.logistics_event.document_instance_id == out_res.delivery_note_document.pk
    # The complementary BL must describe only this dispatch, not the entire contract.
    with storage.open(out_res.delivery_note_document.storage_path, "rb") as artifact:
        complementary_html = artifact.read().decode("utf-8")
    assert tables.name in complementary_html
    assert chairs.name not in complementary_html
    assert "<td>004</td>" in complementary_html
    assert list(
        out_res.logistics_event.item_lines.values_list("inventory_item_id", "quantity")
    ) == [(tables.pk, 4)]

    assert all(
        m.document_instance_id == out_res.delivery_note_document.pk for m in out_res.stock_movements
    )
    v1_dn.refresh_from_db()
    assert v1_dn.pdf_content_checksum == v1_dn_pdf_checksum
    assert get_current_inventory_stock(inventory_item_id=tables.id) == 26
    out_replay = execute_complementary_outbound_for_amendment(
        scope=scope, dossier_id=draft.pk, application_id=v3_receipt.pk, actor=actor
    )
    assert out_replay.replayed is True
    assert out_replay.logistics_event.pk == out_res.logistics_event.pk
    assert out_replay.delivery_note_document.pk == out_res.delivery_note_document.pk
    assert get_current_inventory_stock(inventory_item_id=tables.id) == 26

    # Step 8: Return all remaining units (v2_chairs_qty chairs + 4 tables), then closeout!
    final_ret = create_inventory_return_operation(
        actor=actor,
        notes="Retour final intégral fin d'événement",
        idempotency_key=f"final-ret-{draft.pk}",
        lines=[
            {
                "inventory_item_id": chairs.id,
                "expected_quantity": v2_chairs_qty,
                "conforming_quantity": v2_chairs_qty,
                "breakage_quantity": 0,
            },
            {
                "inventory_item_id": tables.id,
                "expected_quantity": 4,
                "conforming_quantity": 4,
                "breakage_quantity": 0,
            },
        ],
        **owner,
    )
    validate_inventory_return_operation(return_operation=final_ret, actor=actor)
    assert get_current_inventory_stock(inventory_item_id=chairs.id) == 50
    assert get_current_inventory_stock(inventory_item_id=tables.id) == 30

    if scope == "titan":
        closeout = closeout_reservation_draft(reservation_draft=draft, actor=actor)
        assert closeout.closeout_status == "closed"
        # Closed dossier MUST reject any further corrective amendment (F01 invariant!)
        with pytest.raises(ValueError, match="not eligible"):
            prepare_titan_corrective_amendment(
                dossier_id=draft.pk,
                request={
                    "reason": "Tentative post-clôture",
                    "notes": "",
                    "lines": [
                        {
                            "inventory_item_id": str(chairs.pk),
                            "quantity": v2_chairs_qty,
                            "notes": "",
                        }
                    ],
                },
                actor=actor,
            )
    else:
        closeout = closeout_hahitantsoa_event_draft(event_draft=draft, actor=actor)
        assert closeout.closeout_status == "closed"
        with pytest.raises(ReservationLifecycleStateError, match="event_already_closed"):
            _prepare_hahitantsoa_request(
                draft=draft,
                actor=actor,
                reason="Tentative post-clôture",
                lines=[(chairs, v2_chairs_qty)],
                corrective=True,
            )


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_real_integrated_upward_amendment_f03_payment_and_supplementary_invoice_gate(
    scope, tmp_path, monkeypatch, settings, django_user_model
):
    """F03 end-to-end: upward corrective amendment requires payment AND supplementary invoice."""
    actor = django_user_model.objects.create_user(
        username=f"e2e-up-{scope}-{uuid4().hex[:5]}", is_staff=True
    )
    reviewer = django_user_model.objects.create_user(
        username=f"e2e-up-rev-{scope}-{uuid4().hex[:5]}", is_staff=True
    )
    ctx = _setup_v1_paid_invoiced_dispatched(
        scope=scope,
        actor=actor,
        reviewer=reviewer,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        settings=settings,
    )
    draft = ctx["draft"]
    owner = ctx["owner"]
    chairs = ctx["chairs"]
    tables = ctx["tables"]
    initial_chairs = ctx["initial_chairs"]
    v1_invoice = ctx["v1_invoice"]

    # Upward V2: add 4 tables (+200,000 Ar -> 1,200,000 Ar total)
    if scope == "titan":
        v2_req = {
            "reason": "Ajout 4 tables après dispatch",
            "notes": "Correctif hausse",
            "lines": [
                {"inventory_item_id": str(chairs.pk), "quantity": initial_chairs, "notes": ""},
                {"inventory_item_id": str(tables.pk), "quantity": 4, "notes": ""},
            ],
        }
        v2_proposal = prepare_titan_corrective_amendment(
            dossier_id=draft.pk, request=v2_req, actor=actor
        )
    else:
        v2_req_obj = _prepare_hahitantsoa_request(
            draft=draft,
            actor=actor,
            reason="Ajout 4 tables après dispatch",
            lines=[(chairs, initial_chairs), (tables, 4)],
            corrective=True,
        )
        v2_proposal = prepare_hahitantsoa_corrective_amendment(
            dossier_id=draft.pk, request_id=v2_req_obj.pk, actor=actor
        )
    v2_review = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=v2_proposal,
        actor=actor,
        reviewer=reviewer,
        label="v2-upward",
    )
    if scope == "titan":
        v2_receipt = apply_titan_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_proposal.pk,
            review_id=v2_review.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    else:
        v2_receipt = apply_hahitantsoa_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_proposal.pk,
            review_id=v2_review.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    draft.refresh_from_db()
    assert draft.total_amount == Decimal("1200000.00")

    # 1. Blocked before extra payment (0 movements created)
    moves_before = InventoryStockMovement.objects.filter(**owner).count()
    with pytest.raises(LogisticsServiceError) as exc_pay:
        execute_complementary_outbound_for_amendment(
            scope=scope, dossier_id=draft.pk, application_id=v2_receipt.pk, actor=actor
        )
    assert exc_pay.value.code == AMENDMENT_LOGISTICS_REQUIRES_FULL_PAYMENT
    assert InventoryStockMovement.objects.filter(**owner).count() == moves_before

    # 2. Client pays extra 200,000 Ar, but invoice is NOT yet regularized -> still blocked!
    extra_pay = record_confirmed_deposit(
        actor=actor,
        payment_method=PaymentMethod.CASH,
        amount=Decimal("200000.00"),
        idempotency_key=f"e2e-extra-{draft.pk}",
        payment_kind=PaymentKind.BALANCE,
        **owner,
    ).payment
    with pytest.raises(LogisticsServiceError) as exc_inv:
        execute_complementary_outbound_for_amendment(
            scope=scope, dossier_id=draft.pk, application_id=v2_receipt.pk, actor=actor
        )
    assert exc_inv.value.code == AMENDMENT_LOGISTICS_INVOICE_REGULARIZATION_REQUIRED
    assert InventoryStockMovement.objects.filter(**owner).count() == moves_before

    # 3. Issue supplementary corrective invoice (OPEN) with real PDF bound to V2 ->
    # STILL blocked until settled, while V1 invoice PDF/checksum stay intact!
    v1_invoice_doc = v1_invoice.document_instance
    v1_invoice_checksum = v1_invoice_doc.pdf_content_checksum
    storage = ctx["storage"]

    corr = issue_amendment_invoice_correction(
        invoice_id=v1_invoice.pk, application_id=v2_receipt.pk, actor=actor
    )
    assert corr.direction == "upward"
    assert corr.correction_invoice is not None
    assert corr.correction_invoice.amount == Decimal("200000.00")
    assert corr.correction_invoice.number
    assert corr.correction_invoice.document_instance is not None
    assert (
        corr.correction_invoice.document_instance.effective_contract_application_id == v2_receipt.pk
    )
    assert storage.exists(corr.correction_invoice.document_instance.pdf_storage_path)
    v1_invoice_doc.refresh_from_db()
    assert v1_invoice_doc.pdf_content_checksum == v1_invoice_checksum

    with pytest.raises(LogisticsServiceError) as exc_open:
        execute_complementary_outbound_for_amendment(
            scope=scope, dossier_id=draft.pk, application_id=v2_receipt.pk, actor=actor
        )
    assert exc_open.value.code == AMENDMENT_LOGISTICS_OPEN_INVOICE_UNSETTLED
    assert InventoryStockMovement.objects.filter(**owner).count() == moves_before

    # 4. Settle supplementary corrective invoice (200,000 Ar)
    settle_billing_invoice(invoice=corr.correction_invoice, payment=extra_pay, actor=actor)

    # 5. F03-R: Missing supplementary PDF on storage MUST reject outbound (0 movements)
    supp_doc = corr.correction_invoice.document_instance
    orig_pdf_path = supp_doc.pdf_storage_path
    supp_doc.pdf_storage_path = f"documents/{scope}/missing-artifact.pdf"
    supp_doc.save(update_fields=["pdf_storage_path"])
    with pytest.raises(LogisticsServiceError) as exc_missing_pdf:
        execute_complementary_outbound_for_amendment(
            scope=scope, dossier_id=draft.pk, application_id=v2_receipt.pk, actor=actor
        )
    assert exc_missing_pdf.value.code == AMENDMENT_LOGISTICS_DOCUMENT_PDF_MISSING
    assert InventoryStockMovement.objects.filter(**owner).count() == moves_before
    supp_doc.pdf_storage_path = orig_pdf_path
    supp_doc.save(update_fields=["pdf_storage_path"])

    # A file that exists but differs from the recorded checksum must also block dispatch.
    altered_path = storage.save(
        f"documents/{scope}/altered-artifact.pdf", ContentFile(b"%PDF-1.4 altered")
    )
    try:
        supp_doc.pdf_storage_path = altered_path
        supp_doc.save(update_fields=["pdf_storage_path"])
        with pytest.raises(LogisticsServiceError) as exc_altered_pdf:
            execute_complementary_outbound_for_amendment(
                scope=scope, dossier_id=draft.pk, application_id=v2_receipt.pk, actor=actor
            )
        assert exc_altered_pdf.value.code == AMENDMENT_LOGISTICS_DOCUMENT_PDF_MISSING
        assert InventoryStockMovement.objects.filter(**owner).count() == moves_before
    finally:
        supp_doc.pdf_storage_path = orig_pdf_path
        supp_doc.save(update_fields=["pdf_storage_path"])
        storage.delete(altered_path)

    # 6. F03-R: V1 PDF revision mismatch (binding supp doc to V1 instead of V2) MUST reject
    supp_doc.effective_contract_application = ctx["v1_receipt"]
    supp_doc.save(update_fields=["effective_contract_application"])
    with pytest.raises(LogisticsServiceError) as exc_rev_mismatch:
        execute_complementary_outbound_for_amendment(
            scope=scope, dossier_id=draft.pk, application_id=v2_receipt.pk, actor=actor
        )
    assert exc_rev_mismatch.value.code == AMENDMENT_LOGISTICS_DOCUMENT_REVISION_MISMATCH
    assert InventoryStockMovement.objects.filter(**owner).count() == moves_before
    supp_doc.effective_contract_application = v2_receipt
    supp_doc.save(update_fields=["effective_contract_application"])

    # 7. F03-R: Complementary delivery note PDF failure MUST roll back with ZERO movements/events
    events_before = LogisticsEvent.objects.filter(**owner).count()
    docs_before = DocumentInstance.objects.filter(**owner).count()

    def _boom_pdf(*args, **kwargs):
        raise DocumentPDFGenerationError("Simulated PDF outage", code="pdf_failed")

    with monkeypatch.context() as patch:
        patch.setattr("apps.documents.services.generate_document_instance_pdf", _boom_pdf)
        with pytest.raises(LogisticsServiceError) as exc_dn_fail:
            execute_complementary_outbound_for_amendment(
                scope=scope, dossier_id=draft.pk, application_id=v2_receipt.pk, actor=actor
            )
    assert exc_dn_fail.value.code == AMENDMENT_LOGISTICS_DELIVERY_NOTE_FAILED
    assert InventoryStockMovement.objects.filter(**owner).count() == moves_before
    assert LogisticsEvent.objects.filter(**owner).count() == events_before
    assert DocumentInstance.objects.filter(**owner).count() == docs_before

    # 8. With all documentary prerequisites intact, complementary outbound succeeds and attaches BL
    out_res = execute_complementary_outbound_for_amendment(
        scope=scope, dossier_id=draft.pk, application_id=v2_receipt.pk, actor=actor
    )
    assert out_res.replayed is False
    assert out_res.delivery_note_document is not None
    assert out_res.delivery_note_document.effective_contract_application_id == v2_receipt.pk
    assert storage.exists(out_res.delivery_note_document.pdf_storage_path)
    with storage.open(out_res.delivery_note_document.storage_path, "rb") as artifact:
        html = artifact.read().decode("utf-8")
    assert tables.name in html and chairs.name not in html
    assert "<td>004</td>" in html
    assert list(
        out_res.logistics_event.item_lines.values_list("inventory_item_id", "quantity")
    ) == [(tables.pk, 4)]
    with storage.open(out_res.delivery_note_document.pdf_storage_path, "rb") as artifact:
        assert (
            sha256(artifact.read()).hexdigest()
            == out_res.delivery_note_document.pdf_content_checksum
        )

    assert get_current_inventory_stock(inventory_item_id=tables.id) == 26
    assert (
        InventoryStockMovement.objects.filter(
            **owner, movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY
        ).count()
        == 2
    )

    # 9. V3 zero-delta item swap (1.2M -> 1.2M: -2 chairs, +2 tables) MUST NOT deadlock
    # on anti-V1 revision checks because V2 already holds post-V1 regularization for 1.2M.
    if scope == "titan":
        v3_swap_prop = prepare_titan_corrective_amendment(
            dossier_id=draft.pk,
            request={
                "reason": "Échange 2 chaises contre 2 tables sans impact financier",
                "notes": "Correctif neutre V3",
                "lines": [
                    {
                        "inventory_item_id": str(chairs.pk),
                        "quantity": initial_chairs - 2,
                        "notes": "",
                    },
                    {"inventory_item_id": str(tables.pk), "quantity": 6, "notes": ""},
                ],
            },
            actor=actor,
        )
    else:
        v3_swap_req = _prepare_hahitantsoa_request(
            draft=draft,
            actor=actor,
            reason="Échange 2 chaises contre 2 tables sans impact financier",
            lines=[(chairs, initial_chairs - 2), (tables, 6)],
            corrective=True,
        )
        v3_swap_prop = prepare_hahitantsoa_corrective_amendment(
            dossier_id=draft.pk, request_id=v3_swap_req.pk, actor=actor
        )
    v3_swap_rev = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=v3_swap_prop,
        actor=actor,
        reviewer=reviewer,
        label="v3-zero-delta-swap",
    )
    if scope == "titan":
        v3_swap_rec = apply_titan_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v3_swap_prop.pk,
            review_id=v3_swap_rev.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    else:
        v3_swap_rec = apply_hahitantsoa_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v3_swap_prop.pk,
            review_id=v3_swap_rev.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    draft.refresh_from_db()
    assert draft.total_amount == Decimal("1200000.00")
    out_v3 = execute_complementary_outbound_for_amendment(
        scope=scope, dossier_id=draft.pk, application_id=v3_swap_rec.pk, actor=actor
    )
    assert out_v3.replayed is False
    assert out_v3.delivery_note_document is not None
    assert out_v3.delivery_note_document.effective_contract_application_id == v3_swap_rec.pk
    assert storage.exists(out_v3.delivery_note_document.pdf_storage_path)
    with storage.open(out_v3.delivery_note_document.storage_path, "rb") as artifact:
        html = artifact.read().decode("utf-8")
    assert tables.name in html and chairs.name not in html
    assert "<td>002</td>" in html and "<td>006</td>" not in html
    assert list(out_v3.logistics_event.item_lines.values_list("inventory_item_id", "quantity")) == [
        (tables.pk, 2)
    ]
    with storage.open(out_v3.delivery_note_document.pdf_storage_path, "rb") as artifact:
        assert (
            sha256(artifact.read()).hexdigest()
            == out_v3.delivery_note_document.pdf_content_checksum
        )

    assert get_current_inventory_stock(inventory_item_id=tables.id) == 24


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_concurrent_v3_amendment_versus_v2_refund_execution_is_strictly_serialized(
    scope, tmp_path, monkeypatch, settings, django_user_model
):
    """F02 concurrency: racing V3 application against V2 refund execution never double-settles."""
    actor = django_user_model.objects.create_user(
        username=f"e2e-conc-{scope}-{uuid4().hex[:5]}", is_staff=True
    )
    reviewer = django_user_model.objects.create_user(
        username=f"e2e-conc-rev-{scope}-{uuid4().hex[:5]}", is_staff=True
    )
    ctx = _setup_v1_paid_invoiced_dispatched(
        scope=scope,
        actor=actor,
        reviewer=reviewer,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        settings=settings,
    )
    draft = ctx["draft"]
    owner = ctx["owner"]
    chairs = ctx["chairs"]
    tables = ctx["tables"]
    initial_chairs = ctx["initial_chairs"]
    v2_chairs_qty = initial_chairs - 4

    # Apply real V2 (1M -> 800k, pending 200k obligation)
    if scope == "titan":
        v2_prop = prepare_titan_corrective_amendment(
            dossier_id=draft.pk,
            request={
                "reason": "V2 baisse",
                "notes": "",
                "lines": [
                    {"inventory_item_id": str(chairs.pk), "quantity": v2_chairs_qty, "notes": ""}
                ],
            },
            actor=actor,
        )
    else:
        v2_req = _prepare_hahitantsoa_request(
            draft=draft,
            actor=actor,
            reason="V2 baisse",
            lines=[(chairs, v2_chairs_qty)],
            corrective=True,
        )
        v2_prop = prepare_hahitantsoa_corrective_amendment(
            dossier_id=draft.pk, request_id=v2_req.pk, actor=actor
        )
    v2_rev = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=v2_prop,
        actor=actor,
        reviewer=reviewer,
        label="conc-v2",
    )
    if scope == "titan":
        v2_rec = apply_titan_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_prop.pk,
            review_id=v2_rev.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    else:
        v2_rec = apply_hahitantsoa_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_prop.pk,
            review_id=v2_rev.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    v2_obligation = BillingRefundObligation.objects.get(contract_revision_application=v2_rec)
    # Issue V2 credit note so the fiscal ledger reflects V2 cleanly before racing V3 vs V2 refund
    issue_amendment_invoice_correction(
        invoice_id=ctx["v1_invoice"].pk, application_id=v2_rec.pk, actor=actor
    )

    # Prepare & scan-review real V3 (800k -> 1M) BEFORE racing execution
    if scope == "titan":
        v3_prop = prepare_titan_corrective_amendment(
            dossier_id=draft.pk,
            request={
                "reason": "V3 retour 1M",
                "notes": "",
                "lines": [
                    {"inventory_item_id": str(chairs.pk), "quantity": v2_chairs_qty, "notes": ""},
                    {"inventory_item_id": str(tables.pk), "quantity": 4, "notes": ""},
                ],
            },
            actor=actor,
        )
    else:
        v3_req = _prepare_hahitantsoa_request(
            draft=draft,
            actor=actor,
            reason="V3 retour 1M",
            lines=[(chairs, v2_chairs_qty), (tables, 4)],
            corrective=True,
        )
        v3_prop = prepare_hahitantsoa_corrective_amendment(
            dossier_id=draft.pk, request_id=v3_req.pk, actor=actor
        )
    v3_rev = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=v3_prop,
        actor=actor,
        reviewer=reviewer,
        label="conc-v3",
    )

    barrier = Barrier(2)

    def apply_v3_worker():
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            if scope == "titan":
                return apply_titan_approved_amendment(
                    dossier_id=draft.pk,
                    proposal_id=v3_prop.pk,
                    review_id=v3_rev.pk,
                    operation_id=uuid4(),
                    actor=actor,
                )
            return apply_hahitantsoa_approved_amendment(
                dossier_id=draft.pk,
                proposal_id=v3_prop.pk,
                review_id=v3_rev.pk,
                operation_id=uuid4(),
                actor=actor,
            )
        finally:
            connections.close_all()

    def exec_v2_refund_worker():
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            try:
                res = execute_billing_refund_obligation(obligation=v2_obligation, actor=actor)
                return ("executed", res.payment.pk)
            except BillingLifecycleError as error:
                return ("rejected", error.code)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_v3 = pool.submit(apply_v3_worker)
        f_ref = pool.submit(exec_v2_refund_worker)
        v3_rec = f_v3.result()
        ref_outcome, ref_detail = f_ref.result()

    assert v3_rec.revision_number == 3
    v2_obligation.refresh_from_db()
    draft.refresh_from_db()
    assert draft.total_amount == Decimal("1000000.00")

    proj = project_amendment_finance(draft=draft, proposed_total=Decimal("1000000.00"))
    assert proj["requires_review"] is False
    if ref_outcome == "rejected":
        assert ref_detail == REFUND_OBLIGATION_SUPERSEDED
        assert v2_obligation.status == BillingRefundObligationStatus.SUPERSEDED
        assert Payment.objects.filter(**owner, payment_kind=PaymentKind.REFUND).count() == 0
        assert proj["commercial_net"] == Decimal("1000000.00")
        assert (
            AuditEvent.objects.filter(
                action="billing.amendment_refund_obligation_superseded",
                target_id=str(v2_obligation.pk),
            ).count()
            == 1
        )
    else:
        assert v2_obligation.status == BillingRefundObligationStatus.EXECUTED
        assert Payment.objects.filter(**owner, payment_kind=PaymentKind.REFUND).count() == 1
        assert proj["commercial_net"] == Decimal("800000.00")
        assert proj["projected_remaining_due"] == Decimal("200000.00")
    assert ContractRevisionApplication.objects.filter(**owner).count() == 3


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_real_integrated_f05_closeout_coherence_rejects_divergences_then_closes(
    scope, tmp_path, monkeypatch, settings, django_user_model
):
    """F05 end-to-end: closeout blocks over-invoicing, uncredited refunds, and PDF failures."""
    actor = django_user_model.objects.create_user(
        username=f"e2e-f05-{scope}-{uuid4().hex[:5]}", is_staff=True
    )
    reviewer = django_user_model.objects.create_user(
        username=f"e2e-f05-rev-{scope}-{uuid4().hex[:5]}", is_staff=True
    )
    ctx = _setup_v1_paid_invoiced_dispatched(
        scope=scope,
        actor=actor,
        reviewer=reviewer,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        settings=settings,
    )
    draft = ctx["draft"]
    owner = ctx["owner"]
    chairs = ctx["chairs"]
    initial_chairs = ctx["initial_chairs"]
    v1_invoice = ctx["v1_invoice"]
    v2_chairs_qty = initial_chairs - 4  # 1,000,000 -> 800,000 Ar

    # Apply real corrective V2 (1,000,000 -> 800,000 Ar)
    if scope == "titan":
        v2_prop = prepare_titan_corrective_amendment(
            dossier_id=draft.pk,
            request={
                "reason": "Baisse 4 chaises F05",
                "notes": "",
                "lines": [
                    {"inventory_item_id": str(chairs.pk), "quantity": v2_chairs_qty, "notes": ""}
                ],
            },
            actor=actor,
        )
    else:
        v2_req = _prepare_hahitantsoa_request(
            draft=draft,
            actor=actor,
            reason="Baisse 4 chaises F05",
            lines=[(chairs, v2_chairs_qty)],
            corrective=True,
        )
        v2_prop = prepare_hahitantsoa_corrective_amendment(
            dossier_id=draft.pk, request_id=v2_req.pk, actor=actor
        )
    v2_rev = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=v2_prop,
        actor=actor,
        reviewer=reviewer,
        label="f05-v2",
    )
    if scope == "titan":
        v2_rec = apply_titan_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_prop.pk,
            review_id=v2_rev.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    else:
        v2_rec = apply_hahitantsoa_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_prop.pk,
            review_id=v2_rev.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    draft.refresh_from_db()
    assert draft.total_amount == Decimal("800000.00")

    # Return all stock cleanly (4 corrective + remaining final) so ONLY financial blockers remain
    execute_corrective_return_for_amendment(
        scope=scope,
        dossier_id=draft.pk,
        application_id=v2_rec.pk,
        actor=actor,
        lines=[{"inventory_item_id": chairs.id, "conforming_quantity": 4, "breakage_quantity": 0}],
    )
    final_ret = create_inventory_return_operation(
        actor=actor,
        notes="Retour final F05",
        idempotency_key=f"f05-final-ret-{draft.pk}",
        lines=[
            {
                "inventory_item_id": chairs.id,
                "expected_quantity": v2_chairs_qty,
                "conforming_quantity": v2_chairs_qty,
                "breakage_quantity": 0,
            }
        ],
        **owner,
    )
    validate_inventory_return_operation(return_operation=final_ret, actor=actor)

    def _get_blockers():
        if scope == "titan":
            return validate_reservation_closeable(reservation_draft=draft)
        return validate_hahitantsoa_event_closeable(event_draft=draft)

    # 1. Before refund & credit note: over-invoiced, over-settled, overpaid, pending refund
    b1 = _get_blockers()
    assert "commercial_over_invoiced:200000.00" in b1
    assert "commercial_over_settled:200000.00" in b1
    assert "commercial_net_overpaid:200000.00" in b1
    assert "pending_amendment_refund_obligation:1" in b1

    # 2. Execute 200k refund (and reconcile bank transfer) WITHOUT credit note:
    # STILL blocked (over-invoiced + requires_review)
    v2_ob = BillingRefundObligation.objects.get(contract_revision_application=v2_rec)
    refund_res = execute_billing_refund_obligation(obligation=v2_ob, actor=actor)
    reconcile_payment(payment=refund_res.payment, actor=actor)
    b2 = _get_blockers()
    assert "commercial_over_invoiced:200000.00" in b2
    assert "financial_projection_requires_review" in b2
    if scope == "titan":
        with pytest.raises(ReservationCloseoutError):
            closeout_reservation_draft(reservation_draft=draft, actor=actor)
    else:
        with pytest.raises(HahitantsoaCloseoutValidationError):
            closeout_hahitantsoa_event_draft(event_draft=draft, actor=actor)

    # 3. Credit note PDF generation failure MUST roll back atomically (0 credit notes created)
    class _BrokenPDFGenerator(DocumentPDFGenerator):
        def generate_pdf(self, html_content: str) -> bytes:
            raise DocumentPDFGenerationError("Simulated credit note PDF failure", code="pdf_fail")

    with monkeypatch.context() as patch:
        patch.setattr(
            "apps.billing.amendment_settlement.get_pdf_generator",
            lambda: _BrokenPDFGenerator(),
        )
        with pytest.raises(BillingLifecycleError) as exc_cn_pdf:
            issue_amendment_credit_note(
                invoice_id=v1_invoice.pk, application_id=v2_rec.pk, actor=actor
            )
    assert exc_cn_pdf.value.code == AMENDMENT_DOCUMENT_GENERATION_FAILED
    assert BillingCreditNote.objects.filter(invoice=v1_invoice).count() == 0

    # 4. Issue real V2 200k credit note (with PDF bound to V2)
    cn = issue_amendment_credit_note(
        invoice_id=v1_invoice.pk, application_id=v2_rec.pk, actor=actor
    )
    assert cn.amount == Decimal("200000.00")
    assert cn.document_instance is not None
    assert cn.document_instance.effective_contract_application_id == v2_rec.pk
    assert ctx["storage"].exists(cn.document_instance.pdf_storage_path)

    # 5. Active credit note attached to a CANCELLED invoice MUST block closeout (P1 #5)
    cancelled_inv = BillingInvoice.objects.create(
        **owner,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        invoice_status=BillingInvoiceStatus.CANCELLED,
        amount=Decimal("50000.00"),
        issued_at=timezone.now(),
        created_by=actor,
        updated_by=actor,
    )
    orphan_cn = BillingCreditNote.objects.create(
        invoice=cancelled_inv,
        amount=Decimal("50000.00"),
        reason="Avoir orphelin sur facture annulée",
        issued_at=timezone.now(),
        created_by=actor,
        updated_by=actor,
    )
    assert "orphaned_credit_note_on_cancelled_invoice:1" in _get_blockers()
    cancel_credit_note(credit_note=orphan_cn, actor=actor, notes="Nettoyage test")

    # 6. A settled breakage excess-receivable invoice alongside the commercial invoice MUST NOT
    # trigger false financial_projection_requires_review and allows clean closeout (P0)
    dmg_settlement = InventoryDamageLossSettlement.objects.create(
        return_operation=final_ret,
        damage_loss_total=Decimal("25000.00"),
        excess_due=Decimal("25000.00"),
        refund_due=Decimal("0.00"),
        settlement_status=InventoryDamageLossSettlementStatus.VALIDATED,
        validated_at=timezone.now(),
        validated_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    dmg_execution = InventoryDamageLossSettlementExecution.objects.create(
        settlement=dmg_settlement,
        status=InventoryDamageLossSettlementExecutionStatus.EXECUTED,
        executed_at=timezone.now(),
        executed_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    excess_rec = InventoryDamageLossExcessReceivable.objects.create(
        settlement_execution=dmg_execution,
        amount=Decimal("25000.00"),
        created_by=actor,
        updated_by=actor,
    )
    excess_inv = issue_billing_invoice_for_excess_receivable(
        excess_receivable=excess_rec,
        actor=actor,
    )
    excess_pay = record_confirmed_deposit(
        actor=actor,
        payment_method=PaymentMethod.CASH,
        amount=Decimal("25000.00"),
        idempotency_key=f"f05-excess-{draft.pk}",
        payment_kind=PaymentKind.BALANCE,
        **owner,
    ).payment
    settle_billing_invoice(invoice=excess_inv, payment=excess_pay, actor=actor)

    assert _get_blockers() == []
    if scope == "titan":
        res = closeout_reservation_draft(reservation_draft=draft, actor=actor)
    else:
        res = closeout_hahitantsoa_event_draft(event_draft=draft, actor=actor)
    assert res.closeout_status == "closed"


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_signed_unconfirmed_dossier_allows_versioned_amendment_before_deposit(
    scope, tmp_path, monkeypatch, settings, django_user_model
):
    """INV-006 + DEC-009: signed drafts are immutable yet amendable via V2 before confirmation."""
    from apps.hahitantsoa.services import (
        apply_hahitantsoa_event_draft_amendment_request,
        get_hahitantsoa_event_draft_amendment_preflight,
    )
    from apps.inventory.models import InventoryAvailability
    from apps.reservations.confirmation import ReservationLifecycleStateError

    actor = django_user_model.objects.create_user(
        username=f"inv006-op-{scope}-{uuid4().hex[:5]}", is_staff=True
    )
    reviewer = django_user_model.objects.create_user(
        username=f"inv006-rev-{scope}-{uuid4().hex[:5]}", is_staff=True
    )
    storage = FileSystemStorage(location=str(tmp_path))
    monkeypatch.setattr("apps.documents.runtime.default_storage", storage)
    monkeypatch.setattr("django.core.files.storage.default_storage", storage)
    if find_spec("weasyprint") is not None:
        settings.DOCUMENT_PDF_GENERATOR_CLASS = "apps.documents.pdf.WeasyPrintPDFGenerator"
    else:
        settings.DOCUMENT_PDF_GENERATOR_CLASS = f"{__name__}._DeterministicTestPDFGenerator"

    customer = Customer.objects.create(
        display_name=f"INV006 Client {scope}",
        email=f"inv006-{scope}@example.test",
        created_by=actor,
    )
    chairs = InventoryItem.objects.create(
        name=f"Chaise-INV006-{scope}-{uuid4().hex[:4]}",
        code=f"CI-{uuid4().hex[:6].upper()}",
        kind="material",
        reported_inventory_quantity=500,
        rental_price=Decimal("50000.00"),
        is_active=True,
        created_by=actor,
        updated_by=actor,
    )
    base_day = (timezone.localtime(timezone.now()) + timedelta(days=6)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    while base_day.weekday() == 6:
        base_day += timedelta(days=1)
    start = base_day
    end = base_day + timedelta(hours=6)

    if scope == "titan":
        draft = ReservationDraft.objects.create(
            customer=customer,
            start_at=start,
            end_at=end,
            subtotal_amount=Decimal("500000.00"),
            total_amount=Decimal("500000.00"),
            required_deposit_amount=Decimal("125000.00"),
            created_by=actor,
        )
        ReservationDraftLine.objects.create(
            reservation_draft=draft,
            inventory_item=chairs,
            quantity=10,
            unit_rental_price=Decimal("50000.00"),
            created_by=actor,
        )
        owner = {"reservation_draft": draft}
        block_filter = {"reservation_draft": draft, "is_deleted": False}
    else:
        draft = HahitantsoaEventDraft.objects.create(
            customer=customer,
            event_name=f"Hahitantsoa INV006 {uuid4().hex[:4]}",
            rental_type="logistics",
            space_rental_amount=Decimal("1500000.00"),
            logistics_amount=Decimal("500000.00"),
            total_amount=Decimal("2000000.00"),
            required_deposit_amount=Decimal("1500000.00"),
            start_at=start,
            end_at=end,
            created_by=actor,
        )
        HahitantsoaEventDraftLine.objects.create(
            event_draft=draft,
            inventory_item=chairs,
            quantity=10,
            unit_rental_price=Decimal("50000.00"),
            created_by=actor,
        )
        owner = {"hahitantsoa_event_draft": draft}
        block_filter = {"hahitantsoa_event_draft": draft, "is_deleted": False}

    # V1 signed contract via official paper scan flow; NO deposit yet
    v1_proposal = prepare_initial_contract_proposal(scope=scope, dossier_id=draft.pk, actor=actor)
    v1_review = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=v1_proposal,
        actor=actor,
        reviewer=reviewer,
        label="inv006-v1",
    )
    v1_receipt = apply_initial_approved_paper_contract(
        scope=scope,
        dossier_id=draft.pk,
        proposal_id=v1_proposal.pk,
        review_id=v1_review.pk,
        operation_id=uuid4(),
        actor=actor,
    )
    draft.refresh_from_db()
    assert draft.status == "draft"
    assert draft.contract_signed_at is not None
    assert draft.confirmed_at is None
    assert InventoryAvailability.objects.filter(**block_filter).count() == 0
    from apps.documents.contract_revision_proposals import read_proposal_chain

    v1_chain = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=v1_receipt.proposal)
    v1_doc_id = v1_chain[-1]["content"]["artifacts"]["identity"]["document_id"]
    v1_doc = draft.document_instances.get(pk=v1_doc_id)
    v1_checksum = v1_doc.pdf_content_checksum

    # Corrective amendment stays forbidden before confirmation; standard versioned amendment works
    if scope == "titan":
        v2_req = {
            "reason": "Ajustement avant encaissement",
            "notes": "Réduction 10 -> 8 chaises avant acompte",
            "lines": [{"inventory_item_id": str(chairs.pk), "quantity": 8, "notes": ""}],
        }
        with pytest.raises(ValueError, match="not eligible"):
            prepare_titan_corrective_amendment(dossier_id=draft.pk, request=v2_req, actor=actor)
        v2_proposal = prepare_titan_signed_amendment(
            dossier_id=draft.pk, request=v2_req, actor=actor
        )
    else:
        std_pf = get_hahitantsoa_event_draft_amendment_preflight(
            event_draft=draft, corrective=False
        )
        corr_pf = get_hahitantsoa_event_draft_amendment_preflight(
            event_draft=draft, corrective=True
        )
        assert std_pf.can_amend is True
        assert std_pf.blockers == ()
        assert corr_pf.can_amend is False
        assert corr_pf.blockers == ("draft_not_confirmed_for_amendment",)

        v2_req_obj = _prepare_hahitantsoa_request(
            draft=draft,
            actor=actor,
            reason="Ajustement avant versement",
            lines=[(chairs, 8)],
            corrective=False,
        )
        # Legacy unversioned apply remains forbidden on versioned signed drafts
        with pytest.raises(ReservationLifecycleStateError) as legacy_exc:
            apply_hahitantsoa_event_draft_amendment_request(
                event_draft=draft, amendment_request=v2_req_obj, actor=actor
            )
        assert legacy_exc.value.code == "signed_amendment_required"
        with pytest.raises(ValueError, match="not eligible"):
            prepare_hahitantsoa_corrective_amendment(
                dossier_id=draft.pk, request_id=v2_req_obj.pk, actor=actor
            )
        v2_proposal = prepare_hahitantsoa_signed_amendment(
            dossier_id=draft.pk, request_id=v2_req_obj.pk, actor=actor
        )

    v2_review = _upload_and_approve_scan(
        scope=scope,
        draft=draft,
        owner=owner,
        proposal=v2_proposal,
        actor=actor,
        reviewer=reviewer,
        label="inv006-v2",
    )
    if scope == "titan":
        v2_receipt = apply_titan_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_proposal.pk,
            review_id=v2_review.pk,
            operation_id=uuid4(),
            actor=actor,
        )
    else:
        v2_receipt = apply_hahitantsoa_approved_amendment(
            dossier_id=draft.pk,
            proposal_id=v2_proposal.pk,
            review_id=v2_review.pk,
            operation_id=uuid4(),
            actor=actor,
        )

    assert v2_receipt.revision_number == 2
    draft.refresh_from_db()
    assert draft.status == "draft"
    assert draft.confirmed_at is None
    assert draft.required_deposit_received_at is None
    assert InventoryAvailability.objects.filter(**block_filter).count() == 0
    assert draft.lines.get(inventory_item=chairs, is_deleted=False).quantity == 8
    v1_doc.refresh_from_db()
    assert v1_doc.pdf_content_checksum == v1_checksum

    expected_total = Decimal("400000.00") if scope == "titan" else Decimal("1900000.00")
    expected_deposit = Decimal("100000.00") if scope == "titan" else Decimal("1500000.00")
    assert draft.total_amount == expected_total
    assert draft.required_deposit_amount == expected_deposit

    # DEC-009: deposit after V2 amendment triggers confirmation and availability block
    record_confirmed_deposit(
        actor=actor,
        payment_method=PaymentMethod.CASH,
        amount=expected_deposit,
        idempotency_key=f"inv006-dep-{draft.pk}",
        payment_kind=PaymentKind.DEPOSIT,
        **owner,
    )
    draft.refresh_from_db()
    if draft.status != "confirmed":
        if scope == "titan":
            confirm_reservation_draft(reservation_draft=draft, actor=actor)
        else:
            confirm_hahitantsoa_event_draft(event_draft=draft, actor=actor)
        draft.refresh_from_db()
    assert draft.status == "confirmed"
    assert InventoryAvailability.objects.filter(**block_filter).count() == 1
