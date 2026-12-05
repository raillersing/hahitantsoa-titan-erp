import json
from datetime import timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.billing.models import BillingInvoice
from apps.customers.models import Customer
from apps.documents.models import DocumentInstance
from apps.reservations.models import ReservationDraft


@pytest.mark.django_db
def test_audit_reports_invoice_candidates_without_creating_accounting_records():
    now = timezone.now()
    draft = ReservationDraft.objects.create(
        customer=Customer.objects.create(display_name="Audit test"),
        start_at=now + timedelta(days=2),
        end_at=now + timedelta(days=3),
    )
    doc = DocumentInstance.objects.create(
        reservation_draft=draft,
        customer=draft.customer,
        template_key="titan.invoice.v1",
        document_type="invoice",
        business_scope="titan",
        status="generated",
        document_reference="TEST-AUDIT-FA",
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        pdf_storage_path="test/audit-invoice.pdf",
        pdf_content_checksum="a" * 64,
        pdf_generated_at=now,
    )
    invoice = BillingInvoice.objects.create(
        reservation_draft=draft,
        source_kind="commercial_closeout",
        invoice_status="open",
        amount=Decimal("1234.50"),
        issued_at=now,
    )
    BillingInvoice.objects.create(
        reservation_draft=draft,
        source_kind="commercial_closeout",
        invoice_status="cancelled",
        amount=Decimal("100.00"),
        issued_at=now,
    )
    output = StringIO()
    call_command("audit_commercial_dossiers", stdout=output)
    report = json.loads(output.getvalue())
    issue = next(
        item for item in report["issues"] if item["code"] == "invoice_pdf_without_billing_record"
    )
    assert report["read_only"] is True
    assert issue["document_id"] == str(doc.pk)
    assert issue["candidate_total"] == "1234.50"
    assert issue["requires_review"] is True
    assert [item["id"] for item in issue["candidate_billing_records"]] == [str(invoice.pk)]
    assert BillingInvoice.objects.count() == 2
    invoice.refresh_from_db()
    assert invoice.document_instance_id is None
