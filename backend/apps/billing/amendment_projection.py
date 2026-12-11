"""Read-only financial position for an exact proposed contract revision."""

from decimal import Decimal

from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import OuterRef, Q, Subquery, Sum, TextField
from django.db.models.functions import Cast, Coalesce, JSONObject

from apps.billing.models import (
    BillingCreditNote,
    BillingCreditNoteStatus,
    BillingInvoiceSourceKind,
    BillingInvoiceStatus,
    BillingRefundObligation,
    BillingRefundObligationStatus,
)
from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES, Payment, PaymentKind
from apps.reservations.models import ReservationDraft

COMMERCIAL_PAYMENT_KINDS = (
    PaymentKind.DEPOSIT,
    PaymentKind.DATE_RESERVATION,
    PaymentKind.BALANCE,
)
ZERO = Decimal("0.00")


def project_amendment_finance(*, draft, proposed_total):
    """Separate actual cash from fees, obligations and allocations under the dossier lock."""
    owner = (
        "reservation_draft_id"
        if isinstance(draft, ReservationDraft)
        else "hahitantsoa_event_draft_id"
    )
    # Both cash facts and pending obligations come from one PostgreSQL snapshot.
    rows = (
        Payment.objects.filter(
            **{owner: OuterRef("pk")}, payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES
        )
        .order_by()
        .values(
            payload=JSONObject(
                kind="payment_kind",
                amount=Cast("amount", TextField()),
                receipt="receipt_document_id",
                caution_refund="refund_obligation_id",
                refund="billing_refund_obligation_id",
                refund_status="billing_refund_obligation__status",
                refund_receipt="billing_refund_obligation__document_instance_id",
                refund_amount=Cast("billing_refund_obligation__refund_amount", TextField()),
                refund_owner=f"billing_refund_obligation__invoice__{owner}",
                refund_direct_owner=f"billing_refund_obligation__{owner}",
                refund_application="billing_refund_obligation__contract_revision_application_id",
                refund_source="billing_refund_obligation__invoice__source_kind",
                refund_invoice_status="billing_refund_obligation__invoice__invoice_status",
                settlement_amount=Cast("billing_invoice_settlement__amount", TextField()),
                settlement_owner=f"billing_invoice_settlement__invoice__{owner}",
                settlement_status="billing_invoice_settlement__invoice__invoice_status",
                settlement_source="billing_invoice_settlement__invoice__source_kind",
                allocation_amount=Cast("billing_installment_allocation__amount", TextField()),
                allocation_owner=f"billing_installment_allocation__installment__invoice__{owner}",
                allocation_status="billing_installment_allocation__installment__invoice__invoice_status",
                allocation_source="billing_installment_allocation__installment__invoice__source_kind",
            )
        )
    )
    pending = (
        BillingRefundObligation.objects.filter(
            status=BillingRefundObligationStatus.PENDING,
        )
        .filter(
            Q(
                invoice__source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
                **{f"invoice__{owner}": OuterRef("pk")},
            )
            | Q(
                contract_revision_application__isnull=False,
                **{owner: OuterRef("pk")},
            )
        )
        .order_by()
        .annotate(_owner_id=Coalesce(f"invoice__{owner}", owner))
        .values("_owner_id")
        .annotate(total=Sum("refund_amount"))
        .values("total")
    )
    credited = (
        BillingCreditNote.objects.filter(
            invoice__source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
            **{f"invoice__{owner}": OuterRef("pk")},
        )
        .exclude(status=BillingCreditNoteStatus.CANCELLED)
        .exclude(invoice__invoice_status=BillingInvoiceStatus.CANCELLED)
        .order_by()
        .values(f"invoice__{owner}")
        .annotate(total=Sum("amount"))
        .values("total")
    )
    rows, pending_amount, credited_amount = (
        type(draft)
        .objects.filter(pk=draft.pk)
        .annotate(
            payment_rows=ArraySubquery(rows),
            pending_amount=Coalesce(Subquery(pending), ZERO),
            credited_amount=Coalesce(Subquery(credited), ZERO),
        )
        .values_list("payment_rows", "pending_amount", "credited_amount")
        .get()
    )
    gross = executed = allocated = caution = night_security = ZERO
    executed_cancelled_invoice_refunds = ZERO
    refund_ids = set()
    requires_review = False
    for row in rows:
        kind, amount = row["kind"], Decimal(row["amount"])
        if kind in COMMERCIAL_PAYMENT_KINDS:
            all_entries = [
                field
                for field in ("settlement", "allocation")
                if row[f"{field}_amount"] is not None
            ]
            if (
                len(all_entries) == 1
                and row[f"{all_entries[0]}_owner"] == str(draft.pk)
                and row[f"{all_entries[0]}_source"]
                == BillingInvoiceSourceKind.INVENTORY_DAMAGE_LOSS_EXCESS_RECEIVABLE
                and Decimal(row[f"{all_entries[0]}_amount"]) == amount
            ):
                # Breakage/damage excess-receivable settlement/allocation (active or cancelled
                # and refunded) belongs to the damage ledger, not the commercial contract cash.
                continue
            entries = [
                field
                for field in all_entries
                if row[f"{field}_status"] != BillingInvoiceStatus.CANCELLED
            ]
            if len(entries) > 1:
                gross += amount
                requires_review = True
            elif entries:
                field = entries[0]
                allocated_amount = Decimal(row[f"{field}_amount"])
                gross += amount
                if (
                    row[f"{field}_owner"] != str(draft.pk)
                    or row[f"{field}_source"] != BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT
                    or allocated_amount > amount
                ):
                    requires_review = True
                else:
                    allocated += allocated_amount
            else:
                gross += amount
        elif kind == PaymentKind.CAUTION:
            caution += amount
        elif kind == PaymentKind.NIGHT_SECURITY:
            night_security += amount
        elif kind == PaymentKind.REFUND:
            if row["refund"] is None and row["caution_refund"]:
                continue
            if (
                row["refund_application"] is None
                and row["refund_owner"] == str(draft.pk)
                and row["refund_source"]
                == BillingInvoiceSourceKind.INVENTORY_DAMAGE_LOSS_EXCESS_RECEIVABLE
                and row["refund_status"] == BillingRefundObligationStatus.EXECUTED
                and Decimal(row["refund_amount"]) == amount
                and row["refund_receipt"] == row["receipt"]
            ):
                continue
            is_amendment_refund = row["refund_application"] is not None
            valid_owner = (
                row["refund_direct_owner"] == str(draft.pk)
                if is_amendment_refund
                else (
                    row["refund_owner"] == str(draft.pk)
                    and row["refund_source"] == BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT
                )
            )
            if (
                row["refund"] is None
                or row["refund_status"] != BillingRefundObligationStatus.EXECUTED
                or not valid_owner
                or Decimal(row["refund_amount"]) != amount
                or row["refund_receipt"] != row["receipt"]
                or row["refund"] in refund_ids
            ):
                requires_review = True
            else:
                executed += amount
                if (
                    not is_amendment_refund
                    and row["refund_invoice_status"] == BillingInvoiceStatus.CANCELLED
                ):
                    executed_cancelled_invoice_refunds += amount
                refund_ids.add(row["refund"])
        else:
            requires_review = True
    net = gross - executed
    effective_allocated = max(allocated - credited_amount, ZERO)
    requires_review = requires_review or net < ZERO or effective_allocated > net
    return {
        "live_dossier_total": draft.total_amount,
        "proposed_total": proposed_total,
        "commercial_received": gross,
        "executed_commercial_refunds": executed,
        "executed_cancelled_invoice_refunds": executed_cancelled_invoice_refunds,
        "pending_billing_refunds": pending_amount,
        "commercial_net": None if requires_review else net,
        "caution_received": caution,
        "night_security_received": night_security,
        "allocated_commercial": allocated,
        "projected_remaining_due": max(proposed_total - net, ZERO) if not requires_review else None,
        "projected_overpayment": max(net - proposed_total, ZERO) if not requires_review else None,
        "requires_review": requires_review,
    }
