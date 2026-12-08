"""Post an issued final invoice when its existing receipts match exactly."""

from decimal import Decimal

from django.db import transaction

from apps.audit.services import record_audit_event_on_commit
from apps.billing.models import (
    BillingInstallmentAllocation,
    BillingInstallmentStatus,
    BillingInvoice,
    BillingInvoiceInstallment,
    BillingInvoiceSettlement,
    BillingInvoiceSourceKind,
    BillingInvoiceStatus,
)
from apps.documents.authorization import FINAL_INVOICE_KEYS
from apps.documents.models import DocumentInstance
from apps.identity.authorization import is_financial_operation_actor
from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES, PaymentKind


@transaction.atomic
def post_final_invoice(*, document, actor):
    """Create one settled invoice without creating or reusing cash receipts.

    Ambiguous historical accounts and non-exact payments require manual review.
    The caller has already generated and stored the PDF in its transaction.
    """
    if document.template_key not in FINAL_INVOICE_KEYS:
        return None
    dossier = document.reservation_draft or document.hahitantsoa_event_draft
    if dossier is None:
        return None
    dossier = type(dossier).objects.select_for_update().get(pk=dossier.pk)
    document = DocumentInstance.objects.select_for_update().get(pk=document.pk)
    scope = (
        {"reservation_draft_id": dossier.pk}
        if document.reservation_draft_id
        else {"hahitantsoa_event_draft_id": dossier.pk}
    )
    linked = BillingInvoice.objects.filter(document_instance=document).first()
    if linked:
        return linked

    def defer(reason):
        record_audit_event_on_commit(
            actor=actor,
            action="billing.final_invoice_review_required",
            target_type="document_instance",
            target_id=str(document.pk),
            metadata={"reason": reason, "reference": document.document_reference},
        )
        return None

    from apps.documents.operational_revision import current_operational_application

    effective = current_operational_application(draft=dossier, template_key=document.template_key)
    if effective is not None and document.effective_contract_application_id != effective.pk:
        return defer("stale_operational_document_revision")

    amount = document.invoice_amount_snapshot
    if (
        document.status != "generated"
        or document.document_type != "invoice"
        or dossier.is_deleted
        or not document.pdf_generated_at
        or not document.pdf_storage_path
        or not document.pdf_content_checksum
        or not document.document_reference
        or amount is None
        or amount <= 0
        or amount >= Decimal("10000000000")
        or amount != dossier.total_amount
        or dossier.status != "confirmed"
        or not dossier.contract_signed_at
        or not dossier.required_deposit_received_at
        or not dossier.confirmed_at
        or not is_financial_operation_actor(actor=actor)
    ):
        return defer("missing_or_inconsistent_issuance_snapshot")
    existing = BillingInvoice.objects.filter(
        **scope, source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT
    ).exclude(invoice_status=BillingInvoiceStatus.CANCELLED)
    if existing.exists():
        return defer("existing_commercial_invoice")
    if BillingInvoice.objects.filter(number=document.document_reference).exists():
        return defer("invoice_number_already_used")
    # A prior PDF may represent a previously issued but unposted invoice.
    if (
        DocumentInstance.objects.filter(
            **scope,
            template_key=document.template_key,
            pdf_generated_at__isnull=False,
        )
        .exclude(pk=document.pk)
        .exclude(status="voided")
        .exists()
    ):
        return defer("previous_issued_invoice")
    payments = list(
        dossier.payments.select_for_update()
        .filter(payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES)
        .order_by("pk")
    )
    if any(payment.payment_kind == PaymentKind.REFUND for payment in payments):
        return defer("refund_requires_review")
    eligible = [
        payment
        for payment in payments
        if payment.payment_kind
        in (
            PaymentKind.DEPOSIT,
            PaymentKind.DATE_RESERVATION,
            PaymentKind.BALANCE,
            PaymentKind.NIGHT_SECURITY,
        )
    ]
    if not eligible or sum((p.amount for p in eligible), Decimal("0.00")) != amount:
        return defer("payment_total_not_exact")
    if any(
        hasattr(payment, "billing_invoice_settlement")
        or hasattr(payment, "billing_installment_allocation")
        for payment in eligible
    ):
        return defer("payment_already_allocated")
    issued_at = document.pdf_generated_at
    invoice = BillingInvoice.objects.create(
        **scope,
        document_instance=document,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        invoice_status=BillingInvoiceStatus.SETTLED,
        number=document.document_reference,
        amount=amount,
        issued_at=issued_at,
        settled_at=issued_at,
        settled_by=actor,
        created_by=actor,
        updated_by=actor,
    )
    if len(eligible) == 1:
        BillingInvoiceSettlement.objects.create(
            invoice=invoice,
            payment=eligible[0],
            amount=amount,
            settled_at=issued_at,
            settled_by=actor,
            created_by=actor,
            updated_by=actor,
        )
    else:
        # This is the allocation of historical receipts, not a future payment schedule.
        installment = BillingInvoiceInstallment.objects.create(
            invoice=invoice,
            amount=amount,
            paid_amount=amount,
            due_at=issued_at,
            status=BillingInstallmentStatus.PAID,
            created_by=actor,
            updated_by=actor,
        )
        for payment in eligible:
            BillingInstallmentAllocation.objects.create(
                installment=installment,
                payment=payment,
                amount=payment.amount,
                allocated_at=issued_at,
                allocated_by=actor,
                created_by=actor,
                updated_by=actor,
            )
    record_audit_event_on_commit(
        actor=actor,
        action="billing.final_invoice_posted",
        target_type="billing_invoice",
        target_id=str(invoice.pk),
        metadata={
            "document_id": str(document.pk),
            "amount": str(amount),
            "payment_ids": [str(p.pk) for p in eligible],
        },
    )
    return invoice
