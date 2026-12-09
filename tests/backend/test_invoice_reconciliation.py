from datetime import timedelta
from decimal import Decimal
from hashlib import sha256

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.utils import timezone

from apps.billing.final_invoice import post_final_invoice
from apps.billing.models import BillingInvoice
from apps.billing.reconciliation import InvoiceReconciliationError, reconcile_reviewed_invoice
from apps.customers.models import Customer
from apps.documents.models import DocumentInstance
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.payments.models import Payment
from apps.payments.services import confirm_payment
from apps.reservations.models import ReservationDraft

pytestmark = pytest.mark.django_db


@pytest.fixture(params=["titan", "hahitantsoa"])
def reviewed_invoice(settings, tmp_path, django_user_model, request):
    settings.MEDIA_ROOT = tmp_path
    actor = django_user_model.objects.create_user(username="invoice-reviewer", is_staff=True)
    now = timezone.now()
    customer = Customer.objects.create(display_name="Reviewed customer")
    period = {"start_at": now + timedelta(days=1), "end_at": now + timedelta(days=2)}
    domain = request.param
    if domain == "titan":
        draft = ReservationDraft.objects.create(customer=customer, **period)
        scope = {"reservation_draft": draft}
    else:
        draft = HahitantsoaEventDraft.objects.create(
            customer=customer, event_name="Reviewed event", **period
        )
        scope = {"hahitantsoa_event_draft": draft}
    pdf = b"%PDF-1.7 reviewed test invoice"
    path = default_storage.save("reviewed/invoice.pdf", ContentFile(pdf))
    document = DocumentInstance.objects.create(
        **scope,
        customer=draft.customer,
        template_key=f"{domain}.invoice.v1",
        document_type="invoice",
        business_scope=domain,
        status="generated",
        document_reference="FA-REVIEW-001",
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        pdf_storage_path=path,
        pdf_content_checksum=sha256(pdf).hexdigest(),
        pdf_generated_at=now,
    )
    invoice = BillingInvoice.objects.create(
        **scope,
        source_kind="commercial_closeout",
        amount=Decimal("1250.00"),
        issued_at=now,
    )
    return document, invoice, actor


def review(document, invoice, actor, **overrides):
    kwargs = {
        "document_id": document.pk,
        "invoice_id": invoice.pk,
        "reviewed_amount": invoice.amount,
        "reviewed_checksum": document.pdf_content_checksum,
        "actor": actor,
    }
    return reconcile_reviewed_invoice(**(kwargs | overrides))


def test_reviewed_invoice_is_dry_run_first_and_idempotent(reviewed_invoice):
    document, invoice, actor = reviewed_invoice
    assert review(document, invoice, actor)["dry_run"]
    invoice.refresh_from_db()
    assert invoice.document_instance_id is None
    assert review(document, invoice, actor, apply=True)["linked"]
    assert review(document, invoice, actor, apply=True)["linked"]
    invoice.refresh_from_db()
    assert invoice.document_instance_id == document.pk
    assert invoice.amount == Decimal("1250.00")
    assert invoice.invoice_status == "open"
    assert BillingInvoice.objects.count() == 1
    assert Payment.objects.count() == 0


def test_reconciliation_rejects_amount_checksum_and_missing_file(reviewed_invoice):
    document, invoice, actor = reviewed_invoice
    with pytest.raises(InvoiceReconciliationError, match="amount"):
        review(document, invoice, actor, reviewed_amount=Decimal("1249.00"), apply=True)
    with pytest.raises(InvoiceReconciliationError, match="checksum"):
        review(document, invoice, actor, reviewed_checksum="invalid", apply=True)
    default_storage.delete(document.pdf_storage_path)
    with pytest.raises(InvoiceReconciliationError, match="unavailable"):
        review(document, invoice, actor, apply=True)
    invoice.refresh_from_db()
    assert invoice.document_instance_id is None


@pytest.mark.parametrize("apply", [False, True])
def test_reconciliation_rejects_conflicting_issuance_snapshot(reviewed_invoice, apply):
    document, invoice, actor = reviewed_invoice
    document.invoice_amount_snapshot = Decimal("1200.00")
    document.save(update_fields=["invoice_amount_snapshot"])
    with pytest.raises(InvoiceReconciliationError, match="snapshot"):
        review(document, invoice, actor, apply=apply)
    invoice.refresh_from_db()
    assert invoice.document_instance_id is None
    assert Payment.objects.count() == 0


def test_reconciliation_accepts_matching_issuance_snapshot(reviewed_invoice):
    document, invoice, actor = reviewed_invoice
    document.invoice_amount_snapshot = invoice.amount
    document.save(update_fields=["invoice_amount_snapshot"])
    assert review(document, invoice, actor)["dry_run"]
    assert review(document, invoice, actor, apply=True)["linked"]
    assert Payment.objects.count() == 0


