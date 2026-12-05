from datetime import timedelta
from decimal import Decimal
from hashlib import sha256

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.utils import timezone

from apps.billing.models import BillingInvoice
from apps.billing.reconciliation import InvoiceReconciliationError, reconcile_reviewed_invoice
from apps.customers.models import Customer
from apps.documents.models import DocumentInstance
from apps.payments.models import Payment
from apps.reservations.models import ReservationDraft

pytestmark = pytest.mark.django_db


@pytest.fixture
def reviewed_invoice(settings, tmp_path, django_user_model):
    settings.MEDIA_ROOT = tmp_path
    actor = django_user_model.objects.create_user(username="invoice-reviewer", is_staff=True)
    now = timezone.now()
    draft = ReservationDraft.objects.create(
        customer=Customer.objects.create(display_name="Reviewed customer"),
        start_at=now + timedelta(days=1),
        end_at=now + timedelta(days=2),
    )
    pdf = b"%PDF-1.7 reviewed test invoice"
    path = default_storage.save("reviewed/invoice.pdf", ContentFile(pdf))
    document = DocumentInstance.objects.create(
        reservation_draft=draft,
        customer=draft.customer,
        template_key="titan.invoice.v1",
        document_type="invoice",
        business_scope="titan",
        status="generated",
        document_reference="FA-REVIEW-001",
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        pdf_storage_path=path,
        pdf_content_checksum=sha256(pdf).hexdigest(),
        pdf_generated_at=now,
    )
    invoice = BillingInvoice.objects.create(
        reservation_draft=draft,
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


def test_reconciliation_refuses_a_second_revision_with_same_reference(reviewed_invoice):
    document, invoice, actor = reviewed_invoice
    review(document, invoice, actor, apply=True)
    document.pk = None
    document._state.adding = True
    document.save()
    other = BillingInvoice.objects.create(
        reservation_draft=invoice.reservation_draft,
        source_kind="commercial_closeout",
        amount=invoice.amount,
        issued_at=invoice.issued_at,
    )
    with pytest.raises(InvoiceReconciliationError, match="revision"):
        review(document, other, actor, apply=True)
    other.refresh_from_db()
    assert other.document_instance_id is None
