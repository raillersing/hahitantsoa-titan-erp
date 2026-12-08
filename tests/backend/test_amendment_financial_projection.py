from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.billing.amendment_projection import project_amendment_finance
from apps.billing.models import BillingInvoice, BillingInvoiceSourceKind, BillingRefundObligation
from apps.customers.models import Customer
from apps.documents.models import DocumentInstance
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.payments.models import Payment, PaymentKind, PaymentStatus
from apps.reservations.models import ReservationDraft

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_projection_keeps_pending_refunds_and_distinct_cash_out_of_net(
    scope, django_user_model, django_assert_num_queries
):
    actor = django_user_model.objects.create_user(username="projection-operator")
    customer = Customer.objects.create(display_name="Synthetic finance fixture")
    start = timezone.now() + timedelta(days=3)
    fields = dict(customer=customer, start_at=start, end_at=start + timedelta(hours=8))
    if scope == "titan":
        draft = ReservationDraft.objects.create(**fields, total_amount=Decimal("100"))
        owner = {"reservation_draft": draft}
    else:
        draft = HahitantsoaEventDraft.objects.create(
            **fields, event_name="Fixture", total_amount=Decimal("100")
        )
        owner = {"hahitantsoa_event_draft": draft}

    def payment(kind, amount, state=PaymentStatus.CONFIRMED, **linked):
        receipt = None
        if state in {PaymentStatus.CONFIRMED, PaymentStatus.RECONCILED}:
            receipt = DocumentInstance.objects.create(**owner)
        return Payment.objects.create(
            **owner,
            payment_kind=kind,
            payment_method="cash",
            payment_status=state,
            amount=Decimal(amount),
            receipt_document=receipt,
            paid_at=start if receipt else None,
            **linked,
        )

    payment(PaymentKind.DEPOSIT, "25")
    payment(PaymentKind.BALANCE, "75", PaymentStatus.RECONCILED)
    payment(PaymentKind.CAUTION, "40")
    payment(PaymentKind.NIGHT_SECURITY, "10")
    payment(PaymentKind.BALANCE, "30", PaymentStatus.PENDING)
    invoice = BillingInvoice.objects.create(
        **owner,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        amount=Decimal("100"),
        issued_at=start,
    )
    obligation = BillingRefundObligation.objects.create(
        invoice=invoice, refund_amount=Decimal("20")
    )
    with django_assert_num_queries(1):
        position = project_amendment_finance(draft=draft, proposed_total=Decimal("80"))
    assert position["commercial_net"] == Decimal("100")
    assert position["pending_billing_refunds"] == Decimal("20")
    assert position["projected_overpayment"] == Decimal("20")
    assert position["caution_received"] == Decimal("40")
    assert position["night_security_received"] == Decimal("10")

    refund = payment(PaymentKind.REFUND, "20", billing_refund_obligation=obligation)
    obligation.status = "executed"
    obligation.executed_at = start
    obligation.executed_by = actor
    obligation.document_instance = refund.receipt_document
    obligation.save()
    position = project_amendment_finance(draft=draft, proposed_total=Decimal("80"))
    assert position["executed_commercial_refunds"] == Decimal("20")
    assert position["commercial_net"] == Decimal("80")
    assert position["projected_overpayment"] == Decimal("0")
    assert position["projected_remaining_due"] == Decimal("0")
    assert draft.payments.count() == 6

    payment(PaymentKind.OTHER, "1")
    position = project_amendment_finance(draft=draft, proposed_total=Decimal("80"))
    assert position["requires_review"] is True
    assert position["projected_overpayment"] is None
