"""Explicit reconciliation of a reviewed final PDF with an existing billing invoice."""

from decimal import Decimal
from hashlib import sha256

from django.core.files.storage import default_storage
from django.db import transaction

from apps.audit.services import record_audit_event_on_commit
from apps.billing.models import BillingInvoice, BillingInvoiceSourceKind, BillingInvoiceStatus
from apps.documents.authorization import FINAL_INVOICE_KEYS
from apps.documents.models import DocumentInstance
from apps.identity.authorization import is_financial_operation_actor


class InvoiceReconciliationError(ValueError):
    pass


@transaction.atomic
def reconcile_reviewed_invoice(
    *, document_id, invoice_id, reviewed_amount, reviewed_checksum, actor, apply=False
):
    """Validate an explicit mapping; default to a dry run.

    The caller must compare the amount with the immutable issued PDF, not the
    current dossier price. This never creates invoices, settlements or payments.
    """
    if not is_financial_operation_actor(actor=actor):
        raise InvoiceReconciliationError("The audit actor lacks financial access.")
    document = DocumentInstance.objects.select_for_update().get(pk=document_id)
    invoice = BillingInvoice.objects.select_for_update().get(pk=invoice_id)
    if (
        document.template_key not in FINAL_INVOICE_KEYS
        or document.status != "generated"
        or not document.pdf_generated_at
        or not document.pdf_storage_path
        or not document.pdf_content_checksum
        or not document.document_reference
    ):
        raise InvoiceReconciliationError("A generated final invoice PDF is required.")
    if document.pdf_content_checksum != reviewed_checksum:
        raise InvoiceReconciliationError("The reviewed PDF checksum does not match.")
    digest = sha256()
    try:
        with default_storage.open(document.pdf_storage_path, "rb") as artifact:
            for chunk in iter(lambda: artifact.read(65536), b""):
                digest.update(chunk)
    except (OSError, ValueError) as exc:
        raise InvoiceReconciliationError("The issued PDF is unavailable.") from exc
    if digest.hexdigest() != reviewed_checksum:
        raise InvoiceReconciliationError("The stored PDF content does not match its checksum.")
    if (
        invoice.source_kind != BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT
        or invoice.invoice_status == BillingInvoiceStatus.CANCELLED
    ):
        raise InvoiceReconciliationError("An active commercial billing invoice is required.")
    if (
        not (document.reservation_draft_id or document.hahitantsoa_event_draft_id)
        or invoice.reservation_draft_id != document.reservation_draft_id
        or invoice.hahitantsoa_event_draft_id != document.hahitantsoa_event_draft_id
    ):
        raise InvoiceReconciliationError("Document and billing invoice must share one dossier.")
    if not isinstance(reviewed_amount, Decimal) or not reviewed_amount.is_finite():
        raise InvoiceReconciliationError("The reviewed amount must be a finite Decimal.")
    if reviewed_amount <= 0 or invoice.amount != reviewed_amount:
        raise InvoiceReconciliationError("The reviewed PDF amount does not match the invoice.")
    if (
        document.invoice_amount_snapshot is not None
        and document.invoice_amount_snapshot != reviewed_amount
    ):
        raise InvoiceReconciliationError(
            "The reviewed amount does not match the issued invoice amount snapshot."
        )
    if invoice.document_instance_id not in (None, document.pk):
        raise InvoiceReconciliationError("The billing invoice already references another document.")
    if BillingInvoice.objects.filter(document_instance=document).exclude(pk=invoice.pk).exists():
        raise InvoiceReconciliationError("The document already references another billing invoice.")
    # Lock the shared dossier to serialize explicit reconciliation of revisions.
    dossier = document.reservation_draft or document.hahitantsoa_event_draft
    type(dossier).objects.select_for_update().get(pk=dossier.pk)
    revisions = DocumentInstance.objects.filter(
        template_key=document.template_key,
        document_reference=document.document_reference,
    ).exclude(pk=document.pk)
    if BillingInvoice.objects.filter(document_instance__in=revisions).exists():
        raise InvoiceReconciliationError("A revision of this invoice reference is already linked.")
    if apply and invoice.document_instance_id is None:
        if not getattr(actor, "pk", None):
            raise InvoiceReconciliationError("An authenticated audit actor is required.")
        invoice.document_instance = document
        invoice.updated_by = actor
        invoice.full_clean()
        invoice.save(update_fields=["document_instance", "updated_by", "updated_at"])
        record_audit_event_on_commit(
            actor=actor,
            action="billing.invoice_document_reconciled",
            target_type="billing_invoice",
            target_id=str(invoice.pk),
            metadata={
                "document_id": str(document.pk),
                "reference": document.document_reference,
                "amount": str(reviewed_amount),
                "pdf_checksum": reviewed_checksum,
            },
        )
    return {
        "invoice_id": str(invoice.pk),
        "document_id": str(document.pk),
        "amount": str(invoice.amount),
        "linked": invoice.document_instance_id == document.pk,
        "dry_run": not apply,
    }
