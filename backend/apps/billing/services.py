from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from apps.audit.services import record_audit_event_on_commit
from apps.cashbox.models import CashboxMovement, CashboxMovementDirection
from apps.inventory.models import (
    InventoryDamageLossExcessReceivable,
    InventoryDamageLossExcessReceivableStatus,
)
from apps.inventory.services import generate_excess_receivable_invoice_document
from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES, Payment, PaymentKind
from apps.payments.services import confirm_refund_payment

from .models import (
    BillingCreditNote,
    BillingCreditNoteStatus,
    BillingInstallmentAllocation,
    BillingInstallmentStatus,
    BillingInvoice,
    BillingInvoiceInstallment,
    BillingInvoiceNumberingPolicy,
    BillingInvoiceSettlement,
    BillingInvoiceSourceKind,
    BillingInvoiceStatus,
    BillingRefundObligation,
    BillingRefundObligationStatus,
)

INVALID_BILLING_INVOICE_SOURCE_STATE = "invalid_billing_invoice_source_state"
INVALID_BILLING_INVOICE_STATUS = "invalid_billing_invoice_status"
INVALID_BILLING_SETTLEMENT_PAYMENT = "invalid_billing_settlement_payment"
INVALID_BILLING_INVOICE_CANCEL_STATE = "invalid_billing_invoice_cancel_state"
BILLING_INVOICE_ALREADY_EXISTS = "billing_invoice_already_exists"
BILLING_SETTLEMENT_PAYMENT_ALREADY_USED = "billing_settlement_payment_already_used"
BILLING_INSTALLMENT_TOTAL_MISMATCH = "billing_installment_total_mismatch"
BILLING_INSTALLMENT_SCHEDULE_EXISTS = "billing_installment_schedule_exists"
BILLING_INSTALLMENT_INV009_VIOLATION = "billing_installment_inv009_violation"
BILLING_INVOICE_HAS_INSTALLMENTS = "billing_invoice_has_installments"
BILLING_INVOICE_SETTLEMENT_EXISTS = "billing_invoice_settlement_exists"
BILLING_INSTALLMENT_ALREADY_PAID = "billing_installment_already_paid"
BILLING_INSTALLMENT_PAYMENT_ALREADY_USED = "billing_installment_payment_already_used"
INVALID_BILLING_INSTALLMENT_ALLOCATION = "invalid_billing_installment_allocation"
INVALID_BILLING_INSTALLMENT_ITEM = "invalid_billing_installment_item"
BILLING_INVOICE_HAS_INSTALLMENT_PAYMENTS = "billing_invoice_has_installment_payments"
BILLING_INVOICE_ALREADY_CORRECTED = "billing_invoice_already_corrected"
REFUND_OBLIGATION_SUPERSEDED = "refund_obligation_superseded"
REFUND_OBLIGATION_OBSOLETE_REVISION = "refund_obligation_obsolete_revision"
REFUND_OBLIGATION_EXCEEDS_OVERPAYMENT = "refund_obligation_exceeds_overpayment"
BILLING_INVOICE_CORRECTION_NOT_APPLICABLE = "billing_invoice_correction_not_applicable"
BILLING_INVOICE_NUMBERING_FAILED = "billing_invoice_numbering_failed"
INVALID_CREDIT_NOTE_CANCEL_STATE = "invalid_credit_note_cancel_state"
CREDIT_NOTE_ALREADY_CANCELLED = "credit_note_already_cancelled"

RESERVATION_FINANCIAL_CLOSEOUT_COHERENT = "coherent"
RESERVATION_FINANCIAL_CLOSEOUT_INCOHERENT = "incoherent"