def test_reconciliation_refuses_a_second_revision_with_same_reference(reviewed_invoice):
    document, invoice, actor = reviewed_invoice
    review(document, invoice, actor, apply=True)
    document.pk = None
    document._state.adding = True
    document.save()
    other = BillingInvoice.objects.create(
        reservation_draft=invoice.reservation_draft,
        hahitantsoa_event_draft=invoice.hahitantsoa_event_draft,
        source_kind="commercial_closeout",
        amount=invoice.amount,
        issued_at=invoice.issued_at,
    )
    with pytest.raises(InvoiceReconciliationError, match="revision"):
        review(document, other, actor, apply=True)
    other.refresh_from_db()
    assert other.document_instance_id is None


def test_reconciliation_requires_financial_access(reviewed_invoice, django_user_model):
    document, invoice, _ = reviewed_invoice
    user = django_user_model.objects.create_user(username="invoice-review-denied")
    with pytest.raises(InvoiceReconciliationError, match="financial access"):
        review(document, invoice, user, apply=True)
    invoice.refresh_from_db()
    assert invoice.document_instance_id is None


def setup_automatic_posting(reviewed_invoice, amounts):
    document, previous, actor = reviewed_invoice
    previous.delete()
    dossier = document.reservation_draft or document.hahitantsoa_event_draft
    now = document.pdf_generated_at
    type(dossier).objects.filter(pk=dossier.pk).update(
        total_amount=Decimal("1250.00"),
        status="confirmed",
        contract_signed_at=now,
        contract_signed_by=actor,
        required_deposit_received_at=now,
        required_deposit_received_by=actor,
        confirmed_at=now,
        confirmed_by=actor,
    )
    document.invoice_amount_snapshot = Decimal("1250.00")
    document.save(update_fields=["invoice_amount_snapshot"])
    for index, amount in enumerate(amounts):
        payment = Payment.objects.create(
            reservation_draft_id=document.reservation_draft_id,
            hahitantsoa_event_draft_id=document.hahitantsoa_event_draft_id,
            payment_kind="deposit" if index == 0 else "balance",
            payment_method="cash",
            payment_status="pending",
            amount=Decimal(amount),
        )
        confirmed = confirm_payment(payment=payment, actor=actor, paid_at=now).payment
        assert confirmed.receipt_document_id is not None
        assert confirmed.payment_status == "confirmed"
    return document, actor


@pytest.mark.parametrize("amounts", [("1250.00",), ("500.00", "750.00")])
def test_automatic_posting_reuses_existing_payments_once(reviewed_invoice, amounts):
    document, actor = setup_automatic_posting(reviewed_invoice, amounts)
    invoice = post_final_invoice(document=document, actor=actor)
    assert invoice.amount == Decimal("1250.00")
    assert invoice.number == document.document_reference
    assert invoice.invoice_status == "settled"
    assert post_final_invoice(document=document, actor=actor).pk == invoice.pk
    assert BillingInvoice.objects.count() == 1
    assert Payment.objects.count() == len(amounts)
    if len(amounts) == 1:
        assert invoice.settlement.amount == invoice.amount
    else:
        installment = invoice.installments.get()
        assert installment.paid_amount == invoice.amount
        assert installment.allocations.count() == len(amounts)


def test_automatic_posting_defers_non_exact_payment_totals(reviewed_invoice):
    document, actor = setup_automatic_posting(reviewed_invoice, ("1300.00",))
    assert post_final_invoice(document=document, actor=actor) is None
    assert BillingInvoice.objects.count() == 0
    assert Payment.objects.count() == 1


def test_automatic_posting_defers_existing_commercial_invoice(reviewed_invoice):
    document, actor = setup_automatic_posting(reviewed_invoice, ("1250.00",))
    BillingInvoice.objects.create(
        reservation_draft_id=document.reservation_draft_id,
        hahitantsoa_event_draft_id=document.hahitantsoa_event_draft_id,
        source_kind="commercial_closeout",
        amount=Decimal("1250.00"),
        issued_at=document.pdf_generated_at,
    )
    assert post_final_invoice(document=document, actor=actor) is None
    assert BillingInvoice.objects.count() == 1


def test_manual_closeout_cannot_duplicate_posted_final_invoice(reviewed_invoice):
    from apps.billing.services import (
        BillingLifecycleError,
        issue_billing_invoice_for_commercial_closeout,
        issue_billing_invoice_for_hahitantsoa_closeout,
    )

    document, actor = setup_automatic_posting(reviewed_invoice, ("1250.00",))
    post_final_invoice(document=document, actor=actor)
    with pytest.raises(BillingLifecycleError) as error:
        if document.reservation_draft_id:
            issue_billing_invoice_for_commercial_closeout(
                reservation_draft=document.reservation_draft, amount=Decimal("1250"), actor=actor
            )
        else:
            issue_billing_invoice_for_hahitantsoa_closeout(
                hahitantsoa_event_draft=document.hahitantsoa_event_draft,
                amount=Decimal("1250"),
                actor=actor,
            )
    assert error.value.code == "billing_invoice_already_exists"
    assert BillingInvoice.objects.count() == 1
