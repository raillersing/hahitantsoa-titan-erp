from __future__ import annotations

import csv
import hashlib
import io
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.audit.services import record_audit_event_on_commit
from apps.billing.models import BillingRefundObligation, BillingRefundObligationStatus
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.documents.payment_receipts import (
    PAYMENT_RECEIPT_TEMPLATE_KEY as SHARED_PAYMENT_RECEIPT_TEMPLATE_KEY,
)
from apps.documents.payment_receipts import (
    payment_receipt_template_key,
)
from apps.documents.registry import get_document_template_definition
from apps.documents.runtime import generate_document_instance_html
from apps.finance.models import (
    FinanceAccount,
    FinanceAccountKind,
    FinanceBusinessScope,
    FinancialCategory,
    FinancialJournalDirection,
)
from apps.finance.services import record_financial_journal_entry
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.inventory.models import (
    InventoryCautionRefundObligation,
    InventoryCautionRefundObligationStatus,
)
from apps.notifications.services import create_payment_confirmation_notification
from apps.payments.gateway import (
    CallbackValidationResult,
    GatewayInitiateResult,
    PaymentGatewayError,
    get_payment_gateway_adapter,
)
from apps.payments.models import (
    Payment,
    PaymentKind,
    PaymentMethod,
    PaymentReconciliationAllocation,
    PaymentReconciliationImport,
    PaymentReconciliationImportStatus,
    PaymentReconciliationLine,
    PaymentReconciliationLineStatus,
    PaymentStatus,
)
from apps.reservations.models import ReservationDraft, ReservationDraftStatus

PAYMENT_RECEIPT_TEMPLATE_KEY = SHARED_PAYMENT_RECEIPT_TEMPLATE_KEY
PAYMENT_REFUND_RECEIPT_TEMPLATE_KEY = "shared.payment_refund_receipt.v1"