class BillingLifecycleError(ValueError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


BillingServiceError = BillingLifecycleError


@dataclass(frozen=True)
class BillingInvoiceSettlementResult:
    invoice: BillingInvoice
    settlement: BillingInvoiceSettlement


@dataclass(frozen=True)
class BillingInstallmentItem:
    amount: Decimal
    due_at: object


@dataclass(frozen=True)
class BillingInstallmentAllocationResult:
    installment: BillingInvoiceInstallment
    allocation: BillingInstallmentAllocation


@dataclass(frozen=True)
class BillingInstallmentDueDatePresets:
    j30: object
    j10: object


@dataclass(frozen=True)
class BillingRefundExecutionResult:
    obligation: BillingRefundObligation
    payment: Payment


@dataclass(frozen=True)
class BillingInvoiceCloseoutSummary:
    closeout_status: str
    amount_settled: Decimal
    amount_refunded: Decimal
    remaining_balance: Decimal


@dataclass(frozen=True)
class ReservationFinancialCloseoutSummary:
    total_invoiced: Decimal
    total_paid: Decimal
    total_settled: Decimal
    total_refunded: Decimal
    total_cashbox_in: Decimal
    total_cashbox_out: Decimal
    net_balance: Decimal
    coherence_status: str
    coherence_detail: str


BILLING_INSTALLMENT_LIFECYCLE_OPEN = "open"
BILLING_INSTALLMENT_LIFECYCLE_PARTIALLY_PAID = "partially_paid"
BILLING_INSTALLMENT_LIFECYCLE_PAID = "paid"
BILLING_INSTALLMENT_LIFECYCLE_OVERDUE = "overdue"

BILLING_CLOSEOUT_STATUS_OUTSTANDING = "outstanding"
BILLING_CLOSEOUT_STATUS_PARTIALLY_COLLECTED = "partially_collected"
BILLING_CLOSEOUT_STATUS_SETTLED = "settled"
BILLING_CLOSEOUT_STATUS_REFUND_PENDING = "refund_pending"
BILLING_CLOSEOUT_STATUS_REFUNDED = "refunded"
BILLING_CLOSEOUT_STATUS_CANCELLED = "cancelled"


def billing_installment_due_date_presets(*, start_at):
    if start_at is None:
        return None
    return BillingInstallmentDueDatePresets(
        j30=start_at - timedelta(days=30),
        j10=start_at - timedelta(days=10),
    )


def installment_is_overdue(installment, *, now=None):
    if installment.status == BillingInstallmentStatus.PAID:
        return False
    now = now or timezone.now()
    return installment.due_at is not None and installment.due_at < now


def compute_billing_invoice_installment_lifecycle(invoice, *, now=None):
    if invoice.invoice_status == BillingInvoiceStatus.CANCELLED:
        return None
    installments = list(invoice.installments.all())
    if not installments:
        return None
    now = now or timezone.now()
    if all(i.status == BillingInstallmentStatus.PAID for i in installments):
        return BILLING_INSTALLMENT_LIFECYCLE_PAID
    if any(installment_is_overdue(i, now=now) for i in installments):
        return BILLING_INSTALLMENT_LIFECYCLE_OVERDUE
    if any(i.paid_amount > 0 for i in installments):
        return BILLING_INSTALLMENT_LIFECYCLE_PARTIALLY_PAID
    return BILLING_INSTALLMENT_LIFECYCLE_OPEN


def _billing_invoice_settlement_or_none(invoice):
    try:
        return invoice.settlement
    except BillingInvoiceSettlement.DoesNotExist:
        return None


def _billing_invoice_refund_obligation_or_none(invoice):
    try:
        return invoice.refund_obligation
    except BillingRefundObligation.DoesNotExist:
        return None


def _billing_invoice_refund_payment_or_none(obligation):
    payments = list(obligation.refund_payments.all()[:1])
    return payments[0] if payments else None


def compute_billing_invoice_closeout_summary(invoice) -> BillingInvoiceCloseoutSummary:
    cached = getattr(invoice, "_billing_closeout_summary_cache", None)
    if cached is not None:
        return cached

    settlement = _billing_invoice_settlement_or_none(invoice)
    if settlement is not None:
        amount_settled = settlement.amount
    else:
        amount_settled = sum(
            (installment.paid_amount for installment in invoice.installments.all()),
            Decimal("0.00"),
        )

    obligation = _billing_invoice_refund_obligation_or_none(invoice)
    amount_refunded = Decimal("0.00")
    closeout_status = BILLING_CLOSEOUT_STATUS_OUTSTANDING
    if obligation is not None:
        if obligation.status == BillingRefundObligationStatus.EXECUTED:
            payment = _billing_invoice_refund_payment_or_none(obligation)
            if payment is not None:
                amount_refunded = payment.amount
            closeout_status = BILLING_CLOSEOUT_STATUS_REFUNDED
        else:
            closeout_status = BILLING_CLOSEOUT_STATUS_REFUND_PENDING
    elif invoice.invoice_status == BillingInvoiceStatus.SETTLED:
        closeout_status = BILLING_CLOSEOUT_STATUS_SETTLED
    elif invoice.invoice_status == BillingInvoiceStatus.CANCELLED:
        closeout_status = BILLING_CLOSEOUT_STATUS_CANCELLED
    elif amount_settled > Decimal("0.00"):
        closeout_status = BILLING_CLOSEOUT_STATUS_PARTIALLY_COLLECTED

    if invoice.invoice_status == BillingInvoiceStatus.OPEN:
        remaining_balance = invoice.amount - amount_settled
        if remaining_balance < Decimal("0.00"):
            remaining_balance = Decimal("0.00")
    else:
        remaining_balance = Decimal("0.00")

    summary = BillingInvoiceCloseoutSummary(
        closeout_status=closeout_status,
        amount_settled=amount_settled,
        amount_refunded=amount_refunded,
        remaining_balance=remaining_balance,
    )
    setattr(invoice, "_billing_closeout_summary_cache", summary)
    return summary


def compute_billing_invoice_amount_settled(invoice) -> Decimal:
    return compute_billing_invoice_closeout_summary(invoice).amount_settled


def compute_billing_invoice_amount_refunded(invoice) -> Decimal:
    return compute_billing_invoice_closeout_summary(invoice).amount_refunded


def compute_billing_invoice_remaining_balance(invoice) -> Decimal:
    return compute_billing_invoice_closeout_summary(invoice).remaining_balance


def compute_billing_invoice_closeout_status(invoice) -> str:
    return compute_billing_invoice_closeout_summary(invoice).closeout_status


def filter_billing_invoices_by_closeout_status(queryset, closeout_status: str):
    if closeout_status == BILLING_CLOSEOUT_STATUS_OUTSTANDING:
        return queryset.filter(
            invoice_status=BillingInvoiceStatus.OPEN,
            refund_obligation__isnull=True,
        ).exclude(installments__paid_amount__gt=Decimal("0.00"))
    if closeout_status == BILLING_CLOSEOUT_STATUS_PARTIALLY_COLLECTED:
        return queryset.filter(
            invoice_status=BillingInvoiceStatus.OPEN,
            refund_obligation__isnull=True,
            installments__paid_amount__gt=Decimal("0.00"),
        ).distinct()
    if closeout_status == BILLING_CLOSEOUT_STATUS_SETTLED:
        return queryset.filter(
            invoice_status=BillingInvoiceStatus.SETTLED,
            refund_obligation__isnull=True,
        )
    if closeout_status == BILLING_CLOSEOUT_STATUS_REFUND_PENDING:
        return queryset.filter(refund_obligation__status=BillingRefundObligationStatus.PENDING)
    if closeout_status == BILLING_CLOSEOUT_STATUS_REFUNDED:
        return queryset.filter(refund_obligation__status=BillingRefundObligationStatus.EXECUTED)
    if closeout_status == BILLING_CLOSEOUT_STATUS_CANCELLED:
        return queryset.filter(
            invoice_status=BillingInvoiceStatus.CANCELLED,
            refund_obligation__isnull=True,
        )
    return queryset.none()


def filter_billing_invoices_by_remaining_balance(queryset, *, has_remaining_balance: bool):
    open_without_refund = Q(
        invoice_status=BillingInvoiceStatus.OPEN, refund_obligation__isnull=True
    )
    if has_remaining_balance:
        return queryset.filter(open_without_refund)
    return queryset.exclude(open_without_refund)


def _dossier_owner_field(scope: str) -> str:
    if scope == "titan":
        return "reservation_draft"
    if scope == "hahitantsoa":
        return "hahitantsoa_event_draft"
    raise ValueError(f"Unsupported financial closeout scope: {scope}")


def compute_dossier_financial_closeout_summary(
    *,
    scope: str,
    draft,
) -> ReservationFinancialCloseoutSummary:
    """Common net financial closeout summary for Titan and Hahitantsoa (F05)."""
    owner_field = _dossier_owner_field(scope)
    owner_filter = {owner_field: draft}

    invoices = list(
        BillingInvoice.objects.filter(**owner_filter)
        .select_related(
            "settlement",
            "settlement__payment",
            "refund_obligation",
        )
        .prefetch_related(
            "installments",
            "refund_obligation__refund_payments",
            "credit_notes",
        )
    )
    total_invoiced = sum((inv.amount for inv in invoices), Decimal("0.00"))
    total_settled = Decimal("0.00")
    invoice_refunded = Decimal("0.00")
    active_credit_note_total = Decimal("0.00")
    for inv in invoices:
        settlement = getattr(inv, "settlement", None)
        if settlement is not None:
            total_settled += settlement.amount
        else:
            total_settled += sum(
                (i.paid_amount for i in inv.installments.all()),
                Decimal("0.00"),
            )
        obligation = getattr(inv, "refund_obligation", None)
        if obligation is not None:
            payments = list(obligation.refund_payments.all())
            if payments:
                invoice_refunded += payments[0].amount
        if inv.invoice_status != BillingInvoiceStatus.CANCELLED:
            active_credit_note_total += sum(
                (
                    cn.amount
                    for cn in inv.credit_notes.all()
                    if cn.status != BillingCreditNoteStatus.CANCELLED
                ),
                Decimal("0.00"),
            )

    amendment_refunded = BillingRefundObligation.objects.filter(
        **owner_filter,
        contract_revision_application__isnull=False,
        status=BillingRefundObligationStatus.EXECUTED,
    ).aggregate(total=Sum("refund_amount"))["total"] or Decimal("0.00")
    total_refunded = invoice_refunded + amendment_refunded

    total_paid = Payment.objects.filter(
        **owner_filter,
        payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES,
    ).exclude(
        payment_kind__in=(PaymentKind.CAUTION, PaymentKind.REFUND),
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")

    cashbox_movements = CashboxMovement.objects.filter(
        Q(**{f"payment__{owner_field}": draft})
        | Q(**{f"billing_invoice__{owner_field}": draft})
        | Q(**{f"billing_refund_obligation__invoice__{owner_field}": draft})
        | Q(**{f"billing_refund_obligation__{owner_field}": draft})
    )
    total_cashbox_in = cashbox_movements.filter(
        direction=CashboxMovementDirection.CASH_IN
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    total_cashbox_out = cashbox_movements.filter(
        direction=CashboxMovementDirection.CASH_OUT
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")

    net_balance = total_cashbox_in - total_cashbox_out

    coherence_detail_parts = []
    if total_settled > total_paid:
        coherence_detail_parts.append(
            f"total_settled ({total_settled}) exceeds total_paid ({total_paid})"
        )
    if total_settled > total_invoiced:
        coherence_detail_parts.append(
            f"total_settled ({total_settled}) exceeds total_invoiced ({total_invoiced})"
        )
    if total_refunded > total_paid:
        coherence_detail_parts.append(
            f"total_refunded ({total_refunded}) exceeds total_paid ({total_paid})"
        )
    if invoice_refunded > total_invoiced:
        coherence_detail_parts.append(
            f"total_refunded ({invoice_refunded}) exceeds total_invoiced ({total_invoiced})"
        )
    if invoice_refunded > total_settled:
        coherence_detail_parts.append(
            f"total_refunded ({invoice_refunded}) exceeds total_settled ({total_settled})"
        )
    if active_credit_note_total > total_invoiced:
        coherence_detail_parts.append(
            f"active_credit_notes ({active_credit_note_total}) exceed "
            f"total_invoiced ({total_invoiced})"
        )

    coherence_status = (
        RESERVATION_FINANCIAL_CLOSEOUT_INCOHERENT
        if coherence_detail_parts
        else RESERVATION_FINANCIAL_CLOSEOUT_COHERENT
    )
    coherence_detail = "; ".join(coherence_detail_parts) or "all checks pass"

    return ReservationFinancialCloseoutSummary(
        total_invoiced=total_invoiced,
        total_paid=total_paid,
        total_settled=total_settled,
        total_refunded=total_refunded,
        total_cashbox_in=total_cashbox_in,
        total_cashbox_out=total_cashbox_out,
        net_balance=net_balance,
        coherence_status=coherence_status,
        coherence_detail=coherence_detail,
    )


def collect_dossier_financial_closeout_blockers(*, scope: str, draft) -> list[str]:
    """Common net financial closeout blockers for Titan and Hahitantsoa (F05).

    Uses the shared net financial projection alongside active commercial invoices,
    active credit notes, executed refunds, pending refund obligations, and allocations
    to enforce bidirectional invoicing & settlement coherence against the effective contract.
    """
    from apps.billing.amendment_projection import project_amendment_finance
    from apps.documents.models import ContractRevisionApplication

    owner_field = _dossier_owner_field(scope)
    owner_filter = {owner_field: draft}
    blockers: list[str] = []

    effective_total = draft.total_amount
    projection = project_amendment_finance(draft=draft, proposed_total=effective_total)

    commercial_invoices = list(
        BillingInvoice.objects.filter(**owner_filter)
        .exclude(invoice_status=BillingInvoiceStatus.CANCELLED)
        .exclude(source_kind=BillingInvoiceSourceKind.INVENTORY_DAMAGE_LOSS_EXCESS_RECEIVABLE)
        .select_related("settlement")
        .prefetch_related("installments", "credit_notes")
    )
    gross_commercial_invoiced = sum((inv.amount for inv in commercial_invoices), Decimal("0.00"))
    active_credit_notes_total = Decimal("0.00")
    gross_commercial_settled = Decimal("0.00")
    for inv in commercial_invoices:
        active_credit_notes_total += sum(
            (
                cn.amount
                for cn in inv.credit_notes.all()
                if cn.status != BillingCreditNoteStatus.CANCELLED
            ),
            Decimal("0.00"),
        )
        settlement = getattr(inv, "settlement", None)
        if inv.invoice_status == BillingInvoiceStatus.SETTLED and settlement is not None:
            gross_commercial_settled += settlement.amount
        else:
            gross_commercial_settled += sum(
                (inst.paid_amount for inst in inv.installments.all()),
                Decimal("0.00"),
            )

    net_commercial_invoiced = gross_commercial_invoiced - active_credit_notes_total
    # Cancelled invoice allocations were already excluded above. Their refunds
    # reduce cash, but must not also reduce active invoice settlements.
    refunds_against_active_settlements = (
        projection["executed_commercial_refunds"]
        - projection["executed_cancelled_invoice_refunds"]
    )
    net_commercial_settled = gross_commercial_settled - refunds_against_active_settlements

    if effective_total > Decimal("0.00"):
        if net_commercial_invoiced < effective_total:
            blockers.append(
                f"commercial_invoicing_incomplete:{effective_total - net_commercial_invoiced}"
            )
        elif net_commercial_invoiced > effective_total:
            blockers.append(f"commercial_over_invoiced:{net_commercial_invoiced - effective_total}")

        if net_commercial_settled < effective_total:
            blockers.append(
                f"commercial_settlement_incomplete:{effective_total - net_commercial_settled}"
            )
        elif net_commercial_settled > effective_total:
            blockers.append(f"commercial_over_settled:{net_commercial_settled - effective_total}")
    else:
        if net_commercial_invoiced > Decimal("0.00"):
            blockers.append(f"commercial_over_invoiced:{net_commercial_invoiced}")
        elif net_commercial_invoiced < Decimal("0.00"):
            blockers.append(f"commercial_invoicing_incomplete:{-net_commercial_invoiced}")
        if net_commercial_settled > Decimal("0.00"):
            blockers.append(f"commercial_over_settled:{net_commercial_settled}")
        elif net_commercial_settled < Decimal("0.00"):
            blockers.append(f"commercial_settlement_incomplete:{-net_commercial_settled}")

    if projection["requires_review"]:
        blockers.append("financial_projection_requires_review")
    else:
        has_commercial_contract_scope = (
            effective_total > Decimal("0.00")
            or bool(commercial_invoices)
            or ContractRevisionApplication.objects.filter(**owner_filter).exists()
        )
        commercial_net = projection["commercial_net"]
        if has_commercial_contract_scope and commercial_net is not None:
            if commercial_net < effective_total:
                blockers.append(f"commercial_net_underpaid:{effective_total - commercial_net}")
            elif commercial_net > effective_total:
                blockers.append(f"commercial_net_overpaid:{commercial_net - effective_total}")

    orphaned_credit_notes = (
        BillingCreditNote.objects.filter(
            **{f"invoice__{owner_field}": draft},
            invoice__invoice_status=BillingInvoiceStatus.CANCELLED,
        )
        .exclude(status=BillingCreditNoteStatus.CANCELLED)
        .count()
    )
    if orphaned_credit_notes > 0:
        blockers.append(f"orphaned_credit_note_on_cancelled_invoice:{orphaned_credit_notes}")

    from apps.payments.models import PaymentStatus

    pending_payments = draft.payments.filter(payment_status=PaymentStatus.PENDING).count()
    if pending_payments > 0:
        blockers.append(f"payments_pending_resolution:{pending_payments}")

    pending_amendment_refunds = BillingRefundObligation.objects.filter(
        **owner_filter,
        contract_revision_application__isnull=False,
        status=BillingRefundObligationStatus.PENDING,
    ).count()
    if pending_amendment_refunds > 0:
        blockers.append(f"pending_amendment_refund_obligation:{pending_amendment_refunds}")

    pending_invoice_refunds = BillingRefundObligation.objects.filter(
        **{f"invoice__{owner_field}": draft},
        status=BillingRefundObligationStatus.PENDING,
    ).count()
    if pending_invoice_refunds > 0:
        blockers.append(f"pending_invoice_refund_obligation:{pending_invoice_refunds}")

    financial = compute_dossier_financial_closeout_summary(scope=scope, draft=draft)
    if financial.coherence_status != RESERVATION_FINANCIAL_CLOSEOUT_COHERENT:
        blockers.append(f"financial_closeout_incoherent:{financial.coherence_detail}")

    return blockers


def compute_reservation_financial_closeout_summary(
    reservation_draft,
) -> ReservationFinancialCloseoutSummary:
    return compute_dossier_financial_closeout_summary(scope="titan", draft=reservation_draft)


def compute_hahitantsoa_financial_closeout_summary(
    hahitantsoa_event_draft,
) -> ReservationFinancialCloseoutSummary:
    """Compute the same financial invariants from Hahitantsoa-owned facts."""
    return compute_dossier_financial_closeout_summary(
        scope="hahitantsoa", draft=hahitantsoa_event_draft
    )


@transaction.atomic
def execute_commercial_closeout(
    *,
    reservation_draft,
    amount: Decimal,
    actor: object | None = None,
    notes: str = "",
) -> BillingInvoice:
    invoice = issue_billing_invoice_for_commercial_closeout(
        reservation_draft=reservation_draft,
        amount=amount,
        actor=actor,
        notes=notes,
    )
    return invoice


def active_billing_invoices():
    return (
        BillingInvoice.objects.select_related(
            "excess_receivable",
            "excess_receivable__settlement_execution",
            "excess_receivable__settlement_execution__settlement",
            "excess_receivable__settlement_execution__settlement__return_operation",
            "excess_receivable__settlement_execution__settlement__return_operation__reservation_draft",
            "document_instance",
            "reservation_draft",
            "reservation_draft__customer",
            "hahitantsoa_event_draft",
            "hahitantsoa_event_draft__customer",
            "settled_by",
            "settlement",
            "settlement__payment",
            "settlement__payment__receipt_document",
            "settlement__settled_by",
            "refund_obligation",
            "refund_obligation__document_instance",
            "refund_obligation__executed_by",
        )
        .prefetch_related(
            "installments",
            "installments__allocations",
            "refund_obligation__refund_payments",
            "refund_obligation__refund_payments__receipt_document",
        )
        .order_by("-issued_at", "-created_at", "id")
    )


@transaction.atomic
def assign_invoice_number(*, invoice: BillingInvoice) -> str:
    if invoice.number:
        return invoice.number

    current_year = timezone.now().year
    try:
        policy = BillingInvoiceNumberingPolicy.objects.select_for_update().get(
            source_kind=invoice.source_kind,
        )
    except BillingInvoiceNumberingPolicy.DoesNotExist:
        prefix = _numbering_prefix_for_source_kind(invoice.source_kind)
        policy = BillingInvoiceNumberingPolicy.objects.create(
            source_kind=invoice.source_kind,
            prefix=prefix,
            next_number=1,
            fiscal_year=current_year,
        )

    if policy.fiscal_year != current_year:
        policy.fiscal_year = current_year
        policy.next_number = 1

    candidate = f"{policy.prefix}{policy.fiscal_year}-{policy.next_number:04d}"

    if BillingInvoice.objects.filter(number=candidate).exists():
        raise BillingLifecycleError(
            f"Invoice number {candidate} already exists.",
            code=BILLING_INVOICE_NUMBERING_FAILED,
        )

    invoice.number = candidate
    invoice.save(update_fields=["number"])

    policy.next_number += 1
    policy.save(update_fields=["next_number", "fiscal_year"])

    return candidate


def _numbering_prefix_for_source_kind(source_kind: str) -> str:
    mapping = {
        BillingInvoiceSourceKind.INVENTORY_DAMAGE_LOSS_EXCESS_RECEIVABLE: "FACT-ER-",
        BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT: "FACT-CC-",
    }
    return mapping.get(source_kind, "FACT-")


@transaction.atomic
def issue_billing_invoice_for_excess_receivable(
    *,
    excess_receivable: InventoryDamageLossExcessReceivable,
    actor: object | None = None,
    notes: str = "",
) -> BillingInvoice:
    locked_receivable = InventoryDamageLossExcessReceivable.objects.select_for_update().get(
        pk=excess_receivable.pk
    )
    locked_receivable = InventoryDamageLossExcessReceivable.objects.select_related(
        "settlement_execution",
        "settlement_execution__settlement",
        "settlement_execution__settlement__return_operation",
        "settlement_execution__settlement__return_operation__reservation_draft",
        "settlement_execution__settlement__return_operation__hahitantsoa_event_draft",
    ).get(pk=locked_receivable.pk)

    if hasattr(locked_receivable, "billing_invoice"):
        raise BillingLifecycleError(
            "A billing invoice already exists for this excess receivable.",
            code=BILLING_INVOICE_ALREADY_EXISTS,
        )

    if locked_receivable.status != InventoryDamageLossExcessReceivableStatus.PENDING_INVOICE:
        raise BillingLifecycleError(
            "Excess receivable must be pending invoice before billing issuance.",
            code=INVALID_BILLING_INVOICE_SOURCE_STATE,
        )

    document_instance = generate_excess_receivable_invoice_document(
        excess_receivable=locked_receivable,
        actor=actor,
        notes=notes,
    )
    return_op = locked_receivable.settlement_execution.settlement.return_operation
    reservation_draft = return_op.reservation_draft
    hahitantsoa_event_draft = return_op.hahitantsoa_event_draft

    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(reservation_draft) or is_hahitantsoa_event_closed(
        hahitantsoa_event_draft
    ):
        raise BillingLifecycleError(
            "Ce dossier est clôturé. Aucune facture ne peut être émise post-clôture.",
            code="dossier_already_closed",
        )

    actor_id = getattr(actor, "pk", None)
    invoice = BillingInvoice.objects.create(
        excess_receivable=locked_receivable,
        document_instance=document_instance,
        reservation_draft=reservation_draft,
        hahitantsoa_event_draft=hahitantsoa_event_draft,
        source_kind=BillingInvoiceSourceKind.INVENTORY_DAMAGE_LOSS_EXCESS_RECEIVABLE,
        invoice_status=BillingInvoiceStatus.OPEN,
        amount=locked_receivable.amount,
        issued_at=timezone.now(),
        notes=notes,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )

    record_audit_event_on_commit(
        actor=actor,
        action="billing.invoice_issued",
        target_type="billing_invoice",
        target_id=str(invoice.id),
        metadata={
            "excess_receivable_id": str(locked_receivable.id),
            "document_instance_id": str(document_instance.id),
            "amount": str(invoice.amount),
            "source_kind": invoice.source_kind,
        },
    )

    assign_invoice_number(invoice=invoice)

    return invoice


@transaction.atomic
def issue_billing_invoice_for_commercial_closeout(
    *,
    reservation_draft,
    amount: Decimal,
    actor: object | None = None,
    notes: str = "",
) -> BillingInvoice:
    if amount <= Decimal("0.00"):
        raise BillingLifecycleError(
            "Commercial closeout invoice amount must be positive.",
            code=INVALID_BILLING_INVOICE_SOURCE_STATE,
        )

    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(reservation_draft):
        raise BillingLifecycleError(
            "Ce dossier est clôturé. Aucune facture ne peut être émise post-clôture.",
            code="dossier_already_closed",
        )

    draft_model = type(reservation_draft)
    reservation_draft = draft_model.objects.select_for_update().get(pk=reservation_draft.pk)
    if (
        BillingInvoice.objects.filter(
            reservation_draft=reservation_draft,
            source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
            document_instance__template_key__in=("titan.invoice.v1", "hahitantsoa.invoice.v1"),
        )
        .exclude(invoice_status=BillingInvoiceStatus.CANCELLED)
        .exists()
    ):
        raise BillingLifecycleError(
            "Une facture finale est déjà comptabilisée pour ce dossier.",
            code=BILLING_INVOICE_ALREADY_EXISTS,
        )

    actor_id = getattr(actor, "pk", None)
    invoice = BillingInvoice.objects.create(
        excess_receivable=None,
        document_instance=None,
        reservation_draft=reservation_draft,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        invoice_status=BillingInvoiceStatus.OPEN,
        amount=amount,
        issued_at=timezone.now(),
        notes=notes,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )

    record_audit_event_on_commit(
        actor=actor,
        action="billing.invoice_issued",
        target_type="billing_invoice",
        target_id=str(invoice.id),
        metadata={
            "reservation_draft_id": str(reservation_draft.pk),
            "amount": str(invoice.amount),
            "source_kind": invoice.source_kind,
        },
    )

    assign_invoice_number(invoice=invoice)

    return invoice


@transaction.atomic
def issue_billing_invoice_for_hahitantsoa_closeout(
    *,
    hahitantsoa_event_draft,
    amount: Decimal,
    actor: object | None = None,
    notes: str = "",
) -> BillingInvoice:
    if amount <= Decimal("0.00"):
        raise BillingLifecycleError(
            "Hahitantsoa closeout invoice amount must be positive.",
            code=INVALID_BILLING_INVOICE_SOURCE_STATE,
        )

    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed

    if is_hahitantsoa_event_closed(hahitantsoa_event_draft):
        raise BillingLifecycleError(
            "Cet événement est clôturé. Aucune facture ne peut être émise post-clôture.",
            code="dossier_already_closed",
        )

    draft_model = type(hahitantsoa_event_draft)
    locked_draft = draft_model.objects.select_for_update().get(pk=hahitantsoa_event_draft.pk)
    hahitantsoa_event_draft = locked_draft
    if (
        BillingInvoice.objects.filter(
            hahitantsoa_event_draft=hahitantsoa_event_draft,
            source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
            document_instance__template_key__in=("titan.invoice.v1", "hahitantsoa.invoice.v1"),
        )
        .exclude(invoice_status=BillingInvoiceStatus.CANCELLED)
        .exists()
    ):
        raise BillingLifecycleError(
            "Une facture finale est déjà comptabilisée pour ce dossier.",
            code=BILLING_INVOICE_ALREADY_EXISTS,
        )

    actor_id = getattr(actor, "pk", None)
    invoice = BillingInvoice.objects.create(
        excess_receivable=None,
        document_instance=None,
        reservation_draft=None,
        hahitantsoa_event_draft=hahitantsoa_event_draft,
        source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        invoice_status=BillingInvoiceStatus.OPEN,
        amount=amount,
        issued_at=timezone.now(),
        notes=notes,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )

    record_audit_event_on_commit(
        actor=actor,
        action="billing.invoice_issued",
        target_type="billing_invoice",
        target_id=str(invoice.id),
        metadata={
            "hahitantsoa_event_draft_id": str(hahitantsoa_event_draft.pk),
            "amount": str(invoice.amount),
            "source_kind": invoice.source_kind,
        },
    )
    assign_invoice_number(invoice=invoice)
    return invoice


@transaction.atomic
def settle_billing_invoice(
    *,
    invoice: BillingInvoice,
    payment: Payment,
    actor: object | None = None,
    notes: str = "",
) -> BillingInvoiceSettlementResult:
    locked_invoice = BillingInvoice.objects.select_for_update().get(pk=invoice.pk)
    locked_invoice = BillingInvoice.objects.select_related(
        "settlement", "reservation_draft", "hahitantsoa_event_draft"
    ).get(pk=locked_invoice.pk)
    locked_payment = Payment.objects.select_for_update().get(pk=payment.pk)
    locked_payment = Payment.objects.select_related(
        "reservation_draft", "hahitantsoa_event_draft"
    ).get(pk=locked_payment.pk)

    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(locked_invoice.reservation_draft_id) or is_hahitantsoa_event_closed(
        locked_invoice.hahitantsoa_event_draft_id
    ):
        raise BillingLifecycleError(
            "Ce dossier est clôturé. Aucun règlement n'est autorisé post-clôture.",
            code="dossier_already_closed",
        )

    if locked_payment.payment_kind == PaymentKind.REFUND:
        raise BillingLifecycleError(
            "Un remboursement ne peut pas être imputé au règlement d'une facture.",
            code=INVALID_BILLING_SETTLEMENT_PAYMENT,
        )
    if locked_payment.payment_kind == PaymentKind.CAUTION:
        raise BillingLifecycleError(
            "Un paiement de caution ne peut pas être imputé au règlement d'une facture.",
            code=INVALID_BILLING_SETTLEMENT_PAYMENT,
        )

    if locked_invoice.invoice_status != BillingInvoiceStatus.OPEN:
        raise BillingLifecycleError(
            "Billing invoice must be open before settlement.",
            code=INVALID_BILLING_INVOICE_STATUS,
        )

    if hasattr(locked_invoice, "settlement"):
        raise BillingLifecycleError(
            "Billing invoice is already settled.",
            code=INVALID_BILLING_INVOICE_STATUS,
        )

    if locked_invoice.installments.exists():
        raise BillingLifecycleError(
            "Billing invoices with an installment schedule cannot be settled via a single payment.",
            code=BILLING_INVOICE_HAS_INSTALLMENTS,
        )

    if hasattr(locked_payment, "billing_invoice_settlement"):
        raise BillingLifecycleError(
            "Billing settlements cannot reuse a payment already linked to a settlement.",
            code=BILLING_SETTLEMENT_PAYMENT_ALREADY_USED,
        )

    if hasattr(locked_payment, "billing_installment_allocation"):
        raise BillingLifecycleError(
            ("Billing settlements cannot reuse a payment already allocated to an installment."),
            code=BILLING_SETTLEMENT_PAYMENT_ALREADY_USED,
        )

    if locked_payment.payment_status not in CONFIRMED_PAYMENT_STATUS_VALUES:
        raise BillingLifecycleError(
            "Billing settlements require a confirmed or reconciled payment.",
            code=INVALID_BILLING_SETTLEMENT_PAYMENT,
        )

    if locked_payment.amount != locked_invoice.amount:
        raise BillingLifecycleError(
            "Billing settlements currently require an exact payment amount match.",
            code=INVALID_BILLING_SETTLEMENT_PAYMENT,
        )

    if locked_invoice.reservation_draft_id is not None:
        if locked_payment.reservation_draft_id != locked_invoice.reservation_draft_id:
            raise BillingLifecycleError(
                "Billing settlements require a payment linked to the same reservation draft.",
                code=INVALID_BILLING_SETTLEMENT_PAYMENT,
            )
    if locked_invoice.hahitantsoa_event_draft_id is not None:
        if locked_payment.hahitantsoa_event_draft_id != locked_invoice.hahitantsoa_event_draft_id:
            raise BillingLifecycleError(
                "Billing settlements require a payment linked to the same Hahitantsoa event draft.",
                code=INVALID_BILLING_SETTLEMENT_PAYMENT,
            )

    actor_id = getattr(actor, "pk", None)
    settled_at = timezone.now()
    settlement = BillingInvoiceSettlement.objects.create(
        invoice=locked_invoice,
        payment=locked_payment,
        amount=locked_invoice.amount,
        settled_at=settled_at,
        settled_by_id=actor_id,
        notes=notes,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )

    locked_invoice.invoice_status = BillingInvoiceStatus.SETTLED
    locked_invoice.settled_at = settled_at
    locked_invoice.settled_by_id = actor_id
    locked_invoice.notes = notes or locked_invoice.notes
    locked_invoice.updated_by_id = actor_id
    locked_invoice.full_clean()
    locked_invoice.save()

    record_audit_event_on_commit(
        actor=actor,
        action="billing.invoice_settled",
        target_type="billing_invoice",
        target_id=str(locked_invoice.id),
        metadata={
            "payment_id": str(locked_payment.id),
            "settlement_id": str(settlement.id),
            "amount": str(settlement.amount),
        },
    )
    return BillingInvoiceSettlementResult(invoice=locked_invoice, settlement=settlement)


@transaction.atomic
def cancel_billing_invoice(
    *,
    invoice: BillingInvoice,
    actor: object | None = None,
    notes: str = "",
) -> BillingInvoice:
    locked_invoice = BillingInvoice.objects.select_for_update().get(pk=invoice.pk)
    locked_invoice = BillingInvoice.objects.select_related("settlement").get(pk=locked_invoice.pk)

    if locked_invoice.invoice_status != BillingInvoiceStatus.OPEN:
        raise BillingLifecycleError(
            "Billing invoice must be open before cancellation.",
            code=INVALID_BILLING_INVOICE_CANCEL_STATE,
        )

    if hasattr(locked_invoice, "settlement"):
        raise BillingLifecycleError(
            "Billing invoice is already settled.",
            code=INVALID_BILLING_INVOICE_STATUS,
        )

    if locked_invoice.installments.filter(paid_amount__gt=Decimal("0.00")).exists():
        raise BillingLifecycleError(
            (
                "Billing invoices with installment payments cannot be cancelled"
                " directly; cancellation requires the future credit-note/refund"
                " workflow."
            ),
            code=BILLING_INVOICE_HAS_INSTALLMENT_PAYMENTS,
        )

    actor_id = getattr(actor, "pk", None)
    locked_invoice.invoice_status = BillingInvoiceStatus.CANCELLED
    if notes:
        locked_invoice.notes = notes
    locked_invoice.updated_by_id = actor_id
    locked_invoice.full_clean()
    locked_invoice.save()

    record_audit_event_on_commit(
        actor=actor,
        action="billing.invoice_cancelled",
        target_type="billing_invoice",
        target_id=str(locked_invoice.id),
        metadata={
            "amount": str(locked_invoice.amount),
            "source_kind": locked_invoice.source_kind,
        },
    )
    return locked_invoice


def active_billing_invoice_installments():
    return BillingInvoiceInstallment.objects.select_related(
        "invoice",
        "invoice__reservation_draft",
        "created_by",
        "updated_by",
    ).order_by("due_at", "created_at", "id")


def validate_inv009_installment_schedule(
    *,
    invoice: BillingInvoice,
    installments: list[BillingInstallmentItem],
) -> None:
    if invoice.source_kind != BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT:
        return

    if invoice.reservation_draft_id is None:
        return

    start_at = invoice.reservation_draft.start_at
    if start_at is None:
        return

    presets = billing_installment_due_date_presets(start_at=start_at)
    if presets is None:
        return

    if len(installments) != 2:
        raise BillingLifecycleError(
            "INV-009 requires exactly 2 installments (50% at J-30, balance at J-10).",
            code=BILLING_INSTALLMENT_INV009_VIOLATION,
        )

    j30_target = presets.j30
    j10_target = presets.j10
    first, second = installments[0], installments[1]

    if first.due_at != j30_target:
        raise BillingLifecycleError(
            f"INV-009 requires first installment due at J-30 ({j30_target.date()}), "
            f"got {first.due_at.date()}.",
            code=BILLING_INSTALLMENT_INV009_VIOLATION,
        )
    if second.due_at != j10_target:
        raise BillingLifecycleError(
            f"INV-009 requires second installment due at J-10 ({j10_target.date()}), "
            f"got {second.due_at.date()}.",
            code=BILLING_INSTALLMENT_INV009_VIOLATION,
        )

    half = invoice.amount / Decimal("2")
    if first.amount != half:
        raise BillingLifecycleError(
            f"INV-009 requires first installment to be 50% of invoice "
            f"({half}), got {first.amount}.",
            code=BILLING_INSTALLMENT_INV009_VIOLATION,
        )
    if second.amount != half:
        raise BillingLifecycleError(
            f"INV-009 requires second installment to be 50% of invoice "
            f"({half}), got {second.amount}.",
            code=BILLING_INSTALLMENT_INV009_VIOLATION,
        )


@transaction.atomic
def create_billing_invoice_installments(
    *,
    invoice: BillingInvoice,
    installments: list[BillingInstallmentItem],
    actor: object | None = None,
    notes: str = "",
) -> list[BillingInvoiceInstallment]:
    if not installments:
        raise BillingLifecycleError(
            "At least one installment is required.",
            code=INVALID_BILLING_INSTALLMENT_ITEM,
        )

    locked_invoice = BillingInvoice.objects.select_for_update().get(pk=invoice.pk)

    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(locked_invoice.reservation_draft_id) or is_hahitantsoa_event_closed(
        locked_invoice.hahitantsoa_event_draft_id
    ):
        raise BillingLifecycleError(
            (
                "Ce dossier est clôturé. Aucune modification d'échéancier "
                "n'est autorisée post-clôture."
            ),
            code="dossier_already_closed",
        )

    if locked_invoice.invoice_status != BillingInvoiceStatus.OPEN:
        raise BillingLifecycleError(
            "Billing invoice must be open before creating an installment schedule.",
            code=INVALID_BILLING_INVOICE_STATUS,
        )

    if hasattr(locked_invoice, "settlement"):
        raise BillingLifecycleError(
            (
                "Billing invoices with a single-payment settlement cannot take"
                " an installment schedule."
            ),
            code=BILLING_INVOICE_SETTLEMENT_EXISTS,
        )

    if locked_invoice.installments.exists():
        raise BillingLifecycleError(
            "Billing invoice already has an installment schedule.",
            code=BILLING_INSTALLMENT_SCHEDULE_EXISTS,
        )

    total = Decimal("0.00")
    for item in installments:
        if item.amount is None or item.amount <= 0:
            raise BillingLifecycleError(
                "Installment amounts must be greater than zero.",
                code=INVALID_BILLING_INSTALLMENT_ITEM,
            )
        if item.due_at is None:
            raise BillingLifecycleError(
                "Installment due dates are required.",
                code=INVALID_BILLING_INSTALLMENT_ITEM,
            )
        total += item.amount

    if total != locked_invoice.amount:
        raise BillingLifecycleError(
            "Installment totals must match the invoice amount.",
            code=BILLING_INSTALLMENT_TOTAL_MISMATCH,
        )

    validate_inv009_installment_schedule(
        invoice=locked_invoice,
        installments=installments,
    )

    actor_id = getattr(actor, "pk", None)
    created = []
    for item in installments:
        installment = BillingInvoiceInstallment.objects.create(
            invoice=locked_invoice,
            amount=item.amount,
            paid_amount=Decimal("0.00"),
            due_at=item.due_at,
            status=BillingInstallmentStatus.UNPAID,
            notes=notes,
            created_by_id=actor_id,
            updated_by_id=actor_id,
        )
        created.append(installment)

    record_audit_event_on_commit(
        actor=actor,
        action="billing.installment_schedule_created",
        target_type="billing_invoice",
        target_id=str(locked_invoice.id),
        metadata={
            "installment_count": len(created),
            "invoice_amount": str(locked_invoice.amount),
            "installment_total": str(total),
        },
    )
    return created


@transaction.atomic
def allocate_payment_to_installment(
    *,
    installment: BillingInvoiceInstallment,
    payment: Payment,
    actor: object | None = None,
    notes: str = "",
) -> BillingInstallmentAllocationResult:
    locked_installment = BillingInvoiceInstallment.objects.select_for_update().get(
        pk=installment.pk
    )
    locked_installment = BillingInvoiceInstallment.objects.select_related(
        "invoice",
        "invoice__reservation_draft",
        "invoice__hahitantsoa_event_draft",
    ).get(pk=locked_installment.pk)
    locked_payment = Payment.objects.select_for_update().get(pk=payment.pk)
    locked_payment = Payment.objects.select_related(
        "reservation_draft", "hahitantsoa_event_draft"
    ).get(pk=locked_payment.pk)
    locked_invoice = BillingInvoice.objects.select_for_update().get(
        pk=locked_installment.invoice_id
    )

    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(locked_invoice.reservation_draft_id) or is_hahitantsoa_event_closed(
        locked_invoice.hahitantsoa_event_draft_id
    ):
        raise BillingLifecycleError(
            "Ce dossier est clôturé. Aucun règlement d'échéance n'est autorisé post-clôture.",
            code="dossier_already_closed",
        )

    if locked_payment.payment_kind == PaymentKind.REFUND:
        raise BillingLifecycleError(
            "Un remboursement ne peut pas être imputé au règlement d'une facture.",
            code=INVALID_BILLING_INSTALLMENT_ALLOCATION,
        )
    if locked_payment.payment_kind == PaymentKind.CAUTION:
        raise BillingLifecycleError(
            "Un paiement de caution ne peut pas être imputé au règlement d'une facture.",
            code=INVALID_BILLING_INSTALLMENT_ALLOCATION,
        )

    if locked_invoice.invoice_status != BillingInvoiceStatus.OPEN:
        raise BillingLifecycleError(
            "Billing invoice must be open before allocating a payment to an installment.",
            code=INVALID_BILLING_INVOICE_STATUS,
        )

    if hasattr(locked_invoice, "settlement"):
        raise BillingLifecycleError(
            (
                "Billing invoices with a single-payment settlement cannot take"
                " installment allocations."
            ),
            code=BILLING_INVOICE_SETTLEMENT_EXISTS,
        )

    if locked_installment.status == BillingInstallmentStatus.PAID:
        raise BillingLifecycleError(
            "Billing installment is already fully paid.",
            code=BILLING_INSTALLMENT_ALREADY_PAID,
        )

    if hasattr(locked_payment, "billing_installment_allocation"):
        raise BillingLifecycleError(
            "Installment allocations cannot reuse a payment already linked to an allocation.",
            code=BILLING_INSTALLMENT_PAYMENT_ALREADY_USED,
        )

    if hasattr(locked_payment, "billing_invoice_settlement"):
        raise BillingLifecycleError(
            (
                "Installment allocations cannot reuse a payment already linked to"
                " a billing settlement."
            ),
            code=BILLING_INSTALLMENT_PAYMENT_ALREADY_USED,
        )

    if locked_payment.payment_status not in CONFIRMED_PAYMENT_STATUS_VALUES:
        raise BillingLifecycleError(
            "Installment allocations require a confirmed or reconciled payment.",
            code=INVALID_BILLING_INSTALLMENT_ALLOCATION,
        )

    remaining = locked_installment.amount - locked_installment.paid_amount
    if locked_payment.amount > remaining:
        raise BillingLifecycleError(
            "Payment amount exceeds the remaining installment balance.",
            code=INVALID_BILLING_INSTALLMENT_ALLOCATION,
        )

    if locked_invoice.reservation_draft_id is not None:
        if locked_payment.reservation_draft_id != locked_invoice.reservation_draft_id:
            raise BillingLifecycleError(
                "Installment allocations require a payment linked to the same reservation draft.",
                code=INVALID_BILLING_INSTALLMENT_ALLOCATION,
            )
    if locked_invoice.hahitantsoa_event_draft_id is not None:
        if locked_payment.hahitantsoa_event_draft_id != locked_invoice.hahitantsoa_event_draft_id:
            raise BillingLifecycleError(
                "Installment allocations require a payment linked to the same "
                "Hahitantsoa event draft.",
                code=INVALID_BILLING_INSTALLMENT_ALLOCATION,
            )

    actor_id = getattr(actor, "pk", None)
    new_paid = locked_installment.paid_amount + locked_payment.amount
    if new_paid == locked_installment.amount:
        locked_installment.status = BillingInstallmentStatus.PAID
    else:
        locked_installment.status = BillingInstallmentStatus.PARTIALLY_PAID
    locked_installment.paid_amount = new_paid
    locked_installment.notes = notes or locked_installment.notes
    locked_installment.updated_by_id = actor_id
    locked_installment.full_clean()
    locked_installment.save()

    allocated_at = timezone.now()
    allocation = BillingInstallmentAllocation.objects.create(
        installment=locked_installment,
        payment=locked_payment,
        amount=locked_payment.amount,
        allocated_at=allocated_at,
        allocated_by_id=actor_id,
        notes=notes,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )

    record_audit_event_on_commit(
        actor=actor,
        action="billing.installment_payment_allocated",
        target_type="billing_invoice_installment",
        target_id=str(locked_installment.id),
        metadata={
            "payment_id": str(locked_payment.id),
            "allocation_id": str(allocation.id),
            "amount": str(allocation.amount),
            "installment_status": locked_installment.status,
        },
    )

    all_installments = list(locked_invoice.installments.all())
    if all_installments and all(
        i.status == BillingInstallmentStatus.PAID for i in all_installments
    ):
        locked_invoice.invoice_status = BillingInvoiceStatus.SETTLED
        locked_invoice.settled_at = allocated_at
        locked_invoice.settled_by_id = actor_id
        locked_invoice.updated_by_id = actor_id
        locked_invoice.full_clean()
        locked_invoice.save()
        record_audit_event_on_commit(
            actor=actor,
            action="billing.invoice_auto_settled",
            target_type="billing_invoice",
            target_id=str(locked_invoice.id),
            metadata={
                "amount": str(locked_invoice.amount),
                "final_installment_id": str(locked_installment.id),
            },
        )
    return BillingInstallmentAllocationResult(installment=locked_installment, allocation=allocation)


@transaction.atomic
def create_billing_invoice_refund_obligation(
    *,
    invoice: BillingInvoice,
    actor: object | None = None,
    notes: str = "",
) -> BillingRefundObligation:
    locked_invoice = BillingInvoice.objects.select_for_update().get(pk=invoice.pk)
    locked_invoice = BillingInvoice.objects.select_related("refund_obligation").get(
        pk=locked_invoice.pk
    )

    if locked_invoice.invoice_status != BillingInvoiceStatus.OPEN:
        raise BillingLifecycleError(
            "Billing invoice must be open before creating a refund obligation.",
            code=INVALID_BILLING_INVOICE_STATUS,
        )

    if hasattr(locked_invoice, "refund_obligation"):
        raise BillingLifecycleError(
            "Billing invoice already has a refund obligation.",
            code=BILLING_INVOICE_ALREADY_CORRECTED,
        )

    has_allocations = locked_invoice.installments.filter(paid_amount__gt=Decimal("0.00")).exists()
    if not has_allocations:
        raise BillingLifecycleError(
            (
                "Billing invoice correction requires applied installment payments;"
                " use cancel for unpaid schedules."
            ),
            code=BILLING_INVOICE_CORRECTION_NOT_APPLICABLE,
        )

    refund_amount = locked_invoice.installments.aggregate(total=Sum("paid_amount"))[
        "total"
    ] or Decimal("0.00")

    actor_id = getattr(actor, "pk", None)
    locked_invoice.invoice_status = BillingInvoiceStatus.CANCELLED
    if notes:
        locked_invoice.notes = notes
    locked_invoice.updated_by_id = actor_id
    locked_invoice.full_clean()
    locked_invoice.save()

    obligation = BillingRefundObligation.objects.create(
        invoice=locked_invoice,
        refund_amount=refund_amount,
        status=BillingRefundObligationStatus.PENDING,
        notes=notes,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )

    record_audit_event_on_commit(
        actor=actor,
        action="billing.invoice_cancelled",
        target_type="billing_invoice",
        target_id=str(locked_invoice.id),
        metadata={
            "amount": str(locked_invoice.amount),
            "source_kind": locked_invoice.source_kind,
            "reason": "correction",
        },
    )
    record_audit_event_on_commit(
        actor=actor,
        action="billing.invoice_refund_obligation_created",
        target_type="billing_refund_obligation",
        target_id=str(obligation.id),
        metadata={
            "invoice_id": str(locked_invoice.id),
            "refund_amount": str(refund_amount),
            "status": obligation.status,
        },
    )
    return obligation


@transaction.atomic
def execute_billing_refund_obligation(
    *,
    obligation: BillingRefundObligation,
    actor: object | None = None,
    notes: str | None = None,
) -> BillingRefundExecutionResult:
    # Lock the owning dossier BEFORE locking the obligation to preserve global lock ordering
    # and serialize execution against concurrent contract amendment applications (F02).
    owner_meta = (
        BillingRefundObligation.objects.filter(pk=obligation.pk)
        .values(
            "reservation_draft_id",
            "hahitantsoa_event_draft_id",
            "invoice__reservation_draft_id",
            "invoice__hahitantsoa_event_draft_id",
        )
        .first()
    )
    if owner_meta is None:
        raise BillingRefundObligation.DoesNotExist("Billing refund obligation not found.")
    locked_dossier = None
    dossier_scope = None
    res_id = owner_meta["reservation_draft_id"] or owner_meta["invoice__reservation_draft_id"]
    hah_id = (
        owner_meta["hahitantsoa_event_draft_id"]
        or owner_meta["invoice__hahitantsoa_event_draft_id"]
    )
    if res_id is not None:
        from apps.reservations.models import ReservationDraft

        locked_dossier = ReservationDraft.objects.select_for_update().get(pk=res_id)
        dossier_scope = "titan"
    elif hah_id is not None:
        from apps.hahitantsoa.models import HahitantsoaEventDraft

        locked_dossier = HahitantsoaEventDraft.objects.select_for_update().get(pk=hah_id)
        dossier_scope = "hahitantsoa"

    locked_obligation = BillingRefundObligation.objects.select_for_update().get(pk=obligation.pk)
    locked_obligation = BillingRefundObligation.objects.select_related(
        "invoice",
        "invoice__reservation_draft",
        "invoice__reservation_draft__customer",
        "invoice__hahitantsoa_event_draft",
        "reservation_draft",
        "reservation_draft__customer",
        "hahitantsoa_event_draft",
        "contract_revision_application",
        "document_instance",
        "executed_by",
    ).get(pk=locked_obligation.pk)

    existing_payment = (
        Payment.objects.select_for_update()
        .filter(billing_refund_obligation=locked_obligation)
        .first()
    )
    if existing_payment is not None:
        existing_payment = Payment.objects.select_related(
            "receipt_document", "billing_refund_obligation"
        ).get(pk=existing_payment.pk)
    if locked_obligation.status == BillingRefundObligationStatus.EXECUTED:
        if existing_payment is None:
            raise BillingLifecycleError(
                "Executed billing refund obligation is missing its refund payment link.",
                code=BILLING_INVOICE_ALREADY_CORRECTED,
            )
        return BillingRefundExecutionResult(obligation=locked_obligation, payment=existing_payment)

    if locked_obligation.status == BillingRefundObligationStatus.SUPERSEDED:
        raise BillingLifecycleError(
            "Cette obligation de remboursement est obsolète et a été remplacée.",
            code=REFUND_OBLIGATION_SUPERSEDED,
        )

    if locked_obligation.contract_revision_application_id is not None:
        from apps.billing.amendment_projection import project_amendment_finance
        from apps.documents.models import ContractRevisionApplication

        if locked_dossier is None or locked_dossier.is_deleted:
            raise BillingLifecycleError(
                "Le dossier associé au remboursement d'avenant est introuvable ou supprimé.",
                code=REFUND_OBLIGATION_OBSOLETE_REVISION,
            )
        if dossier_scope == "titan":
            from apps.reservations.closeout import is_reservation_closed

            if is_reservation_closed(locked_dossier.pk):
                raise BillingLifecycleError(
                    "Ce dossier est clôturé. Aucun remboursement d'avenant n'est autorisé.",
                    code="dossier_already_closed",
                )
            owner_filter = {"reservation_draft_id": locked_dossier.pk}
        else:
            from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed

            if is_hahitantsoa_event_closed(locked_dossier.pk):
                raise BillingLifecycleError(
                    "Cet événement est clôturé. Aucun remboursement d'avenant n'est autorisé.",
                    code="dossier_already_closed",
                )
            owner_filter = {"hahitantsoa_event_draft_id": locked_dossier.pk}

        latest_app = (
            ContractRevisionApplication.objects.filter(**owner_filter)
            .order_by("-revision_number")
            .first()
        )
        if (
            latest_app is None
            or latest_app.pk != locked_obligation.contract_revision_application_id
        ):
            raise BillingLifecycleError(
                "Cette obligation de remboursement appartient à une révision contractuelle "
                "obsolète.",
                code=REFUND_OBLIGATION_OBSOLETE_REVISION,
            )

        projection = project_amendment_finance(
            draft=locked_dossier, proposed_total=locked_dossier.total_amount
        )
        if projection["requires_review"]:
            raise BillingLifecycleError(
                "La situation financière du dossier exige une revue manuelle avant remboursement.",
                code="amendment_finance_requires_review",
            )
        reimbursable = projection["projected_overpayment"] or Decimal("0.00")
        if reimbursable < locked_obligation.refund_amount:
            raise BillingLifecycleError(
                (
                    f"Le trop-perçu remboursable actuel ({reimbursable} Ar) ne justifie plus "
                    f"l'obligation de {locked_obligation.refund_amount} Ar."
                ),
                code=REFUND_OBLIGATION_EXCEEDS_OVERPAYMENT,
            )

    actor_id = getattr(actor, "pk", None)
    payment_notes = notes if notes is not None else locked_obligation.notes
    target_reservation = locked_obligation.reservation_draft or (
        locked_obligation.invoice.reservation_draft if locked_obligation.invoice_id else None
    )
    target_hahitantsoa = locked_obligation.hahitantsoa_event_draft or (
        locked_obligation.invoice.hahitantsoa_event_draft if locked_obligation.invoice_id else None
    )
    source_label = (
        "Amendment partial refund"
        if locked_obligation.contract_revision_application_id
        else "Billing invoice refund"
    )
    payment = existing_payment or Payment.objects.create(
        reservation_draft=target_reservation,
        hahitantsoa_event_draft=target_hahitantsoa,
        payment_kind="refund",
        payment_method="bank_transfer",
        payment_status="pending",
        amount=locked_obligation.refund_amount,
        billing_refund_obligation=locked_obligation,
        source_label=source_label,
        notes=payment_notes or "",
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )

    if payment.payment_status == "pending":
        refund_result = confirm_refund_payment(
            payment=payment,
            actor=actor,
            notes=payment_notes,
        )
        payment = refund_result.payment
        document_instance = refund_result.receipt_document
    else:
        document_instance = payment.receipt_document

    executed_at = payment.paid_at or timezone.now()
    locked_obligation.status = BillingRefundObligationStatus.EXECUTED
    locked_obligation.document_instance = document_instance
    locked_obligation.executed_at = executed_at
    locked_obligation.executed_by_id = actor_id
    if notes is not None:
        locked_obligation.notes = notes
    locked_obligation.updated_by_id = actor_id
    locked_obligation.full_clean()
    locked_obligation.save()

    record_audit_event_on_commit(
        actor=actor,
        action="billing.refund_obligation_executed",
        target_type="billing_refund_obligation",
        target_id=str(locked_obligation.id),
        metadata={
            "invoice_id": str(locked_obligation.invoice_id)
            if locked_obligation.invoice_id
            else None,
            "contract_revision_application_id": (
                str(locked_obligation.contract_revision_application_id)
                if locked_obligation.contract_revision_application_id
                else None
            ),
            "payment_id": str(payment.id),
            "document_instance_id": str(document_instance.id) if document_instance else None,
            "refund_amount": str(locked_obligation.refund_amount),
            "status": locked_obligation.status,
        },
    )
    return BillingRefundExecutionResult(obligation=locked_obligation, payment=payment)


def active_credit_notes():
    """Return a queryset of all active credit notes."""
    return BillingCreditNote.objects.select_related(
        "invoice",
        "invoice__reservation_draft",
        "invoice__reservation_draft__customer",
    )


@transaction.atomic
def issue_credit_note(
    *,
    invoice: BillingInvoice,
    amount: Decimal,
    reason: str,
    actor: object | None = None,
    notes: str | None = None,
) -> BillingCreditNote:
    """Issue a credit note for a billing invoice."""
    locked_invoice = BillingInvoice.objects.select_for_update().get(pk=invoice.pk)

    if locked_invoice.invoice_status in (BillingInvoiceStatus.SETTLED,):
        raise BillingLifecycleError(
            "Cannot issue a credit note for a settled invoice.",
            code=BILLING_INVOICE_ALREADY_CORRECTED,
        )

    if amount <= Decimal("0.00"):
        raise BillingLifecycleError(
            "Credit note amount must be positive.",
            code=INVALID_BILLING_INVOICE_SOURCE_STATE,
        )

    if amount > locked_invoice.amount:
        raise BillingLifecycleError(
            "Credit note amount cannot exceed the invoice amount.",
            code=INVALID_BILLING_INVOICE_SOURCE_STATE,
        )

    actor_id = getattr(actor, "pk", None)

    credit_note = BillingCreditNote.objects.create(
        invoice=locked_invoice,
        amount=amount,
        reason=reason,
        issued_at=timezone.now(),
        notes=notes or "",
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )

    record_audit_event_on_commit(
        actor=actor,
        action="billing.credit_note_issued",
        target_type="billing_credit_note",
        target_id=str(credit_note.id),
        metadata={
            "invoice_id": str(locked_invoice.id),
            "amount": str(amount),
            "reason": reason,
        },
    )

    return credit_note


@transaction.atomic
def cancel_credit_note(
    *,
    credit_note: BillingCreditNote,
    actor: object | None = None,
    notes: str = "",
) -> BillingCreditNote:
    """Cancel an issued credit note."""
    locked_note = BillingCreditNote.objects.select_for_update().get(pk=credit_note.pk)

    if locked_note.status == BillingCreditNoteStatus.CANCELLED:
        raise BillingLifecycleError(
            "Credit note is already cancelled.",
            code=CREDIT_NOTE_ALREADY_CANCELLED,
        )

    if locked_note.status == BillingCreditNoteStatus.APPLIED:
        raise BillingLifecycleError(
            "Cannot cancel a credit note that has already been applied.",
            code=INVALID_CREDIT_NOTE_CANCEL_STATE,
        )

    actor_id = getattr(actor, "pk", None)
    locked_note.status = BillingCreditNoteStatus.CANCELLED
    if notes:
        locked_note.notes = notes
    locked_note.updated_by_id = actor_id
    locked_note.full_clean()
    locked_note.save()

    record_audit_event_on_commit(
        actor=actor,
        action="billing.credit_note_cancelled",
        target_type="billing_credit_note",
        target_id=str(locked_note.id),
        metadata={
            "invoice_id": str(locked_note.invoice_id),
            "amount": str(locked_note.amount),
        },
    )
    return locked_note
