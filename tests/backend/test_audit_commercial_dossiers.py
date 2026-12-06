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
from apps.hahitantsoa.models import HahitantsoaEventDraft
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


@pytest.mark.django_db
@pytest.mark.parametrize("domain", ["titan", "hahitantsoa"])
@pytest.mark.parametrize("snapshot", [None, Decimal("1250.00"), Decimal("1200.00")])
def test_audit_linked_invoice_amount(domain, snapshot):
    now = timezone.now()
    customer = Customer.objects.create(display_name="Linked audit test")
    period = {"start_at": now + timedelta(days=2), "end_at": now + timedelta(days=3)}
    if domain == "titan":
        draft = ReservationDraft.objects.create(customer=customer, **period)
        scope = {"reservation_draft": draft}
    else:
        draft = HahitantsoaEventDraft.objects.create(
            customer=customer, event_name="Linked audit test", **period
        )
        scope = {"hahitantsoa_event_draft": draft}
    doc = DocumentInstance.objects.create(
        **scope,
        customer=customer,
        template_key=f"{domain}.invoice.v1",
        document_type="invoice",
        business_scope=domain,
        status="generated",
        document_reference="TEST-LINKED-AUDIT",
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        pdf_storage_path="test/linked-audit-invoice.pdf",
        pdf_content_checksum="a" * 64,
        pdf_generated_at=now,
        invoice_amount_snapshot=snapshot,
    )
    invoice = BillingInvoice.objects.create(
        **scope,
        document_instance=doc,
        source_kind="commercial_closeout",
        invoice_status="open",
        amount=Decimal("1250.00"),
        issued_at=now,
    )
    output = StringIO()
    call_command("audit_commercial_dossiers", stdout=output)
    report = json.loads(output.getvalue())
    mismatches = [
        issue for issue in report["issues"] if issue["code"] == "invoice_link_amount_mismatch"
    ]
    assert report["read_only"] is True
    if snapshot == Decimal("1200.00"):
        assert report["counts"]["invoice_link_amount_mismatch"] == 1
        assert mismatches == [
            {
                "code": "invoice_link_amount_mismatch",
                "document_id": str(doc.pk),
                "billing_invoice_id": str(invoice.pk),
                "domain": domain,
                "dossier_id": str(draft.pk),
                "invoice_amount_snapshot": "1200.00",
                "billing_amount": "1250.00",
                "requires_review": True,
            }
        ]
    else:
        assert mismatches == []
    invoice.refresh_from_db()
    doc.refresh_from_db()
    assert invoice.amount == Decimal("1250.00")
    assert invoice.document_instance_id == doc.pk
    assert doc.invoice_amount_snapshot == snapshot
    assert BillingInvoice.objects.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("domain", ["titan", "hahitantsoa"])
@pytest.mark.parametrize(
    ("scenario", "expected_missing"),
    [
        ("html_only", []),
        ("issued_without_pdf", ["pdf_storage_path", "pdf_content_checksum", "pdf_generated_at"]),
        ("partial_pdf", ["pdf_content_checksum"]),
        ("complete_pdf", []),
    ],
)
def test_audit_incomplete_invoice_pdf_metadata(domain, scenario, expected_missing):
    now = timezone.now()
    customer = Customer.objects.create(display_name="PDF audit test")
    period = {"start_at": now + timedelta(days=2), "end_at": now + timedelta(days=3)}
    if domain == "titan":
        draft = ReservationDraft.objects.create(customer=customer, **period)
        scope = {"reservation_draft": draft}
    else:
        draft = HahitantsoaEventDraft.objects.create(
            customer=customer, event_name="PDF audit test", **period
        )
        scope = {"hahitantsoa_event_draft": draft}
    has_pdf = scenario in {"partial_pdf", "complete_pdf"}
    status = "issued" if scenario == "issued_without_pdf" else "generated"
    document = DocumentInstance.objects.create(
        **scope,
        customer=customer,
        template_key=f"{domain}.invoice.v1",
        document_type="invoice",
        business_scope=domain,
        status=status,
        document_reference="TEST-PDF-AUDIT",
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        issued_at=now if status == "issued" else None,
        pdf_generated_at=now if has_pdf else None,
        pdf_storage_path="test/invoice.pdf" if has_pdf else "",
        pdf_content_checksum="a" * 64 if scenario == "complete_pdf" else "",
    )
    output = StringIO()
    call_command("audit_commercial_dossiers", stdout=output)
    report = json.loads(output.getvalue())
    matches = [
        issue for issue in report["issues"] if issue["code"] == "invoice_pdf_metadata_incomplete"
    ]
    if expected_missing:
        assert matches == [
            {
                "code": "invoice_pdf_metadata_incomplete",
                "document_id": str(document.pk),
                "domain": domain,
                "missing_fields": expected_missing,
                "requires_review": True,
            }
        ]
    else:
        assert matches == []
    document.refresh_from_db()
    assert report["read_only"] is True
    assert document.status == status
    assert document.pdf_generated_at == (now if has_pdf else None)
    assert BillingInvoice.objects.count() == 0
