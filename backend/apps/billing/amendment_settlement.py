"""Transactional SYNC-05 financial settlement for applied contract amendments.

Handles partial refund obligations, amendment credit notes on issued commercial
invoices (open or settled), and upward/downward invoice corrections under the
dossier lock with DB-enforced idempotency and auditability.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from html import escape

from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from apps.audit.services import record_audit_event_on_commit
from apps.billing.amendment_projection import ZERO, project_amendment_finance
from apps.billing.models import (
    BillingCreditNote,
    BillingCreditNoteStatus,
    BillingInvoice,
    BillingInvoiceSourceKind,
    BillingInvoiceStatus,
    BillingRefundObligation,
    BillingRefundObligationStatus,
)
from apps.billing.services import BillingLifecycleError, assign_invoice_number
from apps.documents.models import (
    ContractRevisionApplication,
    DocumentInstance,
    DocumentInstanceStatus,
)
from apps.documents.pdf import (
    DocumentPDFGenerationError,
    build_pdf_artifact_storage_path,
    calculate_pdf_checksum,
    get_pdf_generator,
)
from apps.documents.registry import get_document_template_definition
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.identity.authorization import is_financial_operation_actor
from apps.reservations.models import ReservationDraft

UNAUTHORIZED_AMENDMENT_BILLING = "unauthorized_amendment_billing"
AMENDMENT_FINANCE_REQUIRES_REVIEW = "amendment_finance_requires_review"
NO_AMENDMENT_OVERPAYMENT = "no_amendment_overpayment"
INVALID_AMENDMENT_APPLICATION = "invalid_amendment_application"
AMENDMENT_INVOICE_NOT_ELIGIBLE = "amendment_invoice_not_eligible"
AMENDMENT_CREDIT_NOTE_NOT_NEEDED = "amendment_credit_note_not_needed"
AMENDMENT_CORRECTION_NOT_NEEDED = "amendment_correction_not_needed"
AMENDMENT_DOCUMENT_GENERATION_FAILED = "amendment_document_generation_failed"
DOSSIER_ALREADY_CLOSED = "dossier_already_closed"


@dataclass(frozen=True)
class AmendmentInvoiceCorrectionResult:
    direction: str  # "downward" | "upward"
    credit_note: BillingCreditNote | None = None
    refund_obligation: BillingRefundObligation | None = None
    correction_invoice: BillingInvoice | None = None


def _resolve_scope_model(scope: str):
    if scope == "titan":
        return ReservationDraft, "reservation_draft"
    if scope == "hahitantsoa":
        return HahitantsoaEventDraft, "hahitantsoa_event_draft"
    raise BillingLifecycleError(
        "Périmètre commercial invalide.", code=INVALID_AMENDMENT_APPLICATION
    )


def _assert_dossier_open(*, scope: str, draft) -> None:
    if draft.is_deleted:
        raise BillingLifecycleError("Le dossier est supprimé.", code=INVALID_AMENDMENT_APPLICATION)
    if scope == "titan":
        from apps.reservations.closeout import is_reservation_closed

        if is_reservation_closed(draft.pk):
            raise BillingLifecycleError(
                "Ce dossier est clôturé. Aucun règlement ou ajustement n'est autorisé.",
                code=DOSSIER_ALREADY_CLOSED,
            )
    else:
        from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed

        if is_hahitantsoa_event_closed(draft.pk):
            raise BillingLifecycleError(
                "Cet événement est clôturé. Aucun règlement ou ajustement n'est autorisé.",
                code=DOSSIER_ALREADY_CLOSED,
            )


def _require_effective_amendment_application(*, scope: str, draft, application_id):
    _, owner_field = _resolve_scope_model(scope)
    owner_filter = {f"{owner_field}_id": draft.pk}
    application = (
        ContractRevisionApplication.objects.select_for_update()
        .filter(pk=application_id, **owner_filter)
        .first()
    )
    if application is None or application.revision_number <= 1:
        raise BillingLifecycleError(
            "Un avenant contractuel appliqué est requis.",
            code=INVALID_AMENDMENT_APPLICATION,
        )
    latest = (
        ContractRevisionApplication.objects.filter(**owner_filter)
        .order_by("-revision_number")
        .first()
    )
    if latest is None or latest.pk != application.pk:
        raise BillingLifecycleError(
            "Seule la révision contractuelle effective courante peut être régularisée.",
            code=INVALID_AMENDMENT_APPLICATION,
        )
    return application


def _lock_invoice_after_dossier(invoice_id):
    """Lock the owning dossier BEFORE locking the BillingInvoice to prevent deadlocks."""
    owner = (
        BillingInvoice.objects.filter(pk=invoice_id)
        .values("reservation_draft_id", "hahitantsoa_event_draft_id")
        .first()
    )
    if owner is None:
        raise BillingInvoice.DoesNotExist("Billing invoice not found.")
    res_id = owner["reservation_draft_id"]
    hah_id = owner["hahitantsoa_event_draft_id"]
    if res_id and not hah_id:
        draft = ReservationDraft.objects.select_for_update().get(pk=res_id)
        scope = "titan"
    elif hah_id and not res_id:
        draft = HahitantsoaEventDraft.objects.select_for_update().get(pk=hah_id)
        scope = "hahitantsoa"
    else:
        raise BillingLifecycleError(
            "La facture doit être rattachée à un seul dossier commercial.",
            code=AMENDMENT_INVOICE_NOT_ELIGIBLE,
        )
    locked_invoice = BillingInvoice.objects.select_for_update().get(pk=invoice_id)
    return scope, draft, locked_invoice


def _emit_amendment_fiscal_document(
    *,
    scope: str,
    draft,
    application: ContractRevisionApplication,
    actor: object | None,
    document_type: str,
    document_reference: str,
    title: str,
    amount: Decimal,
    reason: str,
    notes: str,
) -> DocumentInstance:
    """Emit an immutable HTML+PDF fiscal document bound to the effective contract revision.

    Never modifies or overwrites any historical V1 invoice or prior PDF artifact.
    Raises ``BillingLifecycleError(AMENDMENT_DOCUMENT_GENERATION_FAILED)`` if PDF generation
    or storage fails so the surrounding transaction rolls back atomically.
    """
    _, owner_field = _resolve_scope_model(scope)
    template_key = f"{scope}.invoice.v1"
    template = get_document_template_definition(template_key)
    actor_id = getattr(actor, "pk", None)
    now = timezone.now()
    customer = getattr(draft, "customer", None)
    customer_name = customer.display_name if customer is not None else ""

    document = DocumentInstance.objects.create(
        **{owner_field: draft},
        customer=customer,
        effective_contract_application=application,
        template_key=template_key,
        template_version=template.version if template else "v1",
        template_label=title,
        business_scope=scope,
        document_type=document_type,
        template_status=template.status if template else "active",
        template_source_kind=template.source_kind if template else "erp",
        template_source_reference=template.source_reference if template else "",
        template_path=template.template_path if template else "",
        template_preview_path=template.preview_path if template else "",
        template_validated_by_client=template.validated_by_client if template else True,
        document_reference=document_reference,
        reservation_public_reference=draft.public_reference,
        reservation_status=draft.status,
        customer_display_name=customer_name,
        customer_email=customer.email if customer is not None else "",
        customer_phone=customer.phone if customer is not None else "",
        customer_address=customer.address if customer is not None else "",
        amendment_sequence=max(application.revision_number - 1, 1),
        invoice_amount_snapshot=amount,
        status=DocumentInstanceStatus.PREPARED,
        prepared_at=now,
        prepared_by_id=actor_id,
        notes=notes or reason,
    )

    html_content = (
        "<!DOCTYPE html><html lang='fr'><head><meta charset='utf-8'>"
        f"<title>{escape(title)} {escape(document_reference)}</title></head><body>"
        f"<h1>{escape(title)}</h1>"
        f"<p><strong>Référence :</strong> {escape(document_reference)}</p>"
        f"<p><strong>Dossier :</strong> {escape(draft.public_reference)}</p>"
        f"<p><strong>Client :</strong> {escape(customer_name)}</p>"
        f"<p><strong>Révision contractuelle effective :</strong> "
        f"V{application.revision_number} ({escape(str(application.pk))})</p>"
        f"<p><strong>Montant :</strong> {escape(str(amount))} Ar</p>"
        f"<p><strong>Motif :</strong> {escape(reason or notes)}</p>"
        "</body></html>"
    )
    html_bytes = html_content.encode("utf-8")
    html_checksum = sha256(html_bytes).hexdigest()
    html_path = (
        f"documents/{scope}/{document.id}/{document_type}-r{application.revision_number}.html"
    )
    try:
        from django.core.files.storage import default_storage

        generator = get_pdf_generator()
        pdf_bytes = generator.generate_pdf(html_content)
        if not pdf_bytes:
            raise DocumentPDFGenerationError(
                "PDF generator returned empty content.",
                code="pdf_generator_empty_output",
            )
        pdf_checksum = calculate_pdf_checksum(pdf_bytes)
        pdf_path = build_pdf_artifact_storage_path(document, pdf_checksum)
        if not default_storage.exists(html_path):
            default_storage.save(html_path, ContentFile(html_bytes))
        if not default_storage.exists(pdf_path):
            default_storage.save(pdf_path, ContentFile(pdf_bytes))
    except (DocumentPDFGenerationError, OSError, ValueError, RuntimeError) as error:
        raise BillingLifecycleError(
            f"Échec de génération du document fiscal ({document_reference}) : {error}",
            code=AMENDMENT_DOCUMENT_GENERATION_FAILED,
        ) from error

    document.storage_path = html_path
    document.content_checksum = html_checksum
    document.generated_content_size_bytes = len(html_bytes)
    document.pdf_storage_path = pdf_path
    document.pdf_content_checksum = pdf_checksum
    document.pdf_generated_at = now
    document.status = DocumentInstanceStatus.GENERATED
    document.save(
        update_fields=[
            "storage_path",
            "content_checksum",
            "generated_content_size_bytes",
            "pdf_storage_path",
            "pdf_content_checksum",
            "pdf_generated_at",
            "status",
            "updated_at",
        ]
    )
    return document


def _effective_invoice_net_amount(invoice: BillingInvoice) -> Decimal:
    credited = (
        BillingCreditNote.objects.filter(invoice=invoice)
        .exclude(status=BillingCreditNoteStatus.CANCELLED)
        .aggregate(total=Sum("amount"))["total"]
        or ZERO
    )
    supplemented = (
        BillingInvoice.objects.filter(corrected_invoice=invoice)
        .exclude(invoice_status=BillingInvoiceStatus.CANCELLED)
        .aggregate(total=Sum("amount"))["total"]
        or ZERO
    )
    return invoice.amount - credited + supplemented


def sync_amendment_refund_obligation(
    *,
    scope: str,
    draft,
    application: ContractRevisionApplication,
    actor: object | None,
    notes: str = "",
) -> BillingRefundObligation | None:
    """Supersede obsolete pending obligations and sync the active amendment refund obligation.

    Caller holds the dossier row lock inside ``transaction.atomic()``.
    Any prior PENDING amendment refund obligation from an earlier revision is marked
    ``SUPERSEDED`` with full audit trail before computing the live reimbursable overpayment.
    Returns ``None`` when there is no uncovered commercial overpayment.
    """
    _, owner_field = _resolve_scope_model(scope)
    actor_id = getattr(actor, "pk", None)
    now = timezone.now()

    obsolete_pending = list(
        BillingRefundObligation.objects.select_for_update()
        .filter(
            **{owner_field: draft},
            contract_revision_application__isnull=False,
            status=BillingRefundObligationStatus.PENDING,
        )
        .exclude(contract_revision_application=application)
        .order_by("pk")
    )
    for prior in obsolete_pending:
        prior_reason = (
            f"Obligation obsolète remplacée par la révision contractuelle "
            f"{application.revision_number}."
        )
        prior.status = BillingRefundObligationStatus.SUPERSEDED
        prior.superseded_at = now
        prior.superseded_by_id = actor_id
        prior.superseded_by_application = application
        prior.superseded_reason = prior_reason
        prior.updated_by_id = actor_id
        prior.full_clean()
        prior.save(
            update_fields=[
                "status",
                "superseded_at",
                "superseded_by",
                "superseded_by_application",
                "superseded_reason",
                "updated_by",
                "updated_at",
            ]
        )
        record_audit_event_on_commit(
            actor=actor,
            action="billing.amendment_refund_obligation_superseded",
            target_type="billing_refund_obligation",
            target_id=str(prior.pk),
            metadata={
                "scope": scope,
                "dossier_id": str(draft.pk),
                "previous_application_id": str(prior.contract_revision_application_id),
                "superseded_by_application_id": str(application.pk),
                "new_revision_number": application.revision_number,
                "previous_refund_amount": str(prior.refund_amount),
                "reason": prior_reason,
            },
        )

    existing = (
        BillingRefundObligation.objects.select_for_update()
        .filter(contract_revision_application=application)
        .first()
    )
    if existing is not None:
        return existing

    projection = project_amendment_finance(draft=draft, proposed_total=draft.total_amount)
    if projection["requires_review"]:
        raise BillingLifecycleError(
            "La situation financière du dossier exige une revue manuelle avant remboursement.",
            code=AMENDMENT_FINANCE_REQUIRES_REVIEW,
        )
    projected_overpayment = projection["projected_overpayment"] or ZERO
    pending_refunds = projection["pending_billing_refunds"] or ZERO
    outstanding = projected_overpayment - pending_refunds
    if outstanding <= ZERO:
        return None

    default_notes = notes or (
        f"Remboursement partiel issu de l'avenant appliqué "
        f"(révision {application.revision_number})."
    )
    try:
        with transaction.atomic():
            obligation = BillingRefundObligation.objects.create(
                **{owner_field: draft},
                contract_revision_application=application,
                refund_amount=outstanding,
                status=BillingRefundObligationStatus.PENDING,
                notes=default_notes,
                created_by_id=actor_id,
                updated_by_id=actor_id,
            )
    except IntegrityError:
        return BillingRefundObligation.objects.get(contract_revision_application=application)

    record_audit_event_on_commit(
        actor=actor,
        action="billing.amendment_refund_obligation_created",
        target_type="billing_refund_obligation",
        target_id=str(obligation.pk),
        metadata={
            "scope": scope,
            "dossier_id": str(draft.pk),
            "contract_revision_application_id": str(application.pk),
            "revision_number": application.revision_number,
            "refund_amount": str(obligation.refund_amount),
            "status": obligation.status,
        },
    )
    return obligation


@transaction.atomic
def create_amendment_refund_obligation(
    *,
    scope: str,
    dossier_id,
    application_id,
    actor: object | None,
    notes: str = "",
) -> BillingRefundObligation:
    """Explicitly create or replay a partial refund obligation for an applied amendment."""
    if not is_financial_operation_actor(actor=actor):
        raise BillingLifecycleError(
            "Droit financier requis pour créer une obligation de remboursement d'avenant.",
            code=UNAUTHORIZED_AMENDMENT_BILLING,
        )
    model, _ = _resolve_scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    _assert_dossier_open(scope=scope, draft=draft)
    application = _require_effective_amendment_application(
        scope=scope, draft=draft, application_id=application_id
    )
    obligation = sync_amendment_refund_obligation(
        scope=scope,
        draft=draft,
        application=application,
        actor=actor,
        notes=notes,
    )
    if obligation is None:
        raise BillingLifecycleError(
            "Aucun trop-perçu commercial à rembourser pour cet avenant.",
            code=NO_AMENDMENT_OVERPAYMENT,
        )
    return obligation


@transaction.atomic
def issue_amendment_credit_note(
    *,
    invoice_id,
    application_id,
    actor: object | None,
    reason: str = "",
    notes: str = "",
) -> BillingCreditNote:
    """Issue (or replay) an exact credit note on an issued commercial invoice after amendment."""
    if not is_financial_operation_actor(actor=actor):
        raise BillingLifecycleError(
            "Droit financier requis pour émettre un avoir sur facture.",
            code=UNAUTHORIZED_AMENDMENT_BILLING,
        )
    scope, draft, locked_invoice = _lock_invoice_after_dossier(invoice_id)
    if (
        locked_invoice.source_kind != BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT
        or locked_invoice.invoice_status == BillingInvoiceStatus.CANCELLED
        or locked_invoice.corrected_invoice_id is not None
    ):
        raise BillingLifecycleError(
            "Seule une facture commerciale émise et non annulée peut recevoir un avoir d'avenant.",
            code=AMENDMENT_INVOICE_NOT_ELIGIBLE,
        )
    _assert_dossier_open(scope=scope, draft=draft)
    application = _require_effective_amendment_application(
        scope=scope, draft=draft, application_id=application_id
    )

    existing = (
        BillingCreditNote.objects.select_for_update()
        .filter(invoice=locked_invoice, contract_revision_application=application)
        .exclude(status=BillingCreditNoteStatus.CANCELLED)
        .first()
    )
    if existing is not None:
        return existing

    effective_invoiced = _effective_invoice_net_amount(locked_invoice)
    credit_amount = effective_invoiced - draft.total_amount
    if credit_amount <= ZERO:
        raise BillingLifecycleError(
            "Le montant net facturé ne dépasse pas le total de l'avenant : aucun avoir requis.",
            code=AMENDMENT_CREDIT_NOTE_NOT_NEEDED,
        )
    if credit_amount > effective_invoiced:
        raise BillingLifecycleError(
            "L'avoir calculé dépasse le montant net facturé de la famille de factures.",
            code=AMENDMENT_INVOICE_NOT_ELIGIBLE,
        )

    actor_id = getattr(actor, "pk", None)
    credit_reason = reason.strip() or (
        f"Avoir de régularisation suite à l'avenant signé (révision {application.revision_number})."
    )
    try:
        with transaction.atomic():
            base_ref = locked_invoice.number or locked_invoice.pk.hex[:8]
            credit_ref = f"AV-{base_ref}-R{application.revision_number}"
            if DocumentInstance.objects.filter(document_reference=credit_ref).exists():
                credit_ref = f"{credit_ref}-{application.pk.hex[:6]}"
            credit_doc = _emit_amendment_fiscal_document(
                scope=scope,
                draft=draft,
                application=application,
                actor=actor,
                document_type="credit_note",
                document_reference=credit_ref,
                title="Avoir de régularisation",
                amount=credit_amount,
                reason=credit_reason,
                notes=notes or "",
            )
            credit_note = BillingCreditNote.objects.create(
                invoice=locked_invoice,
                contract_revision_application=application,
                document_instance=credit_doc,
                amount=credit_amount,
                reason=credit_reason,
                status=BillingCreditNoteStatus.ISSUED,
                issued_at=timezone.now(),
                notes=notes or "",
                created_by_id=actor_id,
                updated_by_id=actor_id,
            )
    except IntegrityError:
        return (
            BillingCreditNote.objects.filter(
                invoice=locked_invoice, contract_revision_application=application
            )
            .exclude(status=BillingCreditNoteStatus.CANCELLED)
            .get()
        )

    record_audit_event_on_commit(
        actor=actor,
        action="billing.amendment_credit_note_issued",
        target_type="billing_credit_note",
        target_id=str(credit_note.pk),
        metadata={
            "scope": scope,
            "dossier_id": str(draft.pk),
            "invoice_id": str(locked_invoice.pk),
            "contract_revision_application_id": str(application.pk),
            "document_instance_id": str(credit_note.document_instance_id),
            "amount": str(credit_note.amount),
            "reason": credit_reason,
        },
    )
    return credit_note


@transaction.atomic
def issue_amendment_invoice_correction(
    *,
    invoice_id,
    application_id,
    actor: object | None,
    reason: str = "",
    notes: str = "",
) -> AmendmentInvoiceCorrectionResult:
    """Reconcile an issued commercial invoice with an applied contract amendment.

    Preserves fiscal immutability (never mutates original invoice amount):
    - Downward amendment: issues credit note + creates pending refund obligation if overpaid.
    - Upward amendment: issues a linked supplementary corrective invoice for the delta.
    """
    if not is_financial_operation_actor(actor=actor):
        raise BillingLifecycleError(
            "Droit financier requis pour corriger une facture émise.",
            code=UNAUTHORIZED_AMENDMENT_BILLING,
        )
    scope, draft, locked_invoice = _lock_invoice_after_dossier(invoice_id)
    if (
        locked_invoice.source_kind != BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT
        or locked_invoice.invoice_status == BillingInvoiceStatus.CANCELLED
        or locked_invoice.corrected_invoice_id is not None
    ):
        raise BillingLifecycleError(
            "Seule une facture commerciale émise et non annulée peut être corrigée par avenant.",
            code=AMENDMENT_INVOICE_NOT_ELIGIBLE,
        )
    _assert_dossier_open(scope=scope, draft=draft)
    application = _require_effective_amendment_application(
        scope=scope, draft=draft, application_id=application_id
    )

    # Check idempotent replay first for both directions
    existing_credit = (
        BillingCreditNote.objects.select_for_update()
        .filter(invoice=locked_invoice, contract_revision_application=application)
        .exclude(status=BillingCreditNoteStatus.CANCELLED)
        .first()
    )
    if existing_credit is not None:
        refund_obligation = sync_amendment_refund_obligation(
            scope=scope,
            draft=draft,
            application=application,
            actor=actor,
            notes=notes,
        )
        return AmendmentInvoiceCorrectionResult(
            direction="downward",
            credit_note=existing_credit,
            refund_obligation=refund_obligation,
        )
    existing_supplement = (
        BillingInvoice.objects.select_for_update()
        .filter(corrected_invoice=locked_invoice, contract_revision_application=application)
        .exclude(invoice_status=BillingInvoiceStatus.CANCELLED)
        .first()
    )
    if existing_supplement is not None:
        return AmendmentInvoiceCorrectionResult(
            direction="upward",
            correction_invoice=existing_supplement,
        )

    effective_invoiced = _effective_invoice_net_amount(locked_invoice)
    delta = draft.total_amount - effective_invoiced
    if delta == ZERO:
        raise BillingLifecycleError(
            "La facture émise correspond déjà au total contractuel effectif.",
            code=AMENDMENT_CORRECTION_NOT_NEEDED,
        )

    if delta < ZERO:
        credit_note = issue_amendment_credit_note(
            invoice_id=locked_invoice.pk,
            application_id=application.pk,
            actor=actor,
            reason=reason,
            notes=notes,
        )
        refund_obligation = sync_amendment_refund_obligation(
            scope=scope,
            draft=draft,
            application=application,
            actor=actor,
            notes=notes,
        )
        return AmendmentInvoiceCorrectionResult(
            direction="downward",
            credit_note=credit_note,
            refund_obligation=refund_obligation,
        )

    _, owner_field = _resolve_scope_model(scope)
    actor_id = getattr(actor, "pk", None)
    correction_notes = (
        notes
        or reason
        or (
            f"Facture rectificative complémentaire suite à l'avenant "
            f"(révision {application.revision_number})."
        )
    )
    try:
        with transaction.atomic():
            correction_invoice = BillingInvoice.objects.create(
                **{owner_field: draft},
                source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
                invoice_status=BillingInvoiceStatus.OPEN,
                corrected_invoice=locked_invoice,
                contract_revision_application=application,
                amount=delta,
                issued_at=timezone.now(),
                notes=correction_notes,
                created_by_id=actor_id,
                updated_by_id=actor_id,
            )
            assign_invoice_number(invoice=correction_invoice)
            correction_doc = _emit_amendment_fiscal_document(
                scope=scope,
                draft=draft,
                application=application,
                actor=actor,
                document_type="invoice",
                document_reference=correction_invoice.number,
                title="Facture rectificative complémentaire",
                amount=delta,
                reason=reason or correction_notes,
                notes=correction_notes,
            )
            correction_invoice.document_instance = correction_doc
            correction_invoice.save(update_fields=["document_instance", "updated_at"])
    except IntegrityError:
        existing_invoice = (
            BillingInvoice.objects.filter(
                corrected_invoice=locked_invoice, contract_revision_application=application
            )
            .exclude(invoice_status=BillingInvoiceStatus.CANCELLED)
            .get()
        )
        return AmendmentInvoiceCorrectionResult(
            direction="upward",
            correction_invoice=existing_invoice,
        )

    record_audit_event_on_commit(
        actor=actor,
        action="billing.amendment_correction_invoice_issued",
        target_type="billing_invoice",
        target_id=str(correction_invoice.pk),
        metadata={
            "scope": scope,
            "dossier_id": str(draft.pk),
            "corrected_invoice_id": str(locked_invoice.pk),
            "contract_revision_application_id": str(application.pk),
            "document_instance_id": str(correction_invoice.document_instance_id),
            "amount": str(correction_invoice.amount),
        },
    )
    return AmendmentInvoiceCorrectionResult(
        direction="upward",
        correction_invoice=correction_invoice,
    )
