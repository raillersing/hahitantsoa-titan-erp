from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.documents.authorization import document_action_blocker
from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES, PaymentKind


def dossier(*, status="confirmed", paid="100", invoice_exists=False):
    payments = Mock()
    payments.filter.return_value.aggregate.return_value = {"total": Decimal(paid)}
    documents = Mock()
    documents.filter.return_value.exclude.return_value.exclude.return_value.exists.return_value = (
        invoice_exists
    )
    return SimpleNamespace(
        status=status,
        contract_signed_at=True,
        required_deposit_received_at=True,
        confirmed_at=True,
        total_amount=Decimal("100"),
        payments=payments,
        document_instances=documents,
    )


@pytest.mark.parametrize("domain", ["titan", "hahitantsoa"])
def test_final_invoice_requires_confirmation_and_full_payment(domain):
    key = f"{domain}.invoice.v1"
    assert document_action_blocker(dossier(status="draft"), key) == (
        "document_requires_confirmed_reservation"
    )
    assert document_action_blocker(dossier(paid="99.99"), key) == "document_requires_full_payment"
    paid_dossier = dossier()
    assert document_action_blocker(paid_dossier, key) is None
    paid_dossier.payments.filter.assert_called_once_with(
        payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES,
        payment_kind__in=(
            PaymentKind.DEPOSIT,
            PaymentKind.DATE_RESERVATION,
            PaymentKind.BALANCE,
            PaymentKind.NIGHT_SECURITY,
        ),
    )


@pytest.mark.parametrize("domain", ["titan", "hahitantsoa"])
def test_delivery_requires_final_invoice_pdf(domain):
    key = f"{domain}.delivery_note.v1"
    assert document_action_blocker(dossier(), key) == "delivery_requires_issued_invoice"
    assert document_action_blocker(dossier(paid="99", invoice_exists=True), key) == (
        "document_requires_full_payment"
    )
    assert document_action_blocker(dossier(invoice_exists=True), key) is None


def test_proforma_and_receipt_are_outside_final_invoice_gate():
    draft = dossier(status="draft", paid="0")
    assert document_action_blocker(draft, "titan.proforma.v1") is None
    assert document_action_blocker(draft, "titan.payment_receipt.v1") is None
    draft.payments.filter.assert_not_called()