class PaymentLifecycleError(ValueError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


PaymentServiceError = PaymentLifecycleError


INVALID_PAYMENT_CONFIRMATION_STATE = "invalid_payment_confirmation_state"
INVALID_PAYMENT_CANCEL_STATE = "invalid_payment_cancel_state"
INVALID_PAYMENT_RECONCILE_STATE = "invalid_payment_reconcile_state"
INVALID_PAYMENT_REFUND_STATE = "invalid_payment_refund_state"
PAYMENT_RECEIPT_TEMPLATE_NOT_FOUND = "payment_receipt_template_not_found"
PAYMENT_REFUND_TEMPLATE_NOT_FOUND = "payment_refund_template_not_found"
REFUND_OBLIGATION_NOT_FOUND = "refund_obligation_not_found"
REFUND_OBLIGATION_NOT_PENDING = "refund_obligation_not_pending"
GATEWAY_SANDBOX_DISABLED = "gateway_sandbox_disabled"
INVALID_RECONCILIATION = "invalid_payment_reconciliation"
PAYMENT_FINANCE_ACCOUNT_MISSING = "payment_finance_account_missing"
PAYMENT_FINANCE_ACCOUNT_SELECTION_REQUIRED = "payment_finance_account_selection_required"
DEPOSIT_RECORDING_IDEMPOTENCY_KEY_REQUIRED = "deposit_recording_idempotency_key_required"
DEPOSIT_RECORDING_IDEMPOTENCY_CONFLICT = "deposit_recording_idempotency_conflict"
DEPOSIT_RECORDING_INVALID_STATE = "deposit_recording_invalid_state"


class PaymentReconciliationError(ValueError):
    def __init__(self, message: str, *, code: str = INVALID_RECONCILIATION) -> None:
        super().__init__(message)
        self.code = code


def _payment_business_scope(*, payment: Payment) -> str | None:
    if payment.reservation_draft_id is not None:
        return FinanceBusinessScope.TITAN
    if payment.hahitantsoa_event_draft_id is not None:
        return FinanceBusinessScope.HAHITANTSOA
    return None


def _payment_finance_account(*, payment: Payment, actor) -> FinanceAccount:
    business_scope = _payment_business_scope(payment=payment)
    if business_scope is None:
        raise PaymentLifecycleError(
            "A linked business scope is required before recording the payment in finance.",
            code=PAYMENT_FINANCE_ACCOUNT_MISSING,
        )

    if payment.payment_method == PaymentMethod.CASH:
        from apps.cashbox.services import get_or_create_operator_cash_account

        account = get_or_create_operator_cash_account(
            operator=actor,
            actor=actor,
            business_scope=business_scope,
        )
        if account.business_scope != business_scope:
            raise PaymentLifecycleError(
                "The operator cashbox is configured for another business scope.",
                code=PAYMENT_FINANCE_ACCOUNT_SELECTION_REQUIRED,
            )
        return account

    account_kind_by_method = {
        PaymentMethod.BANK_TRANSFER: FinanceAccountKind.BANK,
        PaymentMethod.VIREMENT: FinanceAccountKind.BANK,
        PaymentMethod.VERSEMENT: FinanceAccountKind.BANK,
        PaymentMethod.MOBILE_MONEY: FinanceAccountKind.MOBILE_MONEY,
        PaymentMethod.MVOLA: FinanceAccountKind.MOBILE_MONEY,
        PaymentMethod.ORANGE_MONEY: FinanceAccountKind.MOBILE_MONEY,
        PaymentMethod.TAPTAP_SEND: FinanceAccountKind.MOBILE_MONEY,
        PaymentMethod.CHEQUE: FinanceAccountKind.CHEQUE,
    }
    account_kind = account_kind_by_method.get(payment.payment_method)
    if account_kind is None:
        raise PaymentLifecycleError(
            "Configure a finance account for this payment method before confirming the payment.",
            code=PAYMENT_FINANCE_ACCOUNT_MISSING,
        )

    accounts = list(
        FinanceAccount.objects.select_for_update().filter(
            business_scope=business_scope,
            kind=account_kind,
            is_active=True,
        )
    )
    if not accounts:
        raise PaymentLifecycleError(
            "No active finance account is configured for this payment method.",
            code=PAYMENT_FINANCE_ACCOUNT_MISSING,
        )
    if len(accounts) > 1:
        raise PaymentLifecycleError(
            "Select the finance account to use before confirming this payment.",
            code=PAYMENT_FINANCE_ACCOUNT_SELECTION_REQUIRED,
        )
    return accounts[0]


def _record_confirmed_payment_finance_entry(*, payment: Payment, actor) -> None:
    # Standalone owner/investor/other payments do not belong to a commercial
    # business scope, so they remain in the payment register until explicitly
    # assigned to a finance account by the relevant operational workflow.
    if _payment_business_scope(payment=payment) is None:
        return
    from apps.cashbox.services import CashboxLifecycleError

    try:
        account = _payment_finance_account(payment=payment, actor=actor)
    except PaymentLifecycleError as error:
        if error.code == PAYMENT_FINANCE_ACCOUNT_MISSING:
            return
        if error.code == PAYMENT_FINANCE_ACCOUNT_SELECTION_REQUIRED:
            raise
        raise
    except CashboxLifecycleError as error:
        if error.code == "cashbox_operator_not_authorized":
            return
        raise
    category_code = (
        "income.deposit"
        if payment.payment_kind == PaymentKind.DEPOSIT
        else "income.invoice_settlement"
    )
    category = FinancialCategory.objects.get(code=category_code)
    record_financial_journal_entry(
        account=account,
        category=category,
        direction=FinancialJournalDirection.INFLOW,
        amount=payment.amount,
        occurred_at=payment.paid_at or timezone.now(),
        actor=actor,
        payment=payment,
        source_label=payment.source_label or "Paiement client",
        notes=payment.notes,
    )


@dataclass(frozen=True)
class PaymentConfirmationResult:
    payment: Payment
    receipt_document: DocumentInstance


@dataclass(frozen=True)
class DepositRecordingResult:
    payment: Payment
    reservation_draft: ReservationDraft | None
    hahitantsoa_event_draft: HahitantsoaEventDraft | None
    replayed: bool


def _assert_matching_deposit_recording(
    *,
    payment: Payment,
    payment_method: str,
    amount: Decimal,
    external_reference: str,
    notes: str,
    payment_kind: str = PaymentKind.DEPOSIT,
    bank_name: str = "",
    check_number: str = "",
) -> None:
    if (
        payment.payment_kind != payment_kind
        or payment.payment_method != payment_method
        or payment.amount != amount
        or payment.external_reference != external_reference
        or (bank_name and payment.bank_name != bank_name)
        or (check_number and payment.check_number != check_number)
        or payment.notes != notes
    ):
        raise PaymentLifecycleError(
            "This idempotency key was already used with different deposit details.",
            code=DEPOSIT_RECORDING_IDEMPOTENCY_CONFLICT,
        )


def _record_reservation_draft_deposit_marker(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None,
) -> ReservationDraft:
    if reservation_draft.status == ReservationDraftStatus.CONFIRMED:
        if (
            reservation_draft.required_deposit_received_at is None
            or reservation_draft.required_deposit_received_by_id is None
        ):
            raise PaymentLifecycleError(
                "Confirmed reservation draft is missing its required deposit marker.",
                code=DEPOSIT_RECORDING_INVALID_STATE,
            )
        return reservation_draft

    from apps.reservations.confirmation import mark_reservation_draft_required_deposit_received

    return mark_reservation_draft_required_deposit_received(
        reservation_draft=reservation_draft,
        actor=actor,
        auto_confirm=True,
    )


def _record_hahitantsoa_event_draft_deposit_marker(
    *,
    hahitantsoa_event_draft: HahitantsoaEventDraft,
    actor: object | None,
) -> HahitantsoaEventDraft:
    if hahitantsoa_event_draft.status == "confirmed":
        if (
            hahitantsoa_event_draft.required_deposit_received_at is None
            or hahitantsoa_event_draft.required_deposit_received_by_id is None
        ):
            raise PaymentLifecycleError(
                "Confirmed Hahitantsoa event draft is missing its required deposit marker.",
                code=DEPOSIT_RECORDING_INVALID_STATE,
            )
        return hahitantsoa_event_draft

    from apps.hahitantsoa.services import mark_hahitantsoa_event_draft_required_deposit_received

    return mark_hahitantsoa_event_draft_required_deposit_received(
        event_draft=hahitantsoa_event_draft,
        actor=actor,
        auto_confirm=True,
    )


@dataclass(frozen=True)
class PaymentRefundResult:
    payment: Payment
    receipt_document: DocumentInstance


def active_payments():
    return Payment.objects.select_related(
        "reservation_draft",
        "reservation_draft__customer",
        "hahitantsoa_event_draft",
        "hahitantsoa_event_draft__customer",
        "receipt_document",
        "confirmed_by",
        "refund_obligation",
        "billing_refund_obligation",
        "refund_obligation__settlement_execution",
        "billing_refund_obligation__invoice",
        "billing_refund_obligation__invoice__reservation_draft",
        "billing_refund_obligation__invoice__reservation_draft__customer",
    ).order_by("-created_at", "id")


def _payment_receipt_document_reference(*, payment: Payment) -> str:
    """Allocate the next canonical receipt reference for one persisted dossier."""
    if payment.reservation_draft_id is not None:
        draft = ReservationDraft.objects.select_for_update().get(pk=payment.reservation_draft_id)
        receipt_count = DocumentInstance.objects.filter(
            reservation_draft_id=draft.id,
            document_type="payment_receipt",
        ).count()
        return f"{draft.public_reference}-REC-{receipt_count + 1:02d}"

    if payment.hahitantsoa_event_draft_id is not None:
        event_draft = HahitantsoaEventDraft.objects.select_for_update().get(
            pk=payment.hahitantsoa_event_draft_id
        )
        receipt_count = DocumentInstance.objects.filter(
            hahitantsoa_event_draft_id=event_draft.id,
            document_type="payment_receipt",
        ).count()
        return f"{event_draft.public_reference}-REC-{receipt_count + 1:02d}"

    return ""


def build_payment_receipt_document_instance_kwargs(
    *,
    payment: Payment,
    actor_id: object | None,
) -> dict[str, object]:
    template = get_document_template_definition(payment_receipt_template_key(payment=payment))
    if template is None:
        raise PaymentLifecycleError(
            "Payment receipt template definition is missing.",
            code=PAYMENT_RECEIPT_TEMPLATE_NOT_FOUND,
        )

    reservation_draft = payment.reservation_draft
    hahitantsoa_event_draft = payment.hahitantsoa_event_draft
    customer = (
        reservation_draft.customer
        if reservation_draft is not None
        else (hahitantsoa_event_draft.customer if hahitantsoa_event_draft is not None else None)
    )
    customer_display_name = (
        customer.display_name
        if customer is not None
        else (payment.source_label or "Generic payment source")
    )

    return {
        "reservation_draft": reservation_draft,
        "hahitantsoa_event_draft": hahitantsoa_event_draft,
        "customer": customer,
        "template_key": template.key,
        "template_version": template.version,
        "template_label": template.label,
        "business_scope": template.business_scope,
        "document_type": template.document_type,
        "template_status": template.status,
        "template_source_kind": template.source_kind,
        "template_source_reference": template.source_reference,
        "template_path": template.template_path,
        "template_preview_path": template.preview_path,
        "template_validated_by_client": template.validated_by_client,
        "template_notes": template.notes,
        "document_reference": _payment_receipt_document_reference(payment=payment),
        "reservation_public_reference": (
            reservation_draft.public_reference
            if reservation_draft is not None
            else (
                hahitantsoa_event_draft.public_reference
                if hahitantsoa_event_draft is not None
                else ""
            )
        ),
        "reservation_status": (
            reservation_draft.status
            if reservation_draft is not None
            else (hahitantsoa_event_draft.status if hahitantsoa_event_draft is not None else "")
        ),
        "customer_display_name": customer_display_name,
        "customer_email": customer.email if customer is not None else "",
        "customer_phone": customer.phone if customer is not None else "",
        "customer_address": customer.address if customer is not None else "",
        "status": "prepared",
        "prepared_at": timezone.now(),
        "prepared_by_id": actor_id,
        "notes": payment.notes,
    }


def build_refund_receipt_document_instance_kwargs(
    *,
    payment: Payment,
    actor_id: object | None,
) -> dict[str, object]:
    template = get_document_template_definition(PAYMENT_REFUND_RECEIPT_TEMPLATE_KEY)
    if template is None:
        raise PaymentLifecycleError(
            "Payment refund receipt template definition is missing.",
            code=PAYMENT_REFUND_TEMPLATE_NOT_FOUND,
        )

    obligation = payment.refund_obligation
    billing_obligation = payment.billing_refund_obligation
    settlement_execution = obligation.settlement_execution if obligation is not None else None
    reservation_draft = None
    hahitantsoa_event_draft = None
    customer = None
    if settlement_execution is not None:
        return_operation = settlement_execution.settlement.return_operation
        reservation_draft = return_operation.reservation_draft
        hahitantsoa_event_draft = return_operation.hahitantsoa_event_draft
        customer = (
            reservation_draft.customer
            if reservation_draft is not None
            else (hahitantsoa_event_draft.customer if hahitantsoa_event_draft is not None else None)
        )
    elif billing_obligation is not None:
        invoice = billing_obligation.invoice
        reservation_draft = (
            billing_obligation.reservation_draft
            if billing_obligation.reservation_draft_id is not None
            else (invoice.reservation_draft if invoice is not None else None)
        )
        hahitantsoa_event_draft = (
            billing_obligation.hahitantsoa_event_draft
            if billing_obligation.hahitantsoa_event_draft_id is not None
            else (invoice.hahitantsoa_event_draft if invoice is not None else None)
        )
        customer = (
            reservation_draft.customer
            if reservation_draft is not None
            else (hahitantsoa_event_draft.customer if hahitantsoa_event_draft is not None else None)
        )
    if reservation_draft is None and hahitantsoa_event_draft is None:
        reservation_draft = payment.reservation_draft
        hahitantsoa_event_draft = payment.hahitantsoa_event_draft
        customer = (
            reservation_draft.customer
            if reservation_draft is not None
            else (hahitantsoa_event_draft.customer if hahitantsoa_event_draft is not None else None)
        )

    customer_display_name = customer.display_name if customer is not None else "Refund recipient"
    dossier_public_reference = (
        reservation_draft.public_reference
        if reservation_draft is not None
        else (
            hahitantsoa_event_draft.public_reference if hahitantsoa_event_draft is not None else ""
        )
    )
    dossier_status = (
        reservation_draft.status
        if reservation_draft is not None
        else (hahitantsoa_event_draft.status if hahitantsoa_event_draft is not None else "")
    )

    return {
        "reservation_draft": reservation_draft,
        "hahitantsoa_event_draft": hahitantsoa_event_draft,
        "customer": customer,
        "template_key": template.key,
        "template_version": template.version,
        "template_label": template.label,
        "business_scope": template.business_scope,
        "document_type": template.document_type,
        "template_status": template.status,
        "template_source_kind": template.source_kind,
        "template_source_reference": template.source_reference,
        "template_path": template.template_path,
        "template_preview_path": template.preview_path,
        "template_validated_by_client": template.validated_by_client,
        "template_notes": template.notes,
        "reservation_public_reference": dossier_public_reference,
        "reservation_status": dossier_status,
        "customer_display_name": customer_display_name,
        "customer_email": customer.email if customer is not None else "",
        "customer_phone": customer.phone if customer is not None else "",
        "customer_address": customer.address if customer is not None else "",
        "status": "prepared",
        "prepared_at": timezone.now(),
        "prepared_by_id": actor_id,
        "notes": payment.notes,
    }


def _assert_new_reservation_payment_contract(
    *, draft: ReservationDraft | HahitantsoaEventDraft, template_key: str
) -> None:
    """Validate the latest contract while the caller holds the dossier row lock."""
    from apps.documents.preconfirmation_revision import has_active_preconfirmation_revision

    scope = "titan" if isinstance(draft, ReservationDraft) else "hahitantsoa"
    if draft.status == "draft" and has_active_preconfirmation_revision(
        scope=scope, dossier_id=draft.pk
    ):
        raise PaymentLifecycleError(
            "Une proposition de révision du contrat est en cours.",
            code="preconfirmation_revision_active",
        )
    if draft.status == "draft" and draft.contract_signed_at is None:
        raise PaymentLifecycleError(
            "Le contrat doit être signé avant tout enregistrement de paiement.",
            code="contract_signature_required_before_payment",
        )
    from apps.documents.models import PreconfirmationRevisionIssuance

    unapplied_issuance = PreconfirmationRevisionIssuance.objects.filter(
        issued_document_id=OuterRef("pk"),
        application__isnull=True,
    )
    latest_contract = (
        draft.document_instances.select_for_update()
        .filter(
            template_key=template_key,
            status__in=(DocumentInstanceStatus.GENERATED, DocumentInstanceStatus.ISSUED),
        )
        .filter(~Exists(unapplied_issuance))
        .order_by("-created_at", "-id")
        .first()
    )
    # Preserve historical marker-only and undated records in this expiry-only
    # correction. Strict revision binding requires a separate migration/review.
    if (
        latest_contract is not None
        and latest_contract.valid_until is not None
        and latest_contract.valid_until < timezone.now()
    ):
        raise PaymentLifecycleError(
            "Le délai de validité du contrat est expiré.",
            code="contract_expired",
        )


@transaction.atomic
def create_payment(
    *,
    actor: object | None = None,
    **validated_data,
) -> Payment:
    res_id = validated_data.get("reservation_draft") or validated_data.get("reservation_draft_id")
    evt_id = validated_data.get("hahitantsoa_event_draft") or validated_data.get(
        "hahitantsoa_event_draft_id"
    )
    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(res_id) or is_hahitantsoa_event_closed(evt_id):
        raise PaymentLifecycleError(
            "Ce dossier est clôturé. Aucun paiement ne peut être ajouté post-clôture.",
            code="dossier_already_closed",
        )

    payment_kind = validated_data.get("payment_kind")
    booking_deposit_kinds = (PaymentKind.DEPOSIT, PaymentKind.DATE_RESERVATION)
    other_customer_kinds = (
        PaymentKind.BALANCE,
        PaymentKind.CAUTION,
        PaymentKind.NIGHT_SECURITY,
        PaymentKind.OTHER,
    )
    if payment_kind in booking_deposit_kinds + other_customer_kinds:
        from apps.hahitantsoa.services import HAHITANTSOA_CONTRACT_TEMPLATE_KEY
        from apps.reservations.confirmation import RESERVATION_CONTRACT_TEMPLATE_KEY

        if res_id:
            draft_id = getattr(res_id, "pk", res_id)
            r_draft = ReservationDraft.objects.select_for_update().filter(pk=draft_id).first()
            if r_draft is not None and (
                payment_kind in booking_deposit_kinds
                or (
                    not r_draft.billing_invoices.exists() and not r_draft.return_operations.exists()
                )
            ):
                _assert_new_reservation_payment_contract(
                    draft=r_draft, template_key=RESERVATION_CONTRACT_TEMPLATE_KEY
                )
        if evt_id:
            draft_id = getattr(evt_id, "pk", evt_id)
            e_draft = HahitantsoaEventDraft.objects.select_for_update().filter(pk=draft_id).first()
            if e_draft is not None and (
                payment_kind in booking_deposit_kinds
                or (
                    not e_draft.billing_invoices.exists() and not e_draft.return_operations.exists()
                )
            ):
                _assert_new_reservation_payment_contract(
                    draft=e_draft, template_key=HAHITANTSOA_CONTRACT_TEMPLATE_KEY
                )
    elif (
        payment_kind == PaymentKind.REFUND
        and evt_id
        and not validated_data.get("refund_obligation")
    ):
        from apps.audit.models import AuditEvent

        draft_id = getattr(evt_id, "pk", evt_id)
        e_draft = HahitantsoaEventDraft.objects.select_for_update().filter(pk=draft_id).first()
        if e_draft is not None and e_draft.status == "cancelled":
            provider_fm = AuditEvent.objects.filter(
                action="hahitantsoa.event_cancelled",
                target_id=str(e_draft.pk),
                metadata__cancellation_origin="provider_force_majeure",
            ).exists()
            if not provider_fm:
                raise PaymentLifecycleError(
                    "Aucun remboursement commercial n'est autorisé sur un événement Hahitantsoa "
                    "annulé côté client (Articles 10 et 11 du contrat).",
                    code="cancelled_event_non_refundable",
                )

    actor_id = getattr(actor, "pk", None)
    payment = Payment.objects.create(
        created_by_id=actor_id,
        updated_by_id=actor_id,
        **validated_data,
    )
    record_audit_event_on_commit(
        actor=actor,
        action="payment.created",
        target_type="payment",
        target_id=str(payment.id),
        metadata={
            "payment_kind": payment.payment_kind,
            "payment_status": payment.payment_status,
            "amount": str(payment.amount),
            "reservation_draft_id": (
                str(payment.reservation_draft_id) if payment.reservation_draft_id else None
            ),
            "hahitantsoa_event_draft_id": (
                str(payment.hahitantsoa_event_draft_id)
                if payment.hahitantsoa_event_draft_id
                else None
            ),
        },
    )
    return payment


@transaction.atomic
def confirm_payment(
    *,
    payment: Payment,
    actor: object | None = None,
    paid_at=None,
    external_reference: str | None = None,
    bank_name: str | None = None,
    check_number: str | None = None,
    notes: str | None = None,
) -> PaymentConfirmationResult:
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(payment.reservation_draft_id) or is_hahitantsoa_event_closed(
        payment.hahitantsoa_event_draft_id
    ):
        raise PaymentLifecycleError(
            "Ce dossier est clôturé. Aucun paiement ne peut être confirmé post-clôture.",
            code="dossier_already_closed",
        )

    if payment.payment_status != PaymentStatus.PENDING:
        raise PaymentLifecycleError(
            f"Cannot confirm payment from status: {payment.payment_status}",
            code=INVALID_PAYMENT_CONFIRMATION_STATE,
        )

    actor_id = getattr(actor, "pk", None)
    if external_reference is not None:
        payment.external_reference = external_reference
    if bank_name is not None:
        payment.bank_name = bank_name
    if check_number is not None:
        payment.check_number = check_number
    if notes is not None:
        payment.notes = notes
    payment.paid_at = paid_at or timezone.now()

    receipt_document = DocumentInstance.objects.create(
        **build_payment_receipt_document_instance_kwargs(
            payment=payment,
            actor_id=actor_id,
        )
    )
    payment.receipt_document = receipt_document
    payment.updated_by_id = actor_id
    payment.save(
        update_fields=[
            "receipt_document",
            "paid_at",
            "external_reference",
            "bank_name",
            "check_number",
            "notes",
            "updated_by",
            "updated_at",
        ]
    )
    generate_document_instance_html(document_instance=receipt_document, actor=actor)

    payment.payment_status = PaymentStatus.CONFIRMED
    payment.confirmed_at = timezone.now()
    payment.confirmed_by_id = actor_id
    payment.updated_by_id = actor_id
    payment.full_clean()
    payment.save()
    _record_confirmed_payment_finance_entry(payment=payment, actor=actor)
    create_payment_confirmation_notification(payment=payment, recipient=actor)

    record_audit_event_on_commit(
        actor=actor,
        action="payment.confirmed",
        target_type="payment",
        target_id=str(payment.id),
        metadata={
            "receipt_document_id": str(receipt_document.id),
            "payment_kind": payment.payment_kind,
            "payment_method": payment.payment_method,
            "amount": str(payment.amount),
            "paid_at": payment.paid_at.isoformat(),
        },
    )
    record_audit_event_on_commit(
        actor=actor,
        action="document.instance_generated",
        target_type="document_instance",
        target_id=str(receipt_document.id),
        metadata={
            "template_key": receipt_document.template_key,
            "payment_id": str(payment.id),
            "status": receipt_document.status,
            "content_checksum": receipt_document.content_checksum,
        },
    )
    return PaymentConfirmationResult(
        payment=payment,
        receipt_document=receipt_document,
    )


@transaction.atomic
def confirm_manually_recorded_payment(
    *, payment: Payment, actor: object | None = None, **confirmation_data
) -> PaymentConfirmationResult:
    """Recheck reservation contract eligibility before confirming a pending local payment.

    Gateway callbacks deliberately retain their separate settlement path until
    external funds reconciliation is covered by an explicit policy.
    """
    if payment.payment_kind not in (PaymentKind.DEPOSIT, PaymentKind.DATE_RESERVATION):
        return confirm_payment(payment=payment, actor=actor, **confirmation_data)

    from apps.hahitantsoa.services import HAHITANTSOA_CONTRACT_TEMPLATE_KEY
    from apps.reservations.confirmation import RESERVATION_CONTRACT_TEMPLATE_KEY

    # The dedicated deposit path already locks the dossier before the payment.
    # Use the same order here to avoid a payment/dossier lock inversion.
    reservation_id = payment.reservation_draft_id
    event_id = payment.hahitantsoa_event_draft_id
    reservation = (
        ReservationDraft.objects.select_for_update().get(pk=reservation_id)
        if reservation_id is not None
        else None
    )
    event = (
        HahitantsoaEventDraft.objects.select_for_update().get(pk=event_id)
        if event_id is not None
        else None
    )
    locked = Payment.objects.select_for_update().get(pk=payment.pk)
    if (
        locked.reservation_draft_id != reservation_id
        or locked.hahitantsoa_event_draft_id != event_id
        or locked.payment_kind != payment.payment_kind
    ):
        raise PaymentLifecycleError(
            "Le paiement a changé pendant sa confirmation. Réessayez.",
            code=INVALID_PAYMENT_CONFIRMATION_STATE,
        )

    if locked.payment_status == PaymentStatus.PENDING:
        from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
        from apps.reservations.closeout import is_reservation_closed

        if not (is_reservation_closed(reservation_id) or is_hahitantsoa_event_closed(event_id)):
            if reservation is not None:
                _assert_new_reservation_payment_contract(
                    draft=reservation, template_key=RESERVATION_CONTRACT_TEMPLATE_KEY
                )
            if event is not None:
                _assert_new_reservation_payment_contract(
                    draft=event, template_key=HAHITANTSOA_CONTRACT_TEMPLATE_KEY
                )

    return confirm_payment(payment=locked, actor=actor, **confirmation_data)


@transaction.atomic
def record_confirmed_deposit(
    *,
    actor: object | None,
    payment_method: str,
    amount: Decimal,
    idempotency_key: str,
    reservation_draft: ReservationDraft | None = None,
    hahitantsoa_event_draft: HahitantsoaEventDraft | None = None,
    payment_kind: str = PaymentKind.DEPOSIT,
    paid_at=None,
    external_reference: str = "",
    bank_name: str = "",
    check_number: str = "",
    notes: str = "",
) -> DepositRecordingResult:
    """Create, confirm and record one deposit as one replay-safe transaction."""
    normalized_key = (idempotency_key or "").strip()
    if not normalized_key:
        raise PaymentLifecycleError(
            "Deposit recording requires an idempotency key.",
            code=DEPOSIT_RECORDING_IDEMPOTENCY_KEY_REQUIRED,
        )
    if bool(reservation_draft) == bool(hahitantsoa_event_draft):
        raise PaymentLifecycleError(
            "Deposit recording requires exactly one business draft.",
            code=DEPOSIT_RECORDING_INVALID_STATE,
        )

    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(reservation_draft) or is_hahitantsoa_event_closed(
        hahitantsoa_event_draft
    ):
        raise PaymentLifecycleError(
            "Ce dossier est clôturé. Aucun acompte ne peut être enregistré post-clôture.",
            code="dossier_already_closed",
        )

    if reservation_draft is not None:
        locked_reservation_draft = ReservationDraft.objects.select_for_update().get(
            pk=reservation_draft.pk
        )
        if locked_reservation_draft.contract_signed_at is None:
            raise PaymentLifecycleError(
                "Le contrat doit être signé avant tout enregistrement de paiement.",
                code="contract_signature_required_before_payment",
            )
        payment = (
            Payment.objects.select_for_update()
            .filter(
                reservation_draft=locked_reservation_draft,
                deposit_recording_idempotency_key=normalized_key,
            )
            .first()
        )
        replayed = payment is not None
        if payment is None:
            payment = create_payment(
                actor=actor,
                reservation_draft=locked_reservation_draft,
                payment_kind=payment_kind,
                payment_method=payment_method,
                payment_status=PaymentStatus.PENDING,
                amount=amount,
                external_reference=external_reference,
                bank_name=bank_name,
                check_number=check_number,
                notes=notes,
                deposit_recording_idempotency_key=normalized_key,
            )
        else:
            _assert_matching_deposit_recording(
                payment=payment,
                payment_method=payment_method,
                amount=amount,
                external_reference=external_reference,
                notes=notes,
                payment_kind=payment_kind,
                bank_name=bank_name,
                check_number=check_number,
            )

        if payment.payment_status == PaymentStatus.PENDING:
            payment = confirm_manually_recorded_payment(
                payment=payment,
                actor=actor,
                paid_at=paid_at,
                bank_name=bank_name,
                check_number=check_number,
            ).payment
        elif payment.payment_status not in {PaymentStatus.CONFIRMED, PaymentStatus.RECONCILED}:
            raise PaymentLifecycleError(
                "A deposit recording cannot resume a cancelled or failed payment.",
                code=DEPOSIT_RECORDING_INVALID_STATE,
            )

        if payment_kind == PaymentKind.DEPOSIT:
            marked_reservation_draft = _record_reservation_draft_deposit_marker(
                reservation_draft=locked_reservation_draft,
                actor=actor,
            )
        else:
            marked_reservation_draft = locked_reservation_draft
        return DepositRecordingResult(
            payment=payment,
            reservation_draft=marked_reservation_draft,
            hahitantsoa_event_draft=None,
            replayed=replayed,
        )

    locked_hahitantsoa_event_draft = HahitantsoaEventDraft.objects.select_for_update().get(
        pk=hahitantsoa_event_draft.pk
    )
    if locked_hahitantsoa_event_draft.contract_signed_at is None:
        raise PaymentLifecycleError(
            "Le contrat doit être signé avant tout enregistrement de paiement.",
            code="contract_signature_required_before_payment",
        )
    payment = (
        Payment.objects.select_for_update()
        .filter(
            hahitantsoa_event_draft=locked_hahitantsoa_event_draft,
            deposit_recording_idempotency_key=normalized_key,
        )
        .first()
    )
    replayed = payment is not None
    if payment is None:
        payment = create_payment(
            actor=actor,
            hahitantsoa_event_draft=locked_hahitantsoa_event_draft,
            payment_kind=payment_kind,
            payment_method=payment_method,
            payment_status=PaymentStatus.PENDING,
            amount=amount,
            external_reference=external_reference,
            bank_name=bank_name,
            check_number=check_number,
            notes=notes,
            deposit_recording_idempotency_key=normalized_key,
        )
    else:
        _assert_matching_deposit_recording(
            payment=payment,
            payment_method=payment_method,
            amount=amount,
            external_reference=external_reference,
            notes=notes,
            payment_kind=payment_kind,
            bank_name=bank_name,
            check_number=check_number,
        )

    if payment.payment_status == PaymentStatus.PENDING:
        payment = confirm_manually_recorded_payment(
            payment=payment,
            actor=actor,
            paid_at=paid_at,
            bank_name=bank_name,
            check_number=check_number,
        ).payment
    elif payment.payment_status not in {PaymentStatus.CONFIRMED, PaymentStatus.RECONCILED}:
        raise PaymentLifecycleError(
            "A deposit recording cannot resume a cancelled or failed payment.",
            code=DEPOSIT_RECORDING_INVALID_STATE,
        )

    if payment_kind == PaymentKind.DEPOSIT:
        marked_hahitantsoa_event_draft = _record_hahitantsoa_event_draft_deposit_marker(
            hahitantsoa_event_draft=locked_hahitantsoa_event_draft,
            actor=actor,
        )
    else:
        marked_hahitantsoa_event_draft = locked_hahitantsoa_event_draft
    return DepositRecordingResult(
        payment=payment,
        reservation_draft=None,
        hahitantsoa_event_draft=marked_hahitantsoa_event_draft,
        replayed=replayed,
    )


@transaction.atomic
def cancel_payment(
    *,
    payment: Payment,
    actor: object | None = None,
    notes: str | None = None,
) -> Payment:
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.payment_status != PaymentStatus.PENDING:
        raise PaymentLifecycleError(
            f"Cannot cancel payment from status: {payment.payment_status}",
            code=INVALID_PAYMENT_CANCEL_STATE,
        )

    actor_id = getattr(actor, "pk", None)
    payment.payment_status = PaymentStatus.CANCELLED
    if notes is not None:
        payment.notes = notes
    payment.updated_by_id = actor_id
    payment.full_clean()
    payment.save()

    record_audit_event_on_commit(
        actor=actor,
        action="payment.cancelled",
        target_type="payment",
        target_id=str(payment.id),
        metadata={
            "payment_kind": payment.payment_kind,
            "payment_method": payment.payment_method,
            "amount": str(payment.amount),
        },
    )
    return payment


@transaction.atomic
def reconcile_payment(
    *,
    payment: Payment,
    actor: object | None = None,
    notes: str | None = None,
) -> Payment:
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.payment_status != PaymentStatus.CONFIRMED:
        raise PaymentLifecycleError(
            f"Cannot reconcile payment from status: {payment.payment_status}",
            code=INVALID_PAYMENT_RECONCILE_STATE,
        )

    actor_id = getattr(actor, "pk", None)
    payment.payment_status = PaymentStatus.RECONCILED
    if notes is not None:
        payment.notes = notes
    payment.updated_by_id = actor_id
    payment.full_clean()
    payment.save()

    record_audit_event_on_commit(
        actor=actor,
        action="payment.reconciled",
        target_type="payment",
        target_id=str(payment.id),
        metadata={
            "payment_kind": payment.payment_kind,
            "payment_method": payment.payment_method,
            "amount": str(payment.amount),
            "paid_at": payment.paid_at.isoformat() if payment.paid_at else None,
        },
    )
    return payment


@transaction.atomic
def create_refund_payment(
    *,
    refund_obligation: InventoryCautionRefundObligation,
    actor: object | None = None,
    notes: str | None = None,
    payment_method: str = "bank_transfer",
) -> Payment:
    locked_obligation = InventoryCautionRefundObligation.objects.select_for_update().get(
        pk=refund_obligation.pk
    )
    if locked_obligation.status != InventoryCautionRefundObligationStatus.PENDING:
        raise PaymentLifecycleError(
            "Refund obligation must be pending to create a refund payment.",
            code=REFUND_OBLIGATION_NOT_PENDING,
        )

    existing_payment = (
        Payment.objects.select_for_update().filter(refund_obligation=locked_obligation).first()
    )
    if existing_payment is not None:
        return existing_payment

    reservation_draft = None
    hahitantsoa_event_draft = None
    if locked_obligation.settlement_execution_id:
        return_op = locked_obligation.settlement_execution.settlement.return_operation
        reservation_draft = return_op.reservation_draft
        hahitantsoa_event_draft = return_op.hahitantsoa_event_draft

    actor_id = getattr(actor, "pk", None)
    payment = Payment.objects.create(
        reservation_draft=reservation_draft,
        hahitantsoa_event_draft=hahitantsoa_event_draft,
        payment_kind="refund",
        payment_method=payment_method,
        payment_status=PaymentStatus.PENDING,
        amount=locked_obligation.amount,
        refund_obligation=locked_obligation,
        source_label="Caution refund",
        notes=notes or "",
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    payment.full_clean()
    payment.save()

    record_audit_event_on_commit(
        actor=actor,
        action="payment.refund.created",
        target_type="payment",
        target_id=str(payment.id),
        metadata={
            "payment_kind": payment.payment_kind,
            "amount": str(payment.amount),
            "refund_obligation_id": str(locked_obligation.id),
        },
    )
    return payment


@transaction.atomic
def confirm_refund_payment(
    *,
    payment: Payment,
    actor: object | None = None,
    paid_at=None,
    notes: str | None = None,
) -> PaymentRefundResult:
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.payment_status != PaymentStatus.PENDING:
        raise PaymentLifecycleError(
            f"Cannot confirm refund payment from status: {payment.payment_status}",
            code=INVALID_PAYMENT_REFUND_STATE,
        )

    if payment.payment_kind != "refund":
        raise PaymentLifecycleError(
            "Only refund payments can be confirmed through the refund workflow.",
            code=INVALID_PAYMENT_REFUND_STATE,
        )

    if payment.refund_obligation_id is None and payment.billing_refund_obligation_id is None:
        raise PaymentLifecycleError(
            "Refund payment is not linked to an obligation.",
            code=REFUND_OBLIGATION_NOT_FOUND,
        )

    obligation = (
        InventoryCautionRefundObligation.objects.select_for_update().get(
            pk=payment.refund_obligation_id
        )
        if payment.refund_obligation_id is not None
        else None
    )
    billing_obligation = (
        BillingRefundObligation.objects.select_for_update().get(
            pk=payment.billing_refund_obligation_id
        )
        if payment.billing_refund_obligation_id is not None
        else None
    )
    if (
        obligation is not None
        and obligation.status != InventoryCautionRefundObligationStatus.PENDING
    ):
        raise PaymentLifecycleError(
            "Refund obligation must be pending to confirm a refund payment.",
            code=REFUND_OBLIGATION_NOT_PENDING,
        )
    if (
        billing_obligation is not None
        and billing_obligation.status != BillingRefundObligationStatus.PENDING
    ):
        raise PaymentLifecycleError(
            "Refund obligation must be pending to confirm a refund payment.",
            code=REFUND_OBLIGATION_NOT_PENDING,
        )
    if obligation is None and payment.hahitantsoa_event_draft_id is not None:
        from apps.audit.models import AuditEvent

        evt = (
            HahitantsoaEventDraft.objects.select_for_update()
            .filter(pk=payment.hahitantsoa_event_draft_id)
            .first()
        )
        if evt is not None and evt.status == "cancelled":
            provider_fm = AuditEvent.objects.filter(
                action="hahitantsoa.event_cancelled",
                target_id=str(evt.pk),
                metadata__cancellation_origin="provider_force_majeure",
            ).exists()
            if not provider_fm:
                raise PaymentLifecycleError(
                    "Aucun remboursement commercial n'est autorisé sur un événement Hahitantsoa "
                    "annulé côté client (Articles 10 et 11 du contrat).",
                    code="cancelled_event_non_refundable",
                )

    actor_id = getattr(actor, "pk", None)
    receipt_document = DocumentInstance.objects.create(
        **build_refund_receipt_document_instance_kwargs(
            payment=payment,
            actor_id=actor_id,
        )
    )
    payment.receipt_document = receipt_document
    payment.updated_by_id = actor_id
    payment.save(update_fields=["receipt_document", "updated_by", "updated_at"])
    generate_document_instance_html(document_instance=receipt_document, actor=actor)

    payment.payment_status = PaymentStatus.CONFIRMED
    payment.paid_at = paid_at or timezone.now()
    if notes is not None:
        payment.notes = notes
    payment.confirmed_at = timezone.now()
    payment.confirmed_by_id = actor_id
    payment.updated_by_id = actor_id
    payment.full_clean()
    payment.save()

    if obligation is not None:
        obligation.status = InventoryCautionRefundObligationStatus.SETTLED
        obligation.updated_by_id = actor_id
        obligation.save(update_fields=["status", "updated_by", "updated_at"])

    record_audit_event_on_commit(
        actor=actor,
        action="payment.refund.confirmed",
        target_type="payment",
        target_id=str(payment.id),
        metadata={
            "receipt_document_id": str(receipt_document.id),
            "payment_kind": payment.payment_kind,
            "amount": str(payment.amount),
            "paid_at": payment.paid_at.isoformat(),
            "refund_obligation_id": (
                str(obligation.id)
                if obligation is not None
                else str(billing_obligation.id)
                if billing_obligation is not None
                else None
            ),
        },
    )
    record_audit_event_on_commit(
        actor=actor,
        action="document.instance_generated",
        target_type="document_instance",
        target_id=str(receipt_document.id),
        metadata={
            "template_key": receipt_document.template_key,
            "payment_id": str(payment.id),
            "status": receipt_document.status,
            "content_checksum": receipt_document.content_checksum,
        },
    )
    return PaymentRefundResult(
        payment=payment,
        receipt_document=receipt_document,
    )


@dataclass(frozen=True)
class GatewayPaymentInitiateResult:
    payment: Payment
    gateway_result: GatewayInitiateResult


@dataclass(frozen=True)
class GatewayCallbackResult:
    payment: Payment
    callback_result: CallbackValidationResult


def _ensure_sandbox_gateway_enabled() -> None:
    if not settings.DEBUG:
        raise PaymentGatewayError(
            "The sandbox payment gateway is disabled in production.",
            code=GATEWAY_SANDBOX_DISABLED,
        )


@transaction.atomic
def initiate_mobile_money_payment(
    *,
    reservation_draft,
    amount: Decimal,
    actor: object | None = None,
    notes: str = "",
    currency: str = "MGA",
) -> GatewayPaymentInitiateResult:
    """Create a pending payment and initiate it via the configured mobile-money gateway."""
    _ensure_sandbox_gateway_enabled()
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount <= Decimal("0.00"):
        raise PaymentGatewayError(
            "Payment amount must be a positive decimal.",
            code="gateway_invalid_amount",
        )
    adapter = get_payment_gateway_adapter(gateway_name="mvola")
    gateway_result = adapter.initiate_payment(
        amount=amount,
        currency=currency,
        description=notes or "Mobile money payment",
    )

    actor_id = getattr(actor, "pk", None)
    payment = Payment.objects.create(
        reservation_draft=reservation_draft,
        payment_kind=PaymentKind.BALANCE,
        payment_method=PaymentMethod.MOBILE_MONEY,
        payment_status=PaymentStatus.PENDING,
        amount=amount,
        external_reference=gateway_result.transaction_reference,
        source_label=adapter.gateway_name,
        notes=notes,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )

    record_audit_event_on_commit(
        actor=actor,
        action="payment.gateway_initiated",
        target_type="payment",
        target_id=str(payment.id),
        metadata={
            "gateway": adapter.gateway_name,
            "transaction_reference": gateway_result.transaction_reference,
            "amount": str(amount),
            "currency": currency,
        },
    )

    return GatewayPaymentInitiateResult(payment=payment, gateway_result=gateway_result)


@transaction.atomic
def process_gateway_callback(
    *,
    payload: dict,
    actor: object | None = None,
) -> GatewayCallbackResult:
    """Process an asynchronous gateway callback payload.

    Validates the payload, locates the matching payment by external_reference,
    and transitions the payment to the reported status.
    """
    _ensure_sandbox_gateway_enabled()
    adapter = get_payment_gateway_adapter(gateway_name="mvola")
    callback_result = adapter.validate_callback(payload)

    if not callback_result.valid:
        raise PaymentGatewayError(
            "Invalid gateway callback payload.",
            code="gateway_callback_invalid",
        )

    try:
        payment = Payment.objects.select_for_update().get(
            external_reference=callback_result.transaction_reference
        )
    except Payment.DoesNotExist:
        raise PaymentGatewayError(
            "Payment not found for transaction reference.",
            code="gateway_callback_payment_not_found",
        )
    except Payment.MultipleObjectsReturned:
        raise PaymentGatewayError(
            "Multiple payments use the callback transaction reference.",
            code="gateway_callback_reference_ambiguous",
        )

    if payment.payment_method not in {
        PaymentMethod.MOBILE_MONEY,
        PaymentMethod.MVOLA,
        PaymentMethod.ORANGE_MONEY,
        PaymentMethod.TAPTAP_SEND,
    }:
        raise PaymentGatewayError(
            "Callback payment method does not match mobile money.",
            code="gateway_callback_method_mismatch",
        )
    if payment.source_label != adapter.gateway_name:
        raise PaymentGatewayError(
            "Callback gateway does not match the payment source.",
            code="gateway_callback_source_mismatch",
        )
    if callback_result.amount is not None and callback_result.amount != payment.amount:
        raise PaymentGatewayError(
            "Callback amount does not match the payment amount.",
            code="gateway_callback_amount_mismatch",
        )

    # Sandbox initiation only creates balance payments. A callback must not
    # settle a reservation deposit or any other unsupported payment kind.
    if payment.payment_kind != PaymentKind.BALANCE:
        raise PaymentGatewayError(
            "Sandbox gateway callbacks only support balance payments.",
            code="gateway_callback_kind_mismatch",
        )

    if callback_result.status == payment.payment_status:
        return GatewayCallbackResult(payment=payment, callback_result=callback_result)
    if payment.payment_status != PaymentStatus.PENDING:
        raise PaymentGatewayError(
            "Callback status contradicts the current payment status.",
            code="gateway_callback_status_conflict",
        )

    if callback_result.status == "confirmed":
        confirmation = confirm_payment(
            payment=payment,
            actor=actor,
            paid_at=timezone.now(),
            external_reference=callback_result.transaction_reference,
            notes="Confirmed via gateway callback.",
        )
        payment = confirmation.payment
    elif callback_result.status == "failed":
        payment.payment_status = PaymentStatus.FAILED
        payment.updated_by_id = getattr(actor, "pk", None)
        payment.full_clean()
        payment.save(update_fields=["payment_status", "updated_by", "updated_at"])
        record_audit_event_on_commit(
            actor=actor,
            action="payment.gateway_failed",
            target_type="payment",
            target_id=str(payment.id),
            metadata={"gateway": adapter.gateway_name, "reason": "callback"},
        )
    elif callback_result.status == "cancelled":
        payment.payment_status = PaymentStatus.CANCELLED
        payment.updated_by_id = getattr(actor, "pk", None)
        payment.full_clean()
        payment.save(update_fields=["payment_status", "updated_by", "updated_at"])
        record_audit_event_on_commit(
            actor=actor,
            action="payment.gateway_cancelled",
            target_type="payment",
            target_id=str(payment.id),
            metadata={"gateway": adapter.gateway_name, "reason": "callback"},
        )

    return GatewayCallbackResult(payment=payment, callback_result=callback_result)


def _require_reconciliation_account(account: FinanceAccount) -> None:
    if account.kind not in {FinanceAccountKind.BANK, FinanceAccountKind.MOBILE_MONEY}:
        raise PaymentReconciliationError("Reconciliation requires a bank or mobile-money account.")
    if not account.is_active:
        raise PaymentReconciliationError("Reconciliation requires an active finance account.")


def _line_fingerprint(
    *, account_id, transaction_date: date, amount: Decimal, reference: str
) -> str:
    normalized = "|".join(
        (str(account_id), transaction_date.isoformat(), f"{amount:.2f}", reference.strip().upper())
    )
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@transaction.atomic
def stage_reconciliation_csv(
    *, account: FinanceAccount, actor, csv_content: str
) -> PaymentReconciliationImport:
    """Validate CSV fully before persisting a private, reviewable staged import."""
    locked_account = FinanceAccount.objects.select_for_update().get(pk=account.pk)
    _require_reconciliation_account(locked_account)
    content_fingerprint = hashlib.sha256(csv_content.encode("utf-8")).hexdigest()
    existing = PaymentReconciliationImport.objects.filter(
        account=locked_account, content_fingerprint=content_fingerprint
    ).first()
    if existing is not None:
        return existing
    try:
        rows = list(csv.DictReader(io.StringIO(csv_content)))
    except csv.Error as exc:
        raise PaymentReconciliationError("CSV statement could not be parsed.") from exc
    required_columns = {"transaction_date", "amount", "reference", "description"}
    if not rows or not required_columns.issubset(set(rows[0])):
        raise PaymentReconciliationError(
            "CSV requires transaction_date, amount, reference and description columns."
        )
    normalized_rows: list[dict[str, object]] = []
    fingerprints: set[str] = set()
    for row in rows:
        try:
            transaction_date = date.fromisoformat((row.get("transaction_date") or "").strip())
            amount = Decimal((row.get("amount") or "").strip()).quantize(Decimal("0.01"))
        except Exception as exc:
            raise PaymentReconciliationError("CSV contains an invalid date or amount.") from exc
        reference = (row.get("reference") or "").strip()
        if amount <= 0 or not reference:
            raise PaymentReconciliationError(
                "CSV lines require a positive amount and external reference."
            )
        fingerprint = _line_fingerprint(
            account_id=locked_account.id,
            transaction_date=transaction_date,
            amount=amount,
            reference=reference,
        )
        if (
            fingerprint in fingerprints
            or PaymentReconciliationLine.objects.filter(
                account=locked_account, fingerprint=fingerprint
            ).exists()
        ):
            raise PaymentReconciliationError("CSV contains a duplicate external statement line.")
        fingerprints.add(fingerprint)
        normalized_rows.append(
            {
                "transaction_date": transaction_date,
                "amount": amount,
                "external_reference": reference,
                "description": (row.get("description") or "").strip(),
                "raw_data": {key: value or "" for key, value in row.items()},
                "fingerprint": fingerprint,
            }
        )
    reconciliation_import = PaymentReconciliationImport.objects.create(
        account=locked_account, content_fingerprint=content_fingerprint, created_by=actor
    )
    PaymentReconciliationLine.objects.bulk_create(
        [
            PaymentReconciliationLine(
                reconciliation_import=reconciliation_import, account=locked_account, **row
            )
            for row in normalized_rows
        ]
    )
    record_audit_event_on_commit(
        actor=actor,
        action="payment.reconciliation_import_staged",
        target_type="payment_reconciliation_import",
        target_id=str(reconciliation_import.id),
        metadata={"account_id": str(locked_account.id), "line_count": len(normalized_rows)},
    )
    return reconciliation_import


@transaction.atomic
def commit_reconciliation_import(
    *,
    reconciliation_import: PaymentReconciliationImport,
    actor,
    idempotency_key: str,
    allocations: list[dict],
) -> PaymentReconciliationImport:
    """Commit explicit allocations under deterministic locks; validated lines are append-only."""
    if not idempotency_key.strip():
        raise PaymentReconciliationError("An idempotency key is required to commit reconciliation.")
    locked_import = PaymentReconciliationImport.objects.select_for_update().get(
        pk=reconciliation_import.pk
    )
    if locked_import.status == PaymentReconciliationImportStatus.COMMITTED:
        if locked_import.idempotency_key == idempotency_key:
            return locked_import
        raise PaymentReconciliationError("A committed reconciliation import cannot be changed.")
    same_key = (
        PaymentReconciliationImport.objects.select_for_update()
        .filter(idempotency_key=idempotency_key)
        .first()
    )
    if same_key is not None and same_key.pk != locked_import.pk:
        raise PaymentReconciliationError(
            "Idempotency key belongs to another reconciliation import."
        )
    locked_account = FinanceAccount.objects.select_for_update().get(pk=locked_import.account_id)
    _require_reconciliation_account(locked_account)
    lines = list(
        PaymentReconciliationLine.objects.select_for_update()
        .filter(reconciliation_import=locked_import)
        .order_by("id")
    )
    line_by_id = {line.id: line for line in lines}
    by_line: dict[object, list[dict]] = defaultdict(list)
    payment_ids: set[object] = set()
    for allocation in allocations:
        line_id = allocation.get("line_id")
        payment_id = allocation.get("payment_id")
        if line_id not in line_by_id or payment_id is None:
            raise PaymentReconciliationError(
                "Allocations must reference staged lines and payments."
            )
        by_line[line_id].append(allocation)
        payment_ids.add(payment_id)
    if set(by_line) != set(line_by_id):
        raise PaymentReconciliationError(
            "Every staged statement line requires an explicit allocation decision."
        )
    payments = {
        payment.id: payment
        for payment in Payment.objects.select_for_update().filter(pk__in=payment_ids).order_by("id")
    }
    if len(payments) != len(payment_ids):
        raise PaymentReconciliationError("Allocated payment no longer exists.")
    actor_id = getattr(actor, "pk", None)
    allocated_payment_ids: set[object] = set()
    for line in lines:
        if line.status != PaymentReconciliationLineStatus.STAGED:
            raise PaymentReconciliationError("Only staged statement lines may be committed.")
        line_allocations = by_line[line.id]
        seen_payment_ids: set[object] = set()
        allocated_total = Decimal("0.00")
        fee_amount = Decimal(str(line_allocations[0].get("fee_amount", "0.00"))).quantize(
            Decimal("0.01")
        )
        variance_amount = Decimal(str(line_allocations[0].get("variance_amount", "0.00"))).quantize(
            Decimal("0.01")
        )
        variance_decision = str(line_allocations[0].get("variance_decision", "")).strip()
        if fee_amount < 0 or (variance_amount != 0 and not variance_decision):
            raise PaymentReconciliationError(
                "Fees must be non-negative and variances require an explicit decision."
            )
        for allocation in line_allocations:
            payment_id = allocation["payment_id"]
            if payment_id in seen_payment_ids or payment_id in allocated_payment_ids:
                raise PaymentReconciliationError(
                    "A payment can be allocated only once per reconciliation import."
                )
            seen_payment_ids.add(payment_id)
            allocated_payment_ids.add(payment_id)
            payment = payments[payment_id]
            amount = Decimal(str(allocation["amount"])).quantize(Decimal("0.01"))
            if (
                amount <= 0
                or payment.payment_status != PaymentStatus.CONFIRMED
                or payment.payment_method
                not in {
                    PaymentMethod.BANK_TRANSFER,
                    PaymentMethod.VIREMENT,
                    PaymentMethod.VERSEMENT,
                    PaymentMethod.MOBILE_MONEY,
                    PaymentMethod.MVOLA,
                    PaymentMethod.ORANGE_MONEY,
                    PaymentMethod.TAPTAP_SEND,
                }
            ):
                raise PaymentReconciliationError(
                    "Only confirmed bank-transfer or mobile-money payments may be allocated."
                )
            if amount != payment.amount:
                raise PaymentReconciliationError(
                    "A payment must be fully allocated before it can be reconciled."
                )
            allocated_total += amount
            PaymentReconciliationAllocation.objects.create(
                statement_line=line, payment=payment, amount=amount
            )
        if line.amount != allocated_total - fee_amount + variance_amount:
            raise PaymentReconciliationError(
                "Statement amount does not match allocations, fee and variance decision."
            )
        line.fee_amount, line.variance_amount, line.variance_decision = (
            fee_amount,
            variance_amount,
            variance_decision,
        )
        line.status, line.committed_at, line.committed_by_id = (
            PaymentReconciliationLineStatus.RECONCILED,
            timezone.now(),
            actor_id,
        )
        line.save(
            update_fields=[
                "fee_amount",
                "variance_amount",
                "variance_decision",
                "status",
                "committed_at",
                "committed_by",
                "updated_at",
            ]
        )
        if fee_amount:
            record_financial_journal_entry(
                account=locked_account,
                direction=FinancialJournalDirection.OUTFLOW,
                amount=fee_amount,
                occurred_at=timezone.now(),
                actor=actor,
                source_label="Bank/mobile-money reconciliation fee",
                notes=f"Statement line {line.external_reference}",
            )
        record_audit_event_on_commit(
            actor=actor,
            action="payment.reconciliation_line_committed",
            target_type="payment_reconciliation_line",
            target_id=str(line.id),
            metadata={
                "fee_amount": str(fee_amount),
                "variance_amount": str(variance_amount),
                "variance_decision": variance_decision,
            },
        )
    for payment in payments.values():
        payment.payment_status, payment.updated_by_id = PaymentStatus.RECONCILED, actor_id
        payment.full_clean()
        payment.save(update_fields=["payment_status", "updated_by", "updated_at"])
        record_audit_event_on_commit(
            actor=actor,
            action="payment.reconciled",
            target_type="payment",
            target_id=str(payment.id),
            metadata={"source": "statement_reconciliation", "amount": str(payment.amount)},
        )
    (
        locked_import.status,
        locked_import.idempotency_key,
        locked_import.committed_at,
        locked_import.committed_by_id,
    ) = PaymentReconciliationImportStatus.COMMITTED, idempotency_key, timezone.now(), actor_id
    locked_import.save(
        update_fields=["status", "idempotency_key", "committed_at", "committed_by", "updated_at"]
    )
    record_audit_event_on_commit(
        actor=actor,
        action="payment.reconciliation_import_committed",
        target_type="payment_reconciliation_import",
        target_id=str(locked_import.id),
        metadata={
            "account_id": str(locked_account.id),
            "line_count": len(lines),
            "idempotency_key": idempotency_key,
        },
    )
    return locked_import
