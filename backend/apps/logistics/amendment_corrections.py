"""Transactional SYNC-04 post-dispatch logistics corrections for applied contract amendments.

Supports:
- Complementary outbound dispatches when a signed amendment increases quantities or adds items
  after stock has already been dispatched.
- Corrective returns when a signed amendment reduces quantities or removes items after dispatch,
  recording both conforming reintegration and canonical breakage (casse) while preserving stock
  truth, strict lock ordering, DB-backed idempotency, and on-commit audit events.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from apps.audit.services import record_audit_event_on_commit
from apps.documents.models import ContractRevisionApplication
from apps.hahitantsoa.models import HahitantsoaEventDraft, HahitantsoaEventDraftLine
from apps.inventory.models import (
    InventoryItem,
    InventoryReturnOperation,
    InventoryReturnOperationLine,
    InventoryReturnOperationLineConditionStatus,
    InventoryReturnOperationStatus,
    InventoryStockMovement,
    InventoryStockMovementType,
)
from apps.inventory.services import (
    InventoryStockMovementError,
    create_inventory_stock_movement,
    get_current_inventory_stock,
)
from apps.inventory.stock_alerts import reconcile_inventory_stock_alerts
from apps.logistics.models import (
    LogisticsAmendmentCorrectionKind,
    LogisticsEvent,
    LogisticsEventItemLine,
    LogisticsEventStatus,
    LogisticsEventType,
    LogisticsOperationKind,
)
from apps.logistics.services import LogisticsServiceError, _require_logistics_actor
from apps.reservations.models import ReservationDraft, ReservationDraftLine

AMENDMENT_LOGISTICS_INVALID_SCOPE = "amendment_logistics_invalid_scope"
AMENDMENT_LOGISTICS_DOSSIER_CLOSED = "amendment_logistics_dossier_closed"
AMENDMENT_LOGISTICS_INVALID_APPLICATION = "amendment_logistics_invalid_application"
AMENDMENT_LOGISTICS_NO_PRIOR_DISPATCH = "amendment_logistics_no_prior_dispatch"
AMENDMENT_LOGISTICS_NO_COMPLEMENTARY_OUTBOUND = "amendment_logistics_no_complementary_outbound"
AMENDMENT_LOGISTICS_NO_CORRECTIVE_RETURN = "amendment_logistics_no_corrective_return"
AMENDMENT_LOGISTICS_INSUFFICIENT_STOCK = "amendment_logistics_insufficient_stock"
AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN = "amendment_logistics_invalid_return_breakdown"
AMENDMENT_LOGISTICS_RETURN_DETAILS_REQUIRED = "amendment_logistics_return_details_required"
AMENDMENT_LOGISTICS_NOT_CONFIRMED = "amendment_logistics_not_confirmed"
AMENDMENT_LOGISTICS_FINANCE_REVIEW_REQUIRED = "amendment_logistics_finance_review_required"
AMENDMENT_LOGISTICS_REQUIRES_FULL_PAYMENT = "amendment_logistics_requires_full_payment"
AMENDMENT_LOGISTICS_REQUIRES_ISSUED_INVOICE = "amendment_logistics_requires_issued_invoice"
AMENDMENT_LOGISTICS_INVOICE_REGULARIZATION_REQUIRED = (
    "amendment_logistics_invoice_regularization_required"
)
AMENDMENT_LOGISTICS_OPEN_INVOICE_UNSETTLED = "amendment_logistics_open_invoice_unsettled"
AMENDMENT_LOGISTICS_DOCUMENT_PDF_MISSING = "amendment_logistics_document_pdf_missing"
AMENDMENT_LOGISTICS_DOCUMENT_REVISION_MISMATCH = "amendment_logistics_document_revision_mismatch"
AMENDMENT_LOGISTICS_DELIVERY_NOTE_FAILED = "amendment_logistics_delivery_note_failed"


@dataclass(frozen=True)
class AmendmentLogisticsCorrectionResult:
    correction_kind: str
    logistics_event: LogisticsEvent
    stock_movements: tuple[InventoryStockMovement, ...]
    return_operation: InventoryReturnOperation | None = None
    delivery_note_document: object | None = None
    replayed: bool = False


def _resolve_scope(scope: str):
    if scope == "titan":
        return ReservationDraft, "reservation_draft"
    if scope == "hahitantsoa":
        return HahitantsoaEventDraft, "hahitantsoa_event_draft"
    raise LogisticsServiceError(
        "Périmètre logistique invalide.", code=AMENDMENT_LOGISTICS_INVALID_SCOPE
    )


def _assert_dossier_open(*, scope: str, draft) -> None:
    if draft.is_deleted:
        raise LogisticsServiceError(
            "Le dossier est supprimé.", code=AMENDMENT_LOGISTICS_INVALID_APPLICATION
        )
    if scope == "titan":
        from apps.reservations.closeout import is_reservation_closed

        if is_reservation_closed(draft.pk):
            raise LogisticsServiceError(
                "Ce dossier est clôturé. Aucune correction logistique n'est autorisée.",
                code=AMENDMENT_LOGISTICS_DOSSIER_CLOSED,
            )
    else:
        from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed

        if is_hahitantsoa_event_closed(draft.pk):
            raise LogisticsServiceError(
                "Cet événement est clôturé. Aucune correction logistique n'est autorisée.",
                code=AMENDMENT_LOGISTICS_DOSSIER_CLOSED,
            )


def _require_effective_amendment_application(*, scope: str, draft, application_id):
    _, owner_field = _resolve_scope(scope)
    owner_filter = {f"{owner_field}_id": draft.pk}
    application = (
        ContractRevisionApplication.objects.select_for_update()
        .filter(pk=application_id, **owner_filter)
        .first()
    )
    if application is None or application.revision_number <= 1:
        raise LogisticsServiceError(
            "Un avenant contractuel appliqué est requis pour une correction logistique.",
            code=AMENDMENT_LOGISTICS_INVALID_APPLICATION,
        )
    latest = (
        ContractRevisionApplication.objects.filter(**owner_filter)
        .order_by("-revision_number")
        .first()
    )
    if latest is None or latest.pk != application.pk:
        raise LogisticsServiceError(
            "Seule la révision contractuelle effective courante peut être corrigée.",
            code=AMENDMENT_LOGISTICS_INVALID_APPLICATION,
        )
    return application


def _target_material_quantities(*, scope: str, draft) -> dict[UUID, int]:
    totals: dict[UUID, int] = defaultdict(int)
    if scope == "titan":
        rows = (
            ReservationDraftLine.objects.filter(
                reservation_draft=draft,
                is_deleted=False,
                inventory_item__isnull=False,
            )
            .values("inventory_item_id")
            .annotate(total_qty=Sum("quantity"))
        )
    else:
        rows = (
            HahitantsoaEventDraftLine.objects.filter(
                event_draft=draft,
                is_deleted=False,
                inventory_item__isnull=False,
            )
            .values("inventory_item_id")
            .annotate(total_qty=Sum("quantity"))
        )
    for row in rows:
        qty = int(row["total_qty"] or 0)
        if qty > 0:
            totals[row["inventory_item_id"]] += qty
    return dict(totals)


def _physical_dispatch_snapshot(*, scope: str, draft) -> tuple[bool, dict[UUID, int]]:
    _, owner_field = _resolve_scope(scope)
    owner_filter = {f"{owner_field}_id": draft.pk}

    outbound_rows = (
        InventoryStockMovement.objects.filter(
            **owner_filter,
            movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
        )
        .values("inventory_item_id")
        .annotate(total_qty=Sum("quantity"))
    )
    dispatched: dict[UUID, int] = {}
    for row in outbound_rows:
        qty = int(row["total_qty"] or 0)
        if qty > 0:
            dispatched[row["inventory_item_id"]] = qty

    has_prior_dispatch = bool(dispatched)

    # Account for validated return operations (conforming + breakage = expected_quantity)
    # plus any standalone inbound returns not tied to a return operation.
    returned: dict[UUID, int] = defaultdict(int)
    return_line_rows = (
        InventoryReturnOperationLine.objects.filter(
            **{f"return_operation__{owner_field}_id": draft.pk},
            return_operation__status=InventoryReturnOperationStatus.VALIDATED,
        )
        .values("inventory_item_id")
        .annotate(total_qty=Sum("expected_quantity"))
    )
    for row in return_line_rows:
        returned[row["inventory_item_id"]] += int(row["total_qty"] or 0)

    standalone_return_rows = (
        InventoryStockMovement.objects.filter(
            **owner_filter,
            movement_type=InventoryStockMovementType.INBOUND_RETURN,
            return_operation__isnull=True,
        )
        .values("inventory_item_id")
        .annotate(total_qty=Sum("quantity"))
    )
    for row in standalone_return_rows:
        returned[row["inventory_item_id"]] += int(row["total_qty"] or 0)

    net_dispatched: dict[UUID, int] = {}
    for item_id in dispatched.keys() | returned.keys():
        net_qty = max(dispatched.get(item_id, 0) - returned.get(item_id, 0), 0)
        if net_qty > 0:
            net_dispatched[item_id] = net_qty
    return has_prior_dispatch, net_dispatched


def compute_post_dispatch_amendment_deltas(*, scope: str, draft) -> dict:
    """Compute post-dispatch material deltas between effective contract lines and physical stock."""
    _, owner_field = _resolve_scope(scope)
    owner_filter = {f"{owner_field}_id": draft.pk}
    latest = (
        ContractRevisionApplication.objects.filter(**owner_filter)
        .order_by("-revision_number")
        .first()
    )
    target = _target_material_quantities(scope=scope, draft=draft)
    has_prior_dispatch, net_dispatched = _physical_dispatch_snapshot(scope=scope, draft=draft)

    item_ids = sorted(target.keys() | net_dispatched.keys())
    items_by_id = InventoryItem.objects.in_bulk(item_ids)

    complementary_outbound: list[dict] = []
    corrective_return: list[dict] = []
    for item_id in item_ids:
        target_qty = target.get(item_id, 0)
        dispatched_qty = net_dispatched.get(item_id, 0)
        delta = target_qty - dispatched_qty
        item = items_by_id.get(item_id)
        item_name = item.name if item is not None else str(item_id)
        if delta > 0:
            complementary_outbound.append(
                {
                    "inventory_item_id": item_id,
                    "inventory_item_name": item_name,
                    "target_quantity": target_qty,
                    "net_dispatched_quantity": dispatched_qty,
                    "quantity": delta,
                }
            )
        elif delta < 0:
            corrective_return.append(
                {
                    "inventory_item_id": item_id,
                    "inventory_item_name": item_name,
                    "target_quantity": target_qty,
                    "net_dispatched_quantity": dispatched_qty,
                    "quantity": abs(delta),
                }
            )

    return {
        "scope": scope,
        "dossier_id": draft.pk,
        "effective_application_id": latest.pk if latest is not None else None,
        "effective_revision_number": latest.revision_number if latest is not None else None,
        "has_prior_dispatch": has_prior_dispatch,
        "complementary_outbound_lines": complementary_outbound,
        "corrective_return_lines": corrective_return,
    }


def _replayed_outbound_result(
    *, event: LogisticsEvent, application: ContractRevisionApplication
) -> AmendmentLogisticsCorrectionResult:
    movements = tuple(
        InventoryStockMovement.objects.filter(
            source_label=f"amendment_complementary_outbound:{application.pk}",
            movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
        ).order_by("created_at", "id")
    )
    return AmendmentLogisticsCorrectionResult(
        correction_kind=LogisticsAmendmentCorrectionKind.COMPLEMENTARY_OUTBOUND,
        logistics_event=event,
        stock_movements=movements,
        return_operation=None,
        delivery_note_document=event.document_instance,
        replayed=True,
    )


def _replayed_return_result(*, event: LogisticsEvent) -> AmendmentLogisticsCorrectionResult:
    return_operation = (
        InventoryReturnOperation.objects.filter(logistics_event=event)
        .prefetch_related("lines")
        .first()
    )
    movements = (
        tuple(
            InventoryStockMovement.objects.filter(return_operation=return_operation).order_by(
                "created_at", "id"
            )
        )
        if return_operation is not None
        else ()
    )
    return AmendmentLogisticsCorrectionResult(
        correction_kind=LogisticsAmendmentCorrectionKind.CORRECTIVE_RETURN,
        logistics_event=event,
        stock_movements=movements,
        return_operation=return_operation,
        replayed=True,
    )


def _document_has_stored_pdf(document) -> bool:
    from hashlib import sha256

    from django.core.files.storage import default_storage

    if not (
        document is not None
        and document.status in ("generated", "issued")
        and document.pdf_generated_at is not None
        and document.pdf_storage_path
        and document.pdf_content_checksum
    ):
        return False

    digest = sha256()
    try:
        with default_storage.open(document.pdf_storage_path, "rb") as artifact:
            for chunk in iter(lambda: artifact.read(64 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return False
    return digest.hexdigest() == document.pdf_content_checksum


def _assert_complementary_outbound_commercial_prerequisites(
    *, scope: str, draft, application: ContractRevisionApplication
) -> None:
    """Enforce documentary, financial, and invoice regularization gates before outbound (F03-R)."""
    from decimal import Decimal

    from apps.billing.amendment_projection import project_amendment_finance
    from apps.billing.models import (
        BillingCreditNote,
        BillingCreditNoteStatus,
        BillingInvoice,
        BillingInvoiceSourceKind,
        BillingInvoiceStatus,
    )

    if (
        draft.status != "confirmed"
        or not draft.contract_signed_at
        or not draft.required_deposit_received_at
        or not draft.confirmed_at
    ):
        raise LogisticsServiceError(
            "Le dossier doit être confirmé (contrat signé et acompte reçu) avant toute sortie "
            "complémentaire.",
            code=AMENDMENT_LOGISTICS_NOT_CONFIRMED,
        )

    projection = project_amendment_finance(draft=draft, proposed_total=draft.total_amount)
    if projection["requires_review"]:
        raise LogisticsServiceError(
            "La situation financière du dossier exige une revue manuelle avant toute sortie "
            "complémentaire.",
            code=AMENDMENT_LOGISTICS_FINANCE_REVIEW_REQUIRED,
        )
    commercial_net = projection["commercial_net"] or Decimal("0.00")
    if commercial_net < draft.total_amount:
        raise LogisticsServiceError(
            (
                f"Le dossier doit être intégralement soldé avant la sortie complémentaire "
                f"({commercial_net} Ar nets encaissés pour {draft.total_amount} Ar requis)."
            ),
            code=AMENDMENT_LOGISTICS_REQUIRES_FULL_PAYMENT,
        )

    _, owner_field = _resolve_scope(scope)
    owner_filter = {f"{owner_field}_id": draft.pk}

    # Serialize invoice & credit-note checks against concurrent cancellations (P2 hardening).
    locked_invoice_ids = list(
        BillingInvoice.objects.select_for_update()
        .filter(
            **owner_filter,
            source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT,
        )
        .exclude(invoice_status=BillingInvoiceStatus.CANCELLED)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    active_invoices = list(
        BillingInvoice.objects.select_related(
            "document_instance",
            "document_instance__effective_contract_application",
            "contract_revision_application",
        )
        .filter(pk__in=locked_invoice_ids)
        .order_by("pk")
    )

    if not active_invoices:
        raise LogisticsServiceError(
            "Une facture commerciale émise (PDF et écriture comptable) est obligatoire avant "
            "toute sortie complémentaire.",
            code=AMENDMENT_LOGISTICS_REQUIRES_ISSUED_INVOICE,
        )

    if any(inv.invoice_status == BillingInvoiceStatus.OPEN for inv in active_invoices):
        raise LogisticsServiceError(
            "La facture commerciale complémentaire doit être soldée avant toute sortie "
            "complémentaire.",
            code=AMENDMENT_LOGISTICS_OPEN_INVOICE_UNSETTLED,
        )

    locked_credit_note_ids = list(
        BillingCreditNote.objects.select_for_update()
        .filter(invoice_id__in=locked_invoice_ids)
        .exclude(status=BillingCreditNoteStatus.CANCELLED)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    active_credit_notes = list(
        BillingCreditNote.objects.select_related(
            "document_instance",
            "document_instance__effective_contract_application",
            "contract_revision_application",
        )
        .filter(pk__in=locked_credit_note_ids)
        .order_by("pk")
    )

    for inv in active_invoices:
        if not _document_has_stored_pdf(inv.document_instance):
            raise LogisticsServiceError(
                "Chaque facture commerciale active (initiale et rectificative) doit disposer "
                "d'un PDF émis, présent et intègre avant toute sortie complémentaire.",
                code=AMENDMENT_LOGISTICS_DOCUMENT_PDF_MISSING,
            )
        if inv.corrected_invoice_id is not None:
            inv_app = inv.document_instance.effective_contract_application
            if (
                inv.contract_revision_application_id is None
                or inv_app is None
                or inv_app.pk != inv.contract_revision_application_id
                or not (1 < inv_app.revision_number <= application.revision_number)
            ):
                raise LogisticsServiceError(
                    "La facture rectificative n'est pas rattachée à sa révision contractuelle.",
                    code=AMENDMENT_LOGISTICS_DOCUMENT_REVISION_MISMATCH,
                )

    for credit_note in active_credit_notes:
        if not _document_has_stored_pdf(credit_note.document_instance):
            raise LogisticsServiceError(
                "Chaque avoir commercial actif doit disposer d'un PDF émis, présent et intègre "
                "avant toute sortie complémentaire.",
                code=AMENDMENT_LOGISTICS_DOCUMENT_PDF_MISSING,
            )
        if credit_note.contract_revision_application_id is not None:
            cn_app = credit_note.document_instance.effective_contract_application
            if (
                cn_app is None
                or cn_app.pk != credit_note.contract_revision_application_id
                or not (1 < cn_app.revision_number <= application.revision_number)
            ):
                raise LogisticsServiceError(
                    "L'avoir commercial actif n'est pas rattaché à sa révision contractuelle.",
                    code=AMENDMENT_LOGISTICS_DOCUMENT_REVISION_MISMATCH,
                )

    total_invoiced = sum((inv.amount for inv in active_invoices), Decimal("0.00"))
    total_credited = sum((cn.amount for cn in active_credit_notes), Decimal("0.00"))
    net_invoiced = total_invoiced - total_credited
    if net_invoiced != draft.total_amount:
        raise LogisticsServiceError(
            (
                f"La facturation commerciale nette ({net_invoiced} Ar) doit correspondre "
                f"exactement à la révision contractuelle ({draft.total_amount} Ar) avant "
                f"toute sortie complémentaire."
            ),
            code=AMENDMENT_LOGISTICS_INVOICE_REGULARIZATION_REQUIRED,
        )

    # Anti-V1-only check: when the effective revision diverges from base invoicing or
    # carries active credit notes/corrections, verify documentary linkage to post-V1
    # regularization (and specifically to this revision whenever it changed the total).
    base_invoices = [inv for inv in active_invoices if inv.corrected_invoice_id is None]
    base_total = sum((inv.amount for inv in base_invoices), Decimal("0.00"))
    has_current_revision_doc = any(
        inv.document_instance.effective_contract_application_id == application.pk
        for inv in active_invoices
    ) or any(
        cn.document_instance.effective_contract_application_id == application.pk
        for cn in active_credit_notes
    )
    has_post_v1_regularization_doc = any(
        inv.document_instance.effective_contract_application is not None
        and 1
        < inv.document_instance.effective_contract_application.revision_number
        <= application.revision_number
        for inv in active_invoices
    ) or any(
        cn.document_instance.effective_contract_application is not None
        and 1
        < cn.document_instance.effective_contract_application.revision_number
        <= application.revision_number
        for cn in active_credit_notes
    )
    if base_total != draft.total_amount or active_credit_notes:
        changed_total = _application_changed_contract_total(application)
        if changed_total and not has_current_revision_doc:
            raise LogisticsServiceError(
                "Un document fiscal de régularisation émis et rattaché à la révision contractuelle "
                "effective est requis avant toute sortie complémentaire.",
                code=AMENDMENT_LOGISTICS_DOCUMENT_REVISION_MISMATCH,
            )
        if not changed_total and not has_post_v1_regularization_doc:
            raise LogisticsServiceError(
                "Un document fiscal de régularisation post-V1 valide est requis avant toute sortie "
                "complémentaire.",
                code=AMENDMENT_LOGISTICS_DOCUMENT_REVISION_MISMATCH,
            )


def _proposal_total_amount(proposal) -> Decimal | None:
    if proposal is None or not proposal.canonical_content:
        return None
    try:
        payload = json.loads(bytes(proposal.canonical_content).decode("utf-8"))
        content = payload.get("content") if isinstance(payload, dict) else None
        if not isinstance(content, dict):
            return None
        snapshot = content.get("business_snapshot")
        raw = snapshot.get("total_amount") if isinstance(snapshot, dict) else None
        if raw is None:
            raw = content.get("total_amount")
        return Decimal(str(raw)) if raw is not None else None
    except ValueError, TypeError, ArithmeticError, UnicodeDecodeError:
        return None


def _application_changed_contract_total(application: ContractRevisionApplication) -> bool:
    """Return True unless canonical snapshots prove this revision kept the exact prior total."""
    predecessor = application.predecessor_application
    if predecessor is None:
        return True
    current_total = _proposal_total_amount(application.proposal)
    prev_total = _proposal_total_amount(predecessor.proposal)
    if current_total is None or prev_total is None:
        return True
    return current_total != prev_total


def _emit_complementary_delivery_note(
    *, scope: str, draft, application: ContractRevisionApplication, event: LogisticsEvent, actor
):
    """Emit and store the complementary delivery note PDF bound to the effective revision."""
    from apps.documents.pdf import DocumentPDFGenerationError
    from apps.documents.runtime import DocumentRuntimeGenerationError
    from apps.documents.services import (
        CommercialDocumentContextError,
        create_document_instance_from_hahitantsoa_event_draft,
        create_document_instance_from_reservation_draft,
        generate_document_instance_pdf,
        generate_hahitantsoa_event_draft_document_instance_html,
        generate_reservation_draft_document_instance_html,
    )

    doc_notes = (
        f"Bon de livraison complémentaire — avenant révision {application.revision_number} "
        f"(événement logistique {event.pk})."
    )
    doc_date = timezone.localtime(event.scheduled_at).date() if event.scheduled_at else None
    try:
        if scope == "titan":
            doc = create_document_instance_from_reservation_draft(
                reservation_draft=draft,
                template_key="titan.delivery_note.v1",
                actor=actor,
                notes=doc_notes,
                document_date=doc_date,
                amendment_sequence=max(application.revision_number - 1, 1),
            )
            doc.document_reference = f"{doc.document_reference}-R{application.revision_number}"
            doc.save(update_fields=["document_reference", "updated_at"])
            event.document_instance = doc
            event.save(update_fields=["document_instance", "updated_at"])
            doc = generate_reservation_draft_document_instance_html(
                reservation_draft=draft,
                document_instance_id=doc.id,
                actor=actor,
            )
        else:
            doc = create_document_instance_from_hahitantsoa_event_draft(
                event_draft=draft,
                template_key="hahitantsoa.delivery_note.v1",
                actor=actor,
                notes=doc_notes,
                document_date=doc_date,
                amendment_sequence=max(application.revision_number - 1, 1),
            )
            doc.document_reference = f"{doc.document_reference}-R{application.revision_number}"
            doc.save(update_fields=["document_reference", "updated_at"])
            event.document_instance = doc
            event.save(update_fields=["document_instance", "updated_at"])
            doc = generate_hahitantsoa_event_draft_document_instance_html(
                event_draft=draft,
                document_instance_id=doc.id,
                actor=actor,
            )
        doc = generate_document_instance_pdf(document_instance=doc, actor=actor)
    except (
        DocumentPDFGenerationError,
        DocumentRuntimeGenerationError,
        CommercialDocumentContextError,
        ValueError,
        OSError,
        RuntimeError,
    ) as error:
        raise LogisticsServiceError(
            f"Échec d'émission du bon de livraison complémentaire : {error}",
            code=AMENDMENT_LOGISTICS_DELIVERY_NOTE_FAILED,
        ) from error

    if (
        doc.effective_contract_application_id != application.pk
        or not _document_has_stored_pdf(doc)
    ):
        raise LogisticsServiceError(
            "Le bon de livraison complémentaire généré est incomplet, altéré ou mal rattaché.",
            code=AMENDMENT_LOGISTICS_DELIVERY_NOTE_FAILED,
        )
    return doc


@transaction.atomic
def execute_complementary_outbound_for_amendment(
    *,
    scope: str,
    dossier_id,
    application_id,
    actor: object | None,
    scheduled_at=None,
    notes: str = "",
) -> AmendmentLogisticsCorrectionResult:
    """Execute (or idempotently replay) a post-dispatch complementary outbound for an amendment."""
    _require_logistics_actor(actor=actor)
    model, owner_field = _resolve_scope(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    _assert_dossier_open(scope=scope, draft=draft)
    application = _require_effective_amendment_application(
        scope=scope, draft=draft, application_id=application_id
    )

    existing = (
        LogisticsEvent.objects.select_for_update()
        .filter(
            contract_revision_application=application,
            correction_kind=LogisticsAmendmentCorrectionKind.COMPLEMENTARY_OUTBOUND,
        )
        .first()
    )
    if existing is not None:
        return _replayed_outbound_result(event=existing, application=application)

    deltas = compute_post_dispatch_amendment_deltas(scope=scope, draft=draft)
    if not deltas["has_prior_dispatch"]:
        raise LogisticsServiceError(
            "Aucune sortie de stock initiale n'a encore été effectuée pour ce dossier.",
            code=AMENDMENT_LOGISTICS_NO_PRIOR_DISPATCH,
        )
    outbound_lines = deltas["complementary_outbound_lines"]
    if not outbound_lines:
        raise LogisticsServiceError(
            "Aucune sortie complémentaire n'est nécessaire pour cet avenant.",
            code=AMENDMENT_LOGISTICS_NO_COMPLEMENTARY_OUTBOUND,
        )
    _assert_complementary_outbound_commercial_prerequisites(
        scope=scope, draft=draft, application=application
    )

    item_ids = sorted(line["inventory_item_id"] for line in outbound_lines)
    locked_items = {
        item.id: item
        for item in InventoryItem.objects.select_for_update().filter(id__in=item_ids).order_by("id")
    }
    for line in outbound_lines:
        item = locked_items[line["inventory_item_id"]]
        current_stock = get_current_inventory_stock(inventory_item_id=item.id)
        if current_stock < line["quantity"]:
            raise LogisticsServiceError(
                (
                    f"Stock insuffisant pour la sortie complémentaire de {item.name} : "
                    f"{current_stock} disponible(s) pour {line['quantity']} requis."
                ),
                code=AMENDMENT_LOGISTICS_INSUFFICIENT_STOCK,
            )

    effective_at = scheduled_at or timezone.now()
    event_notes = notes.strip() or (
        f"Sortie complémentaire suite à l'avenant signé (révision {application.revision_number})."
    )
    try:
        with transaction.atomic():
            event = LogisticsEvent.objects.create(
                **{owner_field: draft},
                event_type=LogisticsEventType.DELIVERY,
                operation=LogisticsOperationKind.OUTBOUND,
                status=LogisticsEventStatus.COMPLETED,
                scheduled_at=effective_at,
                executed_at=effective_at,
                notes=event_notes,
                contract_revision_application=application,
                correction_kind=LogisticsAmendmentCorrectionKind.COMPLEMENTARY_OUTBOUND,
                created_by=actor,
                updated_by=actor,
            )
    except IntegrityError:
        concurrent_event = LogisticsEvent.objects.get(
            contract_revision_application=application,
            correction_kind=LogisticsAmendmentCorrectionKind.COMPLEMENTARY_OUTBOUND,
        )
        return _replayed_outbound_result(event=concurrent_event, application=application)

    # Freeze the exact delta on the event before rendering the delivery note.
    for line in outbound_lines:
        LogisticsEventItemLine.objects.create(
            logistics_event=event,
            inventory_item=locked_items[line["inventory_item_id"]],
            quantity=line["quantity"],
            notes=event_notes,
            created_by=actor,
            updated_by=actor,
        )

    # Emit complementary delivery note PDF BEFORE creating stock movements;
    # any document/PDF failure rolls back the entire transaction with ZERO stock movements.
    delivery_note = _emit_complementary_delivery_note(
        scope=scope,
        draft=draft,
        application=application,
        event=event,
        actor=actor,
    )
    source_label = f"amendment_complementary_outbound:{application.pk}"
    movements: list[InventoryStockMovement] = []
    for line in outbound_lines:
        item = locked_items[line["inventory_item_id"]]
        try:
            movement = create_inventory_stock_movement(
                actor=actor,
                inventory_item=item,
                **{owner_field: draft},
                document_instance=delivery_note,
                movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
                quantity=line["quantity"],
                source_label=source_label,
                notes=event_notes,
                effective_at=effective_at,
                _reconcile_alerts=False,
            )
        except InventoryStockMovementError as error:
            raise LogisticsServiceError(str(error), code=error.code) from error
        movements.append(movement)

    reconcile_inventory_stock_alerts(item_ids=item_ids)

    record_audit_event_on_commit(
        actor=actor,
        action="logistics.amendment_complementary_outbound_executed",
        target_type="logistics_event",
        target_id=str(event.pk),
        metadata={
            "scope": scope,
            "dossier_id": str(draft.pk),
            "contract_revision_application_id": str(application.pk),
            "revision_number": application.revision_number,
            "delivery_note_document_id": str(delivery_note.pk),
            "line_count": len(outbound_lines),
            "total_quantity": sum(line["quantity"] for line in outbound_lines),
        },
    )
    return AmendmentLogisticsCorrectionResult(
        correction_kind=LogisticsAmendmentCorrectionKind.COMPLEMENTARY_OUTBOUND,
        logistics_event=event,
        stock_movements=tuple(movements),
        return_operation=None,
        delivery_note_document=delivery_note,
        replayed=False,
    )


def _normalize_corrective_return_breakdown(
    *,
    return_lines: list[dict],
    requested_lines: list[dict] | None,
    net_dispatched: dict[UUID, int],
) -> dict[UUID, tuple[int, int, str]]:
    expected_by_item = {line["inventory_item_id"]: line["quantity"] for line in return_lines}
    if not requested_lines or not isinstance(requested_lines, list):
        raise LogisticsServiceError(
            "Le détail explicite des quantités retournées (conforme et casse) est obligatoire "
            "pour valider un retour correctif.",
            code=AMENDMENT_LOGISTICS_RETURN_DETAILS_REQUIRED,
        )

    normalized: dict[UUID, tuple[int, int, str]] = {}
    for entry in requested_lines:
        if not isinstance(entry, dict):
            raise LogisticsServiceError(
                "Chaque ligne du retour correctif doit être un objet structuré.",
                code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
            )
        raw_item_id = entry.get("inventory_item_id")
        try:
            item_id = raw_item_id if isinstance(raw_item_id, UUID) else UUID(str(raw_item_id))
        except (TypeError, ValueError) as error:
            raise LogisticsServiceError(
                "Identifiant d'article invalide dans le détail du retour correctif.",
                code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
            ) from error
        if item_id not in expected_by_item:
            raise LogisticsServiceError(
                "Le détail du retour correctif contient un article non attendu.",
                code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
            )
        if item_id in normalized:
            raise LogisticsServiceError(
                "Un article apparaît en double dans le détail du retour correctif.",
                code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
            )
        if "conforming_quantity" not in entry or "breakage_quantity" not in entry:
            raise LogisticsServiceError(
                "Les champs conforming_quantity et breakage_quantity doivent être explicitement "
                "renseignés pour chaque article.",
                code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
            )
        conforming = entry["conforming_quantity"]
        breakage = entry["breakage_quantity"]
        if (
            isinstance(conforming, bool)
            or isinstance(breakage, bool)
            or not isinstance(conforming, int)
            or not isinstance(breakage, int)
            or conforming < 0
            or breakage < 0
        ):
            raise LogisticsServiceError(
                "Les quantités conformes et de casse doivent être des entiers positifs ou nuls.",
                code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
            )
        expected_qty = expected_by_item[item_id]
        dispatched_qty = net_dispatched.get(item_id, 0)
        if expected_qty > dispatched_qty:
            raise LogisticsServiceError(
                (
                    f"La quantité de retour correctif ({expected_qty}) dépasse le stock "
                    f"effectivement sorti ({dispatched_qty})."
                ),
                code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
            )
        if conforming + breakage != expected_qty:
            raise LogisticsServiceError(
                (
                    f"La somme conforme ({conforming}) + casse ({breakage}) doit égaler "
                    f"la quantité attendue ({expected_qty})."
                ),
                code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
            )
        normalized[item_id] = (conforming, breakage, (entry.get("notes") or "").strip())

    if set(normalized.keys()) != set(expected_by_item.keys()):
        raise LogisticsServiceError(
            "Chaque article en retour correctif doit être détaillé.",
            code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
        )
    return normalized


@transaction.atomic
def execute_corrective_return_for_amendment(
    *,
    scope: str,
    dossier_id,
    application_id,
    actor: object | None,
    scheduled_at=None,
    notes: str = "",
    lines: list[dict] | None = None,
) -> AmendmentLogisticsCorrectionResult:
    """Execute (or idempotently replay) a post-dispatch corrective return for an amendment."""
    _require_logistics_actor(actor=actor)
    model, owner_field = _resolve_scope(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    _assert_dossier_open(scope=scope, draft=draft)
    application = _require_effective_amendment_application(
        scope=scope, draft=draft, application_id=application_id
    )

    existing = (
        LogisticsEvent.objects.select_for_update()
        .filter(
            contract_revision_application=application,
            correction_kind=LogisticsAmendmentCorrectionKind.CORRECTIVE_RETURN,
        )
        .first()
    )
    if existing is not None:
        replayed = _replayed_return_result(event=existing)
        if lines is not None and replayed.return_operation is not None:
            recorded = {
                op_line.inventory_item_id: (
                    op_line.conforming_quantity,
                    op_line.breakage_quantity,
                )
                for op_line in replayed.return_operation.lines.all()
            }
            if not isinstance(lines, list) or len(lines) != len(recorded):
                raise LogisticsServiceError(
                    "Le rejeu du retour correctif ne correspond pas aux quantités enregistrées.",
                    code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
                )
            seen_ids: set[UUID] = set()
            for entry in lines:
                raw_id = entry.get("inventory_item_id") if isinstance(entry, dict) else None
                try:
                    item_id = raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
                except (TypeError, ValueError) as error:
                    raise LogisticsServiceError(
                        "Identifiant d'article invalide lors du rejeu du retour correctif.",
                        code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
                    ) from error
                if item_id in seen_ids:
                    raise LogisticsServiceError(
                        "Un article apparaît en double lors du rejeu du retour correctif.",
                        code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
                    )
                conforming = entry.get("conforming_quantity")
                breakage = entry.get("breakage_quantity")
                if (
                    isinstance(conforming, bool)
                    or isinstance(breakage, bool)
                    or recorded.get(item_id) != (conforming, breakage)
                ):
                    raise LogisticsServiceError(
                        "Le rejeu du retour correctif contredit les quantités déjà validées.",
                        code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
                    )
                seen_ids.add(item_id)
            if seen_ids != set(recorded):
                raise LogisticsServiceError(
                    "Le rejeu du retour correctif ne couvre pas les articles déjà validés.",
                    code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
                )
        return replayed

    deltas = compute_post_dispatch_amendment_deltas(scope=scope, draft=draft)
    if not deltas["has_prior_dispatch"]:
        raise LogisticsServiceError(
            "Aucune sortie de stock initiale n'a encore été effectuée pour ce dossier.",
            code=AMENDMENT_LOGISTICS_NO_PRIOR_DISPATCH,
        )
    return_lines = deltas["corrective_return_lines"]
    if not return_lines:
        raise LogisticsServiceError(
            "Aucun retour correctif n'est nécessaire pour cet avenant.",
            code=AMENDMENT_LOGISTICS_NO_CORRECTIVE_RETURN,
        )

    _, net_dispatched = _physical_dispatch_snapshot(scope=scope, draft=draft)
    breakdown = _normalize_corrective_return_breakdown(
        return_lines=return_lines,
        requested_lines=lines,
        net_dispatched=net_dispatched,
    )

    item_ids = sorted(line["inventory_item_id"] for line in return_lines)
    locked_items = {
        item.id: item
        for item in InventoryItem.objects.select_for_update().filter(id__in=item_ids).order_by("id")
    }

    effective_at = scheduled_at or timezone.now()
    event_notes = notes.strip() or (
        f"Retour correctif suite à l'avenant signé (révision {application.revision_number})."
    )
    try:
        with transaction.atomic():
            event = LogisticsEvent.objects.create(
                **{owner_field: draft},
                event_type=LogisticsEventType.PICKUP,
                operation=LogisticsOperationKind.RETURN,
                status=LogisticsEventStatus.COMPLETED,
                scheduled_at=effective_at,
                executed_at=effective_at,
                notes=event_notes,
                contract_revision_application=application,
                correction_kind=LogisticsAmendmentCorrectionKind.CORRECTIVE_RETURN,
                created_by=actor,
                updated_by=actor,
            )
    except IntegrityError:
        concurrent_event = LogisticsEvent.objects.get(
            contract_revision_application=application,
            correction_kind=LogisticsAmendmentCorrectionKind.CORRECTIVE_RETURN,
        )
        return _replayed_return_result(event=concurrent_event)

    return_operation = InventoryReturnOperation.objects.create(
        **{owner_field: draft},
        logistics_event=event,
        status=InventoryReturnOperationStatus.VALIDATED,
        notes=event_notes,
        idempotency_key=f"sync04-corrective-return:{application.pk}",
        validated_at=effective_at,
        validated_by=actor,
        created_by=actor,
        updated_by=actor,
    )

    movements: list[InventoryStockMovement] = []
    total_conforming = 0
    total_breakage = 0
    for line in return_lines:
        item = locked_items[line["inventory_item_id"]]
        conforming_qty, breakage_qty, line_notes = breakdown[item.id]
        expected_qty = line["quantity"]
        total_conforming += conforming_qty
        total_breakage += breakage_qty

        LogisticsEventItemLine.objects.create(
            logistics_event=event,
            inventory_item=item,
            quantity=expected_qty,
            notes=line_notes or event_notes,
            created_by=actor,
            updated_by=actor,
        )
        if breakage_qty == 0:
            condition = InventoryReturnOperationLineConditionStatus.INTACT
        elif conforming_qty == 0:
            condition = InventoryReturnOperationLineConditionStatus.DAMAGED
        else:
            condition = InventoryReturnOperationLineConditionStatus.MIXED

        op_line = InventoryReturnOperationLine(
            return_operation=return_operation,
            inventory_item=item,
            expected_quantity=expected_qty,
            conforming_quantity=conforming_qty,
            breakage_quantity=breakage_qty,
            returned_quantity=expected_qty,
            damaged_quantity=breakage_qty,
            missing_quantity=0,
            condition_status=condition,
            notes=line_notes or event_notes,
            created_by=actor,
            updated_by=actor,
        )
        try:
            op_line.full_clean()
        except ValidationError as error:
            raise LogisticsServiceError(
                "; ".join(error.messages) or "Ligne de retour correctif invalide.",
                code=AMENDMENT_LOGISTICS_INVALID_RETURN_BREAKDOWN,
            ) from error
        op_line.save()

        # Canonical stock truth: only conforming units re-enter available stock;
        # breakage (casse) stays out of stock without a second outbound movement.
        if conforming_qty > 0:
            try:
                movement = create_inventory_stock_movement(
                    actor=actor,
                    inventory_item=item,
                    **{owner_field: draft},
                    return_operation=return_operation,
                    return_operation_line=op_line,
                    movement_type=InventoryStockMovementType.INBOUND_RETURN,
                    quantity=conforming_qty,
                    source_label=f"amendment_corrective_return:{application.pk}",
                    notes=line_notes or event_notes,
                    effective_at=effective_at,
                    _reconcile_alerts=False,
                )
            except InventoryStockMovementError as error:
                raise LogisticsServiceError(str(error), code=error.code) from error
            movements.append(movement)

    reconcile_inventory_stock_alerts(item_ids=item_ids)

    record_audit_event_on_commit(
        actor=actor,
        action="logistics.amendment_corrective_return_executed",
        target_type="logistics_event",
        target_id=str(event.pk),
        metadata={
            "scope": scope,
            "dossier_id": str(draft.pk),
            "contract_revision_application_id": str(application.pk),
            "revision_number": application.revision_number,
            "return_operation_id": str(return_operation.pk),
            "total_expected": total_conforming + total_breakage,
            "total_conforming": total_conforming,
            "total_breakage": total_breakage,
        },
    )
    return AmendmentLogisticsCorrectionResult(
        correction_kind=LogisticsAmendmentCorrectionKind.CORRECTIVE_RETURN,
        logistics_event=event,
        stock_movements=tuple(movements),
        return_operation=return_operation,
        replayed=False,
    )
