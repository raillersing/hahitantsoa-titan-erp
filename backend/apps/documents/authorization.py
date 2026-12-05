"""Business authorization for new final invoices and delivery notes."""

from decimal import Decimal

from django.db.models import Sum

from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES, PaymentKind

FINAL_INVOICE_KEYS = frozenset({"titan.invoice.v1", "hahitantsoa.invoice.v1"})
DELIVERY_NOTE_KEYS = frozenset({"titan.delivery_note.v1", "hahitantsoa.delivery_note.v1"})


def document_action_blocker(draft, template_key):
    """Return a stable blocker code, or None. Historical artifacts are not modified."""
    if template_key not in FINAL_INVOICE_KEYS | DELIVERY_NOTE_KEYS:
        return None
    if (
        draft.status != "confirmed"
        or not draft.contract_signed_at
        or not draft.required_deposit_received_at
        or not draft.confirmed_at
    ):
        return "document_requires_confirmed_reservation"
    paid = draft.payments.filter(
        payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES,
        payment_kind__in=(
            PaymentKind.DEPOSIT,
            PaymentKind.DATE_RESERVATION,
            PaymentKind.BALANCE,
            PaymentKind.NIGHT_SECURITY,
        ),
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    if paid < draft.total_amount:
        return "document_requires_full_payment"
    if template_key in DELIVERY_NOTE_KEYS:
        # Legacy final invoices retain GENERATED after PDF issuance.
        invoice_key = (
            "titan.invoice.v1" if template_key == "titan.delivery_note.v1" else "hahitantsoa.invoice.v1"
        )
        has_invoice = (
            draft.document_instances.filter(
                template_key=invoice_key,
                status__in=("generated", "issued"),
                pdf_generated_at__isnull=False,
                pdf_storage_path__isnull=False,
                pdf_content_checksum__isnull=False,
            )
            .exclude(pdf_storage_path="")
            .exclude(pdf_content_checksum="")
            .exists()
        )
        if not has_invoice:
            return "delivery_requires_issued_invoice"
    return None


DOCUMENT_BLOCKER_MESSAGES = {
    "document_requires_confirmed_reservation": "Une réservation confirmée est requise.",
    "document_requires_full_payment": "Le dossier doit être intégralement soldé.",
    "delivery_requires_issued_invoice": "La facture doit être émise avant le bon de livraison.",
}
