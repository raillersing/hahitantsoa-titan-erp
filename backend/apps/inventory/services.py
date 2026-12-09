from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from apps.audit.services import record_audit_event_on_commit
from apps.documents.authorization import DOCUMENT_BLOCKER_MESSAGES, document_action_blocker
from apps.documents.excess_receivable import build_excess_receivable_invoice_context
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.identity.authorization import require_logistics_operator_actor
from apps.inventory.models import (
    FIXED_INVENTORY_STOCK_MOVEMENT_DIRECTIONS,
    InventoryCautionRefundObligation,
    InventoryDamageLossExcessReceivable,
    InventoryDamageLossExcessReceivableStatus,
    InventoryDamageLossSettlement,
    InventoryDamageLossSettlementExecution,
    InventoryDamageLossSettlementExecutionStatus,
    InventoryDamageLossSettlementLine,
    InventoryDamageLossSettlementLineKind,
    InventoryDamageLossSettlementStatus,
    InventoryItem,
    InventoryReturnOperation,
    InventoryReturnOperationLine,
    InventoryReturnOperationStatus,
    InventoryStockMovement,
    InventoryStockMovementDirection,
    InventoryStockMovementType,
    InventoryStorageLocation,
)
from apps.logistics.models import LogisticsEvent, LogisticsEventStatus, LogisticsOperationKind
from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES, Payment, PaymentKind


class InventoryStockMovementError(ValueError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


LEGACY_UNBOUNDED_STOCK = 2**31 - 1


def get_current_inventory_stock(*, inventory_item_id) -> int:
    """Return current stock while the caller owns the item row lock."""
    from apps.inventory.models import InventoryItem

    item = InventoryItem.objects.select_for_update().get(pk=inventory_item_id)
    movements = list(InventoryStockMovement.objects.filter(inventory_item_id=inventory_item_id))
    initial_movements = [
        movement for movement in movements if movement.source_label == "Initial inventory import"
    ]
    if initial_movements:
        baseline = sum(movement.quantity for movement in initial_movements)
        movements = [movement for movement in movements if movement not in initial_movements]
    else:
        baseline = item.reported_inventory_quantity
        if baseline == 0 and not movements:
            return LEGACY_UNBOUNDED_STOCK
    return max(baseline + sum(movement.signed_quantity for movement in movements), 0)


@transaction.atomic
def issue_delivery_note_stock(
    *, document_instance: DocumentInstance, actor, logistics_event=None
) -> tuple[InventoryStockMovement, ...]:
    """Create the physical outbound movements exactly once for an emitted delivery note."""
    require_logistics_operator_actor(actor=actor)
    from apps.documents.operational_revision import lock_operational_document_revision
    from apps.hahitantsoa.models import HahitantsoaEventDraftLine
    from apps.reservations.models import ReservationDraftLine

    effective = lock_operational_document_revision(document_instance)
    document = DocumentInstance.objects.select_for_update().get(pk=document_instance.pk)
    if document.document_type != "delivery_note":
        raise InventoryStockMovementError(
            "Stock can only be issued from a delivery note.",
            code="stock_issue_requires_delivery_note",
        )

    if document.reservation_draft_id is not None and document.hahitantsoa_event_draft_id is None:
        draft = document.reservation_draft
        required_template = "titan.delivery_note.v1"
    elif document.hahitantsoa_event_draft_id is not None and document.reservation_draft_id is None:
        draft = document.hahitantsoa_event_draft
        required_template = "hahitantsoa.delivery_note.v1"
    else:
        raise InventoryStockMovementError(
            "A delivery note must be linked to one reservation or event.",
            code="stock_issue_source_missing",
        )
    if document.template_key != required_template:
        raise InventoryStockMovementError(
            "Le bon de livraison ne correspond pas au périmètre du dossier.",
            code="stock_issue_document_scope_mismatch",
        )
    if (
        document.status not in (DocumentInstanceStatus.GENERATED, DocumentInstanceStatus.ISSUED)
        or document.pdf_generated_at is None
        or not document.pdf_storage_path
        or not document.pdf_content_checksum
    ):
        raise InventoryStockMovementError(
            "Le bon de livraison doit être émis en PDF avant la sortie de stock.",
            code="stock_issue_requires_issued_delivery_note",
        )
    if draft.is_deleted:
        raise InventoryStockMovementError(
            "Le dossier est supprimé.",
            code="document_requires_confirmed_reservation",
        )
    blocker = document_action_blocker(draft, document.template_key)
    if blocker:
        raise InventoryStockMovementError(DOCUMENT_BLOCKER_MESSAGES[blocker], code=blocker)

    if logistics_event is not None:
        expected_template = (
            "hahitantsoa.delivery_note.v1"
            if logistics_event.hahitantsoa_event_draft_id
            else "titan.delivery_note.v1"
        )
        if document.template_key != expected_template:
            raise InventoryStockMovementError(
                "Le bon de livraison ne correspond pas au périmètre de l'événement.",
                code="stock_issue_document_scope_mismatch",
            )
        if logistics_event.hahitantsoa_event_draft_id:
            if document.hahitantsoa_event_draft_id != logistics_event.hahitantsoa_event_draft_id:
                raise InventoryStockMovementError(
                    "Le bon de livraison ne correspond pas à l'événement Hahitantsoa.",
                    code="stock_issue_source_mismatch",
                )
        elif document.reservation_draft_id != logistics_event.reservation_draft_id:
            raise InventoryStockMovementError(
                "Le bon de livraison ne correspond pas à l'événement logistique.",
                code="stock_issue_source_mismatch",
            )
    if effective is not None and document.effective_contract_application_id != effective.pk:
        previous = tuple(
            InventoryStockMovement.objects.filter(
                document_instance=document,
                movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
            ).order_by("created_at", "id")
        )
        if previous:
            return previous
        raise InventoryStockMovementError(
            "Le bon de livraison appartient à une ancienne version contractuelle.",
            code="stale_operational_document_revision",
        )

    if logistics_event is not None:
        lines = tuple(
            logistics_event.item_lines.select_related("inventory_item").order_by("created_at", "id")
        )
    elif document.reservation_draft_id is not None:
        lines = tuple(
            ReservationDraftLine.objects.filter(
                reservation_draft_id=document.reservation_draft_id,
                is_deleted=False,
            )
            .select_related("inventory_item")
            .order_by("created_at", "id")
        )
    elif document.hahitantsoa_event_draft_id is not None:
        lines = tuple(
            HahitantsoaEventDraftLine.objects.filter(
                event_draft_id=document.hahitantsoa_event_draft_id,
                is_deleted=False,
            )
            .select_related("inventory_item")
            .order_by("created_at", "id")
        )
    else:
        raise InventoryStockMovementError(
            "A delivery note must be linked to a reservation or event.",
            code="stock_issue_source_missing",
        )

    item_ids = sorted({line.inventory_item_id for line in lines})
    locked_items = {
        item.id: item
        for item in InventoryItem.objects.select_for_update().filter(id__in=item_ids).order_by("id")
    }
    movements: list[InventoryStockMovement] = []
    for line in lines:
        item = locked_items[line.inventory_item_id]
        existing = InventoryStockMovement.objects.filter(
            document_instance=document,
            inventory_item=item,
            movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
        ).first()
        if existing is not None:
            if existing.quantity != line.quantity:
                raise InventoryStockMovementError(
                    "The issued quantity no longer matches the delivery note.",
                    code="stock_issue_conflict",
                )
            movements.append(existing)
            continue

        current_stock = get_current_inventory_stock(inventory_item_id=item.id)
        if current_stock < line.quantity:
            raise InventoryStockMovementError(
                f"Stock insuffisant pour {item.name}: {current_stock} disponible(s).",
                code="insufficient_stock_for_dispatch",
            )
        movements.append(
            create_inventory_stock_movement(
                actor=actor,
                inventory_item=item,
                reservation_draft=document.reservation_draft,
                hahitantsoa_event_draft=document.hahitantsoa_event_draft,
                document_instance=document,
                movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
                quantity=line.quantity,
                source_label=f"document_instance:{document.id}",
                notes=line.notes or "Sortie de stock liée au bon de livraison.",
                effective_at=timezone.now(),
                _reconcile_alerts=False,
            )
        )
    from apps.inventory.stock_alerts import reconcile_inventory_stock_alerts

    reconcile_inventory_stock_alerts(item_ids=item_ids)
    return tuple(movements)


@transaction.atomic
def create_inventory_storage_location(*, name: str, actor) -> InventoryStorageLocation:
    location = InventoryStorageLocation.objects.create(
        name=name.strip(), created_by=actor, updated_by=actor
    )
    record_audit_event_on_commit(
        actor=actor,
        action="inventory.storage_location_created",
        target_type="inventory_storage_location",
        target_id=str(location.id),
        metadata={"name": location.name},
    )
    return location


INVALID_INVENTORY_STOCK_MOVEMENT_DIRECTION = "invalid_inventory_stock_movement_direction"
INVALID_INVENTORY_STOCK_MOVEMENT = "invalid_inventory_stock_movement"
INVALID_RETURN_OPERATION_STATE = "invalid_return_operation_state"
INVALID_RETURN_OPERATION = "invalid_return_operation"
RETURN_OPERATION_SCOPE_MISMATCH = "return_operation_scope_mismatch"
RETURN_OPERATION_QUANTITY_EXCEEDED = "return_operation_quantity_exceeded"
INVALID_DAMAGE_LOSS_SETTLEMENT_STATE = "invalid_damage_loss_settlement_state"
INVALID_DAMAGE_LOSS_SETTLEMENT = "invalid_damage_loss_settlement"
INVALID_DAMAGE_LOSS_SETTLEMENT_RETURN_OPERATION_STATE = (
    "invalid_damage_loss_settlement_return_operation_state"
)
INVALID_DAMAGE_LOSS_SETTLEMENT_CLASSIFICATION = "invalid_damage_loss_settlement_classification"
DAMAGE_LOSS_SETTLEMENT_ALREADY_EXISTS = "damage_loss_settlement_already_exists"
INVALID_DAMAGE_LOSS_SETTLEMENT_EXECUTION = "invalid_damage_loss_settlement_execution"
INVALID_DAMAGE_LOSS_SETTLEMENT_EXECUTION_STATE = "invalid_damage_loss_settlement_execution_state"
INVALID_DAMAGE_LOSS_SETTLEMENT_EXECUTION_SETTLEMENT_STATE = (
    "invalid_damage_loss_settlement_execution_settlement_state"
)


@dataclass(frozen=True)
class ReturnOperationValidationResult:
    return_operation: InventoryReturnOperation
    stock_movements: tuple[InventoryStockMovement, ...]


@dataclass(frozen=True)
class DamageLossSettlementValidationResult:
    settlement: InventoryDamageLossSettlement


@dataclass(frozen=True)
class DamageLossSettlementExecutionResult:
    execution: InventoryDamageLossSettlementExecution
    refund_obligation: InventoryCautionRefundObligation | None
    excess_receivable: InventoryDamageLossExcessReceivable | None


@dataclass(frozen=True)
class DamageLossClassificationLineProposal:
    return_operation_line_id: str
    inventory_item_id: str
    inventory_item_name: str
    settlement_line_kind: str
    quantity: int
    notes: str


@dataclass(frozen=True)
class DamageLossClassificationResult:
    return_operation_id: str
    proposals: tuple[DamageLossClassificationLineProposal, ...]
    intact_summary: tuple[dict, ...]


def propose_damage_loss_classification_lines(
    *,
    return_operation: InventoryReturnOperation,
) -> DamageLossClassificationResult:
    lines = list(
        return_operation.lines.select_related("inventory_item").order_by("created_at", "id")
    )
    proposals: list[DamageLossClassificationLineProposal] = []
    intact_summary: list[dict] = []

    for line in lines:
        item = line.inventory_item
        if line.effective_conforming_quantity > 0:
            intact_summary.append(
                {
                    "return_operation_line_id": str(line.id),
                    "inventory_item_id": str(item.id),
                    "inventory_item_name": item.name,
                    "intact_quantity": line.intact_quantity,
                }
            )
        if line.effective_breakage_quantity > 0:
            proposals.append(
                DamageLossClassificationLineProposal(
                    return_operation_line_id=str(line.id),
                    inventory_item_id=str(item.id),
                    inventory_item_name=item.name,
                    settlement_line_kind="damage",
                    quantity=line.effective_breakage_quantity,
                    notes=line.notes or "",
                )
            )

    return DamageLossClassificationResult(
        return_operation_id=str(return_operation.id),
        proposals=tuple(proposals),
        intact_summary=tuple(intact_summary),
    )


def active_inventory_stock_movements():
    return InventoryStockMovement.objects.select_related(
        "inventory_item",
        "reservation_draft",
        "hahitantsoa_event_draft",
        "document_instance",
        "validated_by",
        "created_by",
        "updated_by",
    ).order_by("-effective_at", "-created_at", "id")


def active_inventory_return_operations():
    return (
        InventoryReturnOperation.objects.select_related(
            "reservation_draft",
            "hahitantsoa_event_draft",
            "logistics_event",
            "document_instance",
            "validated_by",
            "created_by",
            "updated_by",
        )
        .prefetch_related("lines", "lines__inventory_item")
        .order_by("-created_at", "id")
    )


def active_inventory_damage_loss_settlements():
    return (
        InventoryDamageLossSettlement.objects.select_related(
            "return_operation",
            "return_operation__reservation_draft",
            "return_operation__hahitantsoa_event_draft",
            "document_instance",
            "validated_by",
            "created_by",
            "updated_by",
        )
        .prefetch_related("lines", "lines__return_operation_line")
        .order_by("-created_at", "id")
    )


def active_inventory_damage_loss_settlement_executions():
    return (
        InventoryDamageLossSettlementExecution.objects.select_related(
            "settlement",
            "settlement__return_operation",
            "executed_by",
            "created_by",
            "updated_by",
        )
        .select_related("refund_obligation", "excess_receivable")
        .prefetch_related("refund_obligation__refund_payments")
        .order_by("-created_at", "id")
    )


def resolve_inventory_stock_movement_direction(
    *,
    movement_type: str,
    direction: str | None,
) -> str:
    movement_type_value = InventoryStockMovementType(movement_type)
    expected_direction = FIXED_INVENTORY_STOCK_MOVEMENT_DIRECTIONS.get(movement_type_value)
    if expected_direction is not None:
        if direction is not None and direction != expected_direction:
            raise InventoryStockMovementError(
                (
                    f"Movement type '{movement_type}' requires direction "
                    f"'{expected_direction.value}'."
                ),
                code=INVALID_INVENTORY_STOCK_MOVEMENT_DIRECTION,
            )
        return expected_direction

    if direction is None:
        raise InventoryStockMovementError(
            "Movement type 'other' requires an explicit direction.",
            code=INVALID_INVENTORY_STOCK_MOVEMENT_DIRECTION,
        )

    return InventoryStockMovementDirection(direction)


@transaction.atomic
def create_inventory_stock_movement(
    *,
    inventory_item: InventoryItem,
    storage_location: InventoryStorageLocation | None = None,
    movement_type: str,
    direction: str | None = None,
    quantity: int,
    actor: object | None = None,
    reservation_draft=None,
    hahitantsoa_event_draft=None,
    document_instance=None,
    return_operation=None,
    return_operation_line=None,
    source_label: str = "",
    notes: str = "",
    effective_at=None,
    _reconcile_alerts=True,
    expected_current_stock=None,
) -> InventoryStockMovement:
    inventory_item = InventoryItem.objects.select_for_update().get(pk=inventory_item.pk)
    if expected_current_stock is not None:
        from apps.inventory.stock_selectors import inventory_stock_summaries

        if (
            isinstance(expected_current_stock, bool)
            or not isinstance(expected_current_stock, int)
            or expected_current_stock < 0
        ):
            raise InventoryStockMovementError(
                "Expected stock must be a non-negative integer.", code="invalid_expected_stock"
            )
        current = inventory_stock_summaries([inventory_item])[inventory_item.pk]["current_stock"]
        if current != expected_current_stock:
            raise InventoryStockMovementError(
                "Le stock a changé depuis l'ouverture de l'écran. Actualisez avant d'ajuster.",
                code="inventory_stock_conflict",
            )
        if movement_type == InventoryStockMovementType.ADJUSTMENT_OUT and quantity > current:
            raise InventoryStockMovementError(
                "La sortie dépasse le stock actuel.", code="insufficient_stock_for_adjustment"
            )
    actor_id = getattr(actor, "pk", None)
    resolved_direction = resolve_inventory_stock_movement_direction(
        movement_type=movement_type,
        direction=direction,
    )
    movement = InventoryStockMovement(
        inventory_item=inventory_item,
        storage_location=storage_location,
        reservation_draft=reservation_draft,
        hahitantsoa_event_draft=hahitantsoa_event_draft,
        document_instance=document_instance,
        return_operation=return_operation,
        return_operation_line=return_operation_line,
        movement_type=movement_type,
        direction=resolved_direction,
        quantity=quantity,
        source_label=source_label,
        notes=notes,
        effective_at=effective_at or timezone.now(),
        validated_at=timezone.now(),
        validated_by_id=actor_id,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    try:
        movement.full_clean()
    except ValidationError as error:
        first_field_errors = next(iter(error.message_dict.values()), error.messages)
        message = first_field_errors[0] if first_field_errors else "Invalid stock movement."
        raise InventoryStockMovementError(
            message,
            code=INVALID_INVENTORY_STOCK_MOVEMENT,
        ) from error
    movement.save()
    record_audit_event_on_commit(
        actor=actor,
        action="inventory.stock_movement_created",
        target_type="inventory_stock_movement",
        target_id=str(movement.id),
        metadata={
            "inventory_item_id": str(movement.inventory_item_id),
            "movement_type": movement.movement_type,
            "direction": movement.direction,
            "quantity": movement.quantity,
            "signed_quantity": movement.signed_quantity,
            "reservation_draft_id": (
                str(movement.reservation_draft_id) if movement.reservation_draft_id else None
            ),
            "hahitantsoa_event_draft_id": (
                str(movement.hahitantsoa_event_draft_id)
                if movement.hahitantsoa_event_draft_id
                else None
            ),
            "document_instance_id": (
                str(movement.document_instance_id) if movement.document_instance_id else None
            ),
            "return_operation_id": (
                str(movement.return_operation_id) if movement.return_operation_id else None
            ),
            "return_operation_line_id": (
                str(movement.return_operation_line_id)
                if movement.return_operation_line_id
                else None
            ),
        },
    )
    from apps.inventory.stock_alerts import reconcile_inventory_stock_alerts

    if _reconcile_alerts:
        reconcile_inventory_stock_alerts(item_ids=[inventory_item.pk])
    return movement


def _coerce_decimal_amount(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def calculate_caution_available_for_return_operation(
    return_operation: InventoryReturnOperation,
    exclude_settlement: InventoryDamageLossSettlement | None = None,
) -> Decimal:
    if return_operation.reservation_draft_id is not None:
        filters = {"reservation_draft_id": return_operation.reservation_draft_id}
        settlement_filters = {
            "return_operation__reservation_draft_id": return_operation.reservation_draft_id
        }
    elif return_operation.hahitantsoa_event_draft_id is not None:
        event_id = return_operation.hahitantsoa_event_draft_id
        filters = {"hahitantsoa_event_draft_id": event_id}
        settlement_filters = {"return_operation__hahitantsoa_event_draft_id": event_id}
    else:
        return Decimal("0.00")

    aggregate = Payment.objects.filter(
        payment_kind=PaymentKind.CAUTION,
        payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES,
        **filters,
    ).aggregate(total=Sum("amount"))
    total_caution = aggregate["total"] or Decimal("0.00")

    prior_settlements = InventoryDamageLossSettlement.objects.filter(
        settlement_status=InventoryDamageLossSettlementStatus.VALIDATED,
        **settlement_filters,
    )
    if exclude_settlement is not None:
        prior_settlements = prior_settlements.exclude(pk=exclude_settlement.pk)

    consumed_caution = sum(
        (s.caution_applied + s.refund_due for s in prior_settlements),
        Decimal("0.00"),
    )
    return max(total_caution - consumed_caution, Decimal("0.00"))


def _validate_damage_loss_settlement_classification(
    *,
    return_operation: InventoryReturnOperation,
    return_lines: list[InventoryReturnOperationLine],
    line_data: list[dict] | tuple[dict, ...] | None = None,
    settlement_lines: list[InventoryDamageLossSettlementLine] | None = None,
) -> None:
    """Ensure a settlement is an exact financial classification of recorded casse.

    The return inspection is the only source of truth for casse quantities.  A
    settlement may set the monetary amount, but it must not add, remove, or
    reclassify physical quantities.
    """
    expected_by_line_id = {
        line.id: line.casse_quantity for line in return_lines if line.casse_quantity > 0
    }
    supplied_by_line_id: dict[object, tuple[int, str, str]] = {}

    if settlement_lines is not None:
        candidates = (
            {
                "return_operation_line": line.return_operation_line,
                "quantity": line.quantity,
                "settlement_line_kind": line.settlement_line_kind,
                "manual_label": line.manual_label,
            }
            for line in settlement_lines
        )
    else:
        candidates = line_data or ()

    for candidate in candidates:
        return_line = candidate.get("return_operation_line")
        if return_line is None:
            raise InventoryStockMovementError(
                "Chaque ligne de règlement doit provenir d'une casse constatée au retour.",
                code=INVALID_DAMAGE_LOSS_SETTLEMENT_CLASSIFICATION,
            )
        if return_line.return_operation_id != return_operation.id:
            raise InventoryStockMovementError(
                "Une ligne de règlement doit appartenir au même retour.",
                code=INVALID_DAMAGE_LOSS_SETTLEMENT_CLASSIFICATION,
            )
        if candidate.get("settlement_line_kind") not in {
            InventoryDamageLossSettlementLineKind.DAMAGE,
            InventoryDamageLossSettlementLineKind.LOSS,
        }:
            raise InventoryStockMovementError(
                "Les lignes de règlement doivent être classées comme casse.",
                code=INVALID_DAMAGE_LOSS_SETTLEMENT_CLASSIFICATION,
            )
        if return_line.id in supplied_by_line_id:
            raise InventoryStockMovementError(
                "Une casse de retour ne peut être réglée qu'une seule fois.",
                code=INVALID_DAMAGE_LOSS_SETTLEMENT_CLASSIFICATION,
            )
        supplied_by_line_id[return_line.id] = (
            candidate.get("quantity"),
            candidate.get("settlement_line_kind"),
            candidate.get("manual_label", ""),
        )

    if set(supplied_by_line_id) != set(expected_by_line_id):
        raise InventoryStockMovementError(
            "Le règlement doit reprendre exactement toutes les casses du retour.",
            code=INVALID_DAMAGE_LOSS_SETTLEMENT_CLASSIFICATION,
        )

    for return_line_id, expected_quantity in expected_by_line_id.items():
        supplied_quantity, _, _ = supplied_by_line_id[return_line_id]
        if supplied_quantity != expected_quantity:
            raise InventoryStockMovementError(
                "La quantité réglée doit correspondre exactement à la casse constatée.",
                code=INVALID_DAMAGE_LOSS_SETTLEMENT_CLASSIFICATION,
            )


@transaction.atomic
def create_inventory_damage_loss_settlement(
    *,
    return_operation: InventoryReturnOperation,
    lines: list[dict] | tuple[dict, ...],
    actor: object | None = None,
    document_instance=None,
    notes: str = "",
) -> InventoryDamageLossSettlement:
    actor_id = getattr(actor, "pk", None)
    # Lock the return row itself.  Do not join optional Titan/Hahitantsoa
    # dossier relations here: PostgreSQL cannot lock the nullable side of an
    # outer join, and the returned row is the only shared write boundary.
    locked_return_operation = InventoryReturnOperation.objects.select_for_update().get(
        pk=return_operation.pk
    )
    locked_return_lines = list(
        InventoryReturnOperationLine.objects.select_for_update()
        .select_related("inventory_item")
        .filter(return_operation=locked_return_operation)
        .order_by("created_at", "id")
    )
    if locked_return_operation.status != InventoryReturnOperationStatus.VALIDATED:
        raise InventoryStockMovementError(
            "Damage/loss settlement requires a validated return operation.",
            code=INVALID_DAMAGE_LOSS_SETTLEMENT_RETURN_OPERATION_STATE,
        )

    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(
        locked_return_operation.reservation_draft_id
    ) or is_hahitantsoa_event_closed(locked_return_operation.hahitantsoa_event_draft_id):
        raise InventoryStockMovementError(
            "Ce dossier est clôturé. Aucun règlement n'est autorisé post-clôture.",
            code="dossier_already_closed",
        )
    if (
        InventoryDamageLossSettlement.objects.select_for_update()
        .filter(return_operation=locked_return_operation)
        .exists()
    ):
        raise InventoryStockMovementError(
            "A damage/loss settlement already exists for this return operation.",
            code=DAMAGE_LOSS_SETTLEMENT_ALREADY_EXISTS,
        )
    _validate_damage_loss_settlement_classification(
        return_operation=locked_return_operation,
        return_lines=locked_return_lines,
        line_data=lines,
    )
    settlement = InventoryDamageLossSettlement(
        return_operation=locked_return_operation,
        document_instance=document_instance,
        notes=notes,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    try:
        settlement.full_clean()
        settlement.save()
        line_models = []
        for line_data in lines:
            line = InventoryDamageLossSettlementLine(
                settlement=settlement,
                created_by_id=actor_id,
                updated_by_id=actor_id,
                **line_data,
            )
            line.full_clean()
            line_models.append(line)
    except ValidationError as error:
        first_field_errors = next(iter(error.message_dict.values()), error.messages)
        message = first_field_errors[0] if first_field_errors else "Invalid damage/loss settlement."
        raise InventoryStockMovementError(
            message,
            code=(
                INVALID_DAMAGE_LOSS_SETTLEMENT_RETURN_OPERATION_STATE
                if "return_operation" in error.message_dict
                else INVALID_DAMAGE_LOSS_SETTLEMENT
            ),
        ) from error

    InventoryDamageLossSettlementLine.objects.bulk_create(line_models)
    record_audit_event_on_commit(
        actor=actor,
        action="inventory.damage_loss_settlement_created",
        target_type="inventory_damage_loss_settlement",
        target_id=str(settlement.id),
        metadata={
            "return_operation_id": str(settlement.return_operation_id),
            "reservation_draft_id": (
                str(settlement.return_operation.reservation_draft_id)
                if settlement.return_operation.reservation_draft_id
                else None
            ),
            "line_count": len(line_models),
        },
    )
    return settlement


@transaction.atomic
def create_inventory_damage_loss_settlement_execution(
    *,
    settlement: InventoryDamageLossSettlement,
    actor: object | None = None,
    notes: str = "",
) -> InventoryDamageLossSettlementExecution:
    actor_id = getattr(actor, "pk", None)
    locked_settlement = InventoryDamageLossSettlement.objects.select_for_update().get(
        pk=settlement.pk
    )

    return_op = locked_settlement.return_operation
    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(return_op.reservation_draft_id) or is_hahitantsoa_event_closed(
        return_op.hahitantsoa_event_draft_id
    ):
        raise InventoryStockMovementError(
            "Ce dossier est clôturé. Aucune exécution n'est autorisée post-clôture.",
            code="dossier_already_closed",
        )

    existing_execution = InventoryDamageLossSettlementExecution.objects.filter(
        settlement=locked_settlement
    ).first()
    if existing_execution is not None:
        return existing_execution
    execution = InventoryDamageLossSettlementExecution(
        settlement=locked_settlement,
        notes=notes,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    try:
        execution.full_clean()
        execution.save()
    except ValidationError as error:
        first_field_errors = next(iter(error.message_dict.values()), error.messages)
        message = (
            first_field_errors[0]
            if first_field_errors
            else "Invalid damage/loss settlement execution."
        )
        raise InventoryStockMovementError(
            message,
            code=(
                INVALID_DAMAGE_LOSS_SETTLEMENT_EXECUTION_SETTLEMENT_STATE
                if "settlement" in error.message_dict
                else INVALID_DAMAGE_LOSS_SETTLEMENT_EXECUTION
            ),
        ) from error

    record_audit_event_on_commit(
        actor=actor,
        action="inventory.damage_loss_settlement_execution_created",
        target_type="inventory_damage_loss_settlement_execution",
        target_id=str(execution.id),
        metadata={
            "settlement_id": str(execution.settlement_id),
            "return_operation_id": str(execution.settlement.return_operation_id),
        },
    )
    return execution


@transaction.atomic
def create_inventory_return_operation(
    *,
    actor: object | None = None,
    reservation_draft=None,
    hahitantsoa_event_draft=None,
    logistics_event=None,
    document_instance=None,
    notes: str = "",
    idempotency_key: str = "",
    lines: list[dict] | tuple[dict, ...],
) -> InventoryReturnOperation:
    actor_id = getattr(actor, "pk", None)

    if reservation_draft is not None and hahitantsoa_event_draft is not None:
        raise InventoryStockMovementError(
            "Un retour ne peut concerner qu'un dossier Titan ou un événement Hahitantsoa.",
            code=INVALID_RETURN_OPERATION,
        )
    if reservation_draft is None and hahitantsoa_event_draft is None:
        raise InventoryStockMovementError(
            "Un retour doit être rattaché à une réservation Titan ou un événement Hahitantsoa.",
            code=INVALID_RETURN_OPERATION,
        )

    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if reservation_draft is not None and is_reservation_closed(reservation_draft):
        raise InventoryStockMovementError(
            "Ce dossier est clôturé. Aucun retour n'est autorisé post-clôture.",
            code="dossier_already_closed",
        )
    if hahitantsoa_event_draft is not None and is_hahitantsoa_event_closed(hahitantsoa_event_draft):
        raise InventoryStockMovementError(
            "Cet événement est clôturé. Aucun retour n'est autorisé post-clôture.",
            code="dossier_already_closed",
        )

    if idempotency_key:
        existing = (
            InventoryReturnOperation.objects.select_for_update()
            .filter(
                idempotency_key=idempotency_key,
                reservation_draft=reservation_draft,
                hahitantsoa_event_draft=hahitantsoa_event_draft,
            )
            .first()
        )
        if existing is not None:
            return existing

    return_operation = InventoryReturnOperation(
        reservation_draft=reservation_draft,
        hahitantsoa_event_draft=hahitantsoa_event_draft,
        logistics_event=logistics_event,
        document_instance=document_instance,
        notes=notes,
        idempotency_key=idempotency_key,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    try:
        try:
            return_operation.full_clean()
        except ValidationError:
            if idempotency_key:
                existing = (
                    InventoryReturnOperation.objects.select_for_update()
                    .filter(
                        idempotency_key=idempotency_key,
                        reservation_draft=reservation_draft,
                        hahitantsoa_event_draft=hahitantsoa_event_draft,
                    )
                    .first()
                )
                if existing is not None:
                    return existing
            raise
        try:
            with transaction.atomic():
                return_operation.save()
        except IntegrityError:
            if idempotency_key:
                existing = (
                    InventoryReturnOperation.objects.select_for_update()
                    .filter(
                        idempotency_key=idempotency_key,
                        reservation_draft=reservation_draft,
                        hahitantsoa_event_draft=hahitantsoa_event_draft,
                    )
                    .first()
                )
                if existing is not None:
                    return existing
            raise
        line_models = []
        inventory_item_ids: set[object] = set()
        for raw_line_data in lines:
            line_data = dict(raw_line_data)
            inventory_item = line_data.get("inventory_item")
            inventory_item_id = (
                inventory_item.pk
                if inventory_item is not None
                else line_data.get("inventory_item_id")
            )
            if inventory_item_id is None:
                raise InventoryStockMovementError(
                    "Chaque ligne de retour doit désigner un article.",
                    code=INVALID_RETURN_OPERATION,
                )
            if (
                inventory_item is not None
                and line_data.get("inventory_item_id") is not None
                and line_data["inventory_item_id"] != inventory_item_id
            ):
                raise InventoryStockMovementError(
                    "L'article du retour est incohérent.",
                    code=INVALID_RETURN_OPERATION,
                )
            if inventory_item_id in inventory_item_ids:
                raise InventoryStockMovementError(
                    "Un article ne peut apparaître qu'une fois dans un retour.",
                    code=INVALID_RETURN_OPERATION,
                )
            inventory_item_ids.add(inventory_item_id)
            if "conforming_quantity" not in line_data and "breakage_quantity" not in line_data:
                returned_quantity = line_data.get("returned_quantity", 0)
                damaged_quantity = line_data.get("damaged_quantity", 0)
                missing_quantity = line_data.get("missing_quantity", 0)
                line_data["conforming_quantity"] = returned_quantity - damaged_quantity
                line_data["breakage_quantity"] = damaged_quantity + missing_quantity
            line_data["returned_quantity"] = (
                line_data["conforming_quantity"] + line_data["breakage_quantity"]
            )
            line_data["damaged_quantity"] = line_data["breakage_quantity"]
            line_data["missing_quantity"] = 0
            line = InventoryReturnOperationLine(
                return_operation=return_operation,
                created_by_id=actor_id,
                updated_by_id=actor_id,
                **line_data,
            )
            line.full_clean()
            line_models.append(line)
    except ValidationError as error:
        first_field_errors = next(iter(error.message_dict.values()), error.messages)
        message = first_field_errors[0] if first_field_errors else "Invalid return operation."
        raise InventoryStockMovementError(
            message,
            code=INVALID_RETURN_OPERATION,
        ) from error

    for line in line_models:
        line.return_operation = return_operation
    InventoryReturnOperationLine.objects.bulk_create(line_models)

    record_audit_event_on_commit(
        actor=actor,
        action="inventory.return_operation_created",
        target_type="inventory_return_operation",
        target_id=str(return_operation.id),
        metadata={
            "reservation_draft_id": (
                str(return_operation.reservation_draft_id)
                if return_operation.reservation_draft_id
                else None
            ),
            "hahitantsoa_event_draft_id": (
                str(return_operation.hahitantsoa_event_draft_id)
                if return_operation.hahitantsoa_event_draft_id
                else None
            ),
            "logistics_event_id": (
                str(return_operation.logistics_event_id)
                if return_operation.logistics_event_id
                else None
            ),
            "document_instance_id": (
                str(return_operation.document_instance_id)
                if return_operation.document_instance_id
                else None
            ),
            "line_count": len(line_models),
        },
    )
    return return_operation


def _validate_return_operation_delivery_scope(
    *,
    return_operation: InventoryReturnOperation,
    lines: list[InventoryReturnOperationLine],
) -> None:
    """Validate linked returns against the emitted delivery and prior returns."""
    document = return_operation.document_instance
    event = return_operation.logistics_event

    if (
        return_operation.reservation_draft_id is None
        and return_operation.hahitantsoa_event_draft_id is None
    ):
        raise InventoryStockMovementError(
            "Un retour doit être rattaché à une réservation ou un événement.",
            code=RETURN_OPERATION_SCOPE_MISMATCH,
        )

    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if return_operation.reservation_draft_id and is_reservation_closed(
        return_operation.reservation_draft_id
    ):
        raise InventoryStockMovementError(
            "Ce dossier est clôturé. Aucune validation de retour n'est autorisée post-clôture.",
            code="dossier_already_closed",
        )
    if return_operation.hahitantsoa_event_draft_id and is_hahitantsoa_event_closed(
        return_operation.hahitantsoa_event_draft_id
    ):
        raise InventoryStockMovementError(
            "Cet événement est clôturé. Aucune validation de retour n'est autorisée post-clôture.",
            code="dossier_already_closed",
        )

    # Always lock the owning dossier first so concurrent corrective returns and
    # delivery-note-scoped final returns serialize in deterministic lock order.
    if return_operation.reservation_draft_id is not None:
        from apps.reservations.models import ReservationDraft

        ReservationDraft.objects.select_for_update().get(pk=return_operation.reservation_draft_id)
        dossier_return_filter = {
            "return_operation__reservation_draft": return_operation.reservation_draft
        }
    else:
        from apps.hahitantsoa.models import HahitantsoaEventDraft

        HahitantsoaEventDraft.objects.select_for_update().get(
            pk=return_operation.hahitantsoa_event_draft_id
        )
        dossier_return_filter = {
            "return_operation__hahitantsoa_event_draft": return_operation.hahitantsoa_event_draft
        }

    if document is not None:
        document = DocumentInstance.objects.select_for_update().get(pk=document.pk)
        if document.document_type != "delivery_note" or document.status not in {
            DocumentInstanceStatus.GENERATED,
            DocumentInstanceStatus.ISSUED,
        }:
            raise InventoryStockMovementError(
                "Un retour doit être rattaché à un bon de livraison.",
                code=RETURN_OPERATION_SCOPE_MISMATCH,
            )
        if (
            return_operation.reservation_draft_id != document.reservation_draft_id
            or return_operation.hahitantsoa_event_draft_id != document.hahitantsoa_event_draft_id
        ):
            raise InventoryStockMovementError(
                "Le retour et le bon de livraison ne concernent pas le même dossier.",
                code=RETURN_OPERATION_SCOPE_MISMATCH,
            )
        outbound_movements = InventoryStockMovement.objects.filter(
            document_instance=document,
            movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
        )
    elif return_operation.reservation_draft_id is not None:
        outbound_movements = InventoryStockMovement.objects.filter(
            reservation_draft=return_operation.reservation_draft,
            movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
        )
    else:
        outbound_movements = InventoryStockMovement.objects.filter(
            hahitantsoa_event_draft=return_operation.hahitantsoa_event_draft,
            movement_type=InventoryStockMovementType.OUTBOUND_DELIVERY,
        )

    if event is not None:
        if (
            event.operation != LogisticsOperationKind.RETURN
            or event.status != LogisticsEventStatus.COMPLETED
        ):
            raise InventoryStockMovementError(
                "L'événement de retour doit être terminé avant la validation du retour.",
                code=RETURN_OPERATION_SCOPE_MISMATCH,
            )
        if (
            event.reservation_draft_id != return_operation.reservation_draft_id
            or event.hahitantsoa_event_draft_id != return_operation.hahitantsoa_event_draft_id
        ):
            raise InventoryStockMovementError(
                "L'événement de retour et le dossier ne correspondent pas.",
                code=RETURN_OPERATION_SCOPE_MISMATCH,
            )
        if document is not None and (
            event.reservation_draft_id != document.reservation_draft_id
            or event.hahitantsoa_event_draft_id != document.hahitantsoa_event_draft_id
        ):
            raise InventoryStockMovementError(
                "L'événement et le bon de livraison ne correspondent pas.",
                code=RETURN_OPERATION_SCOPE_MISMATCH,
            )

    outbound_by_item = {
        item_id: quantity
        for item_id, quantity in outbound_movements.values("inventory_item_id")
        .annotate(quantity=Sum("quantity"))
        .values_list("inventory_item_id", "quantity")
    }
    if not outbound_by_item:
        raise InventoryStockMovementError(
            "Aucune sortie préalable enregistrée pour ce dossier.",
            code=RETURN_OPERATION_SCOPE_MISMATCH,
        )
    prior_returns = (
        InventoryReturnOperationLine.objects.select_for_update()
        .filter(
            return_operation__status=InventoryReturnOperationStatus.VALIDATED,
            inventory_item_id__in=outbound_by_item,
        )
        .exclude(return_operation=return_operation)
    )
    if document is not None:
        scoped_prior_returns = prior_returns.filter(return_operation__document_instance=document)
    else:
        scoped_prior_returns = prior_returns.filter(**dossier_return_filter)
    locked_prior_lines = list(scoped_prior_returns)
    corrective_return_op_ids = (
        set(
            InventoryReturnOperation.objects.filter(
                pk__in={line.return_operation_id for line in locked_prior_lines},
                logistics_event__correction_kind="corrective_return",
            ).values_list("pk", flat=True)
        )
        if locked_prior_lines
        else set()
    )
    if any(line.return_operation_id not in corrective_return_op_ids for line in locked_prior_lines):
        raise InventoryStockMovementError(
            "Un retour complet a déjà été validé pour cette sortie.",
            code=RETURN_OPERATION_QUANTITY_EXCEEDED,
        )

    # Always account for dossier-level validated SYNC-04 corrective returns (whose
    # document_instance is None) even when validating a delivery-note-scoped final return,
    # preventing phantom stock creation / double reintegration (F04).
    dossier_corrective_op_ids = set(
        InventoryReturnOperation.objects.filter(
            status=InventoryReturnOperationStatus.VALIDATED,
            logistics_event__correction_kind="corrective_return",
            **(
                {"reservation_draft": return_operation.reservation_draft}
                if return_operation.reservation_draft_id
                else {"hahitantsoa_event_draft": return_operation.hahitantsoa_event_draft}
            ),
        )
        .exclude(pk=return_operation.pk)
        .values_list("pk", flat=True)
    )
    corrective_lines = (
        list(
            InventoryReturnOperationLine.objects.select_for_update().filter(
                return_operation_id__in=dossier_corrective_op_ids,
                inventory_item_id__in=outbound_by_item,
            )
        )
        if dossier_corrective_op_ids
        else []
    )

    remaining_outbound_by_item = dict(outbound_by_item)
    for corrective_line in corrective_lines:
        item_id = corrective_line.inventory_item_id
        remaining = remaining_outbound_by_item.get(item_id, 0) - corrective_line.expected_quantity
        if remaining <= 0:
            remaining_outbound_by_item.pop(item_id, None)
        else:
            remaining_outbound_by_item[item_id] = remaining

    requested_by_item: dict[object, int] = {}
    for line in lines:
        requested_by_item[line.inventory_item_id] = (
            requested_by_item.get(line.inventory_item_id, 0)
            + line.effective_conforming_quantity
            + line.effective_breakage_quantity
        )

    for item_id, requested_quantity in requested_by_item.items():
        outbound_quantity = remaining_outbound_by_item.get(item_id, 0)
        if outbound_quantity <= 0 or requested_quantity != outbound_quantity:
            raise InventoryStockMovementError(
                "Le retour doit qualifier intégralement chaque quantité livrée.",
                code=RETURN_OPERATION_QUANTITY_EXCEEDED,
            )

    if set(requested_by_item) != set(remaining_outbound_by_item):
        raise InventoryStockMovementError(
            "Le retour doit inclure tous les articles livrés.",
            code=RETURN_OPERATION_QUANTITY_EXCEEDED,
        )


@transaction.atomic
def validate_inventory_return_operation(
    *,
    return_operation: InventoryReturnOperation,
    actor: object | None = None,
) -> ReturnOperationValidationResult:
    locked_return_operation = InventoryReturnOperation.objects.select_for_update().get(
        pk=return_operation.pk
    )
    locked_lines = list(
        InventoryReturnOperationLine.objects.select_for_update()
        .select_related("inventory_item")
        .filter(return_operation=locked_return_operation)
        .order_by("created_at", "id")
    )
    locked_return_operation = InventoryReturnOperation.objects.select_related(
        "document_instance", "logistics_event", "hahitantsoa_event_draft"
    ).get(pk=locked_return_operation.pk)
    if locked_return_operation.status != InventoryReturnOperationStatus.DRAFT:
        raise InventoryStockMovementError(
            "Return operation is already validated.",
            code=INVALID_RETURN_OPERATION_STATE,
        )

    if not locked_lines:
        raise InventoryStockMovementError(
            "Un retour doit contenir au moins un article.",
            code=INVALID_RETURN_OPERATION,
        )

    for line in locked_lines:
        try:
            line.full_clean()
        except ValidationError as error:
            first_field_errors = next(iter(error.message_dict.values()), error.messages)
            message = (
                first_field_errors[0] if first_field_errors else "Invalid return operation line."
            )
            raise InventoryStockMovementError(
                message,
                code=INVALID_RETURN_OPERATION,
            ) from error

    _validate_return_operation_delivery_scope(
        return_operation=locked_return_operation,
        lines=locked_lines,
    )

    actor_id = getattr(actor, "pk", None)
    validated_at = timezone.now()
    stock_movements: list[InventoryStockMovement] = []

    list(
        InventoryItem.objects.select_for_update()
        .filter(pk__in=[line.inventory_item_id for line in locked_lines])
        .order_by("id")
    )
    for line in locked_lines:
        movement_specs = []
        if line.effective_conforming_quantity > 0:
            # The outbound delivery already removed every delivered unit from
            # stock.  Reintegrating only conforming units leaves casse out of
            # available stock without applying a second outbound movement.
            movement_specs.append(
                (InventoryStockMovementType.INBOUND_RETURN, line.effective_conforming_quantity)
            )

        for movement_type, quantity in movement_specs:
            source_label = f"return_operation:{locked_return_operation.id}"
            movement_notes = line.notes or locked_return_operation.notes or source_label
            movement = create_inventory_stock_movement(
                actor=actor,
                inventory_item=line.inventory_item,
                reservation_draft=locked_return_operation.reservation_draft,
                hahitantsoa_event_draft=locked_return_operation.hahitantsoa_event_draft,
                document_instance=locked_return_operation.document_instance,
                return_operation=locked_return_operation,
                return_operation_line=line,
                movement_type=movement_type,
                quantity=quantity,
                source_label=source_label,
                notes=movement_notes,
                effective_at=validated_at,
                _reconcile_alerts=False,
            )
            stock_movements.append(movement)

    locked_return_operation.status = InventoryReturnOperationStatus.VALIDATED
    locked_return_operation.validated_at = validated_at
    locked_return_operation.validated_by_id = actor_id
    locked_return_operation.updated_by_id = actor_id
    try:
        locked_return_operation.full_clean()
    except ValidationError as error:
        first_field_errors = next(iter(error.message_dict.values()), error.messages)
        message = first_field_errors[0] if first_field_errors else "Invalid return operation."
        raise InventoryStockMovementError(
            message,
            code=INVALID_RETURN_OPERATION,
        ) from error
    locked_return_operation.save()
    from apps.inventory.stock_alerts import reconcile_inventory_stock_alerts

    reconcile_inventory_stock_alerts(item_ids=[line.inventory_item_id for line in locked_lines])

    record_audit_event_on_commit(
        actor=actor,
        action="inventory.return_operation_validated",
        target_type="inventory_return_operation",
        target_id=str(locked_return_operation.id),
        metadata={
            "stock_movement_count": len(stock_movements),
            "breakage_quantity": sum(line.effective_breakage_quantity for line in locked_lines),
            "reservation_draft_id": (
                str(locked_return_operation.reservation_draft_id)
                if locked_return_operation.reservation_draft_id
                else None
            ),
            "hahitantsoa_event_draft_id": (
                str(locked_return_operation.hahitantsoa_event_draft_id)
                if locked_return_operation.hahitantsoa_event_draft_id
                else None
            ),
        },
    )
    return ReturnOperationValidationResult(
        return_operation=locked_return_operation,
        stock_movements=tuple(stock_movements),
    )


@transaction.atomic
def validate_inventory_damage_loss_settlement(
    *,
    settlement: InventoryDamageLossSettlement,
    actor: object | None = None,
) -> DamageLossSettlementValidationResult:
    locked_settlement = InventoryDamageLossSettlement.objects.select_for_update().get(
        pk=settlement.pk
    )
    locked_settlement = InventoryDamageLossSettlement.objects.select_related(
        "return_operation",
        "return_operation__reservation_draft",
    ).get(pk=locked_settlement.pk)
    locked_lines = list(
        InventoryDamageLossSettlementLine.objects.select_for_update()
        .filter(settlement=locked_settlement)
        .order_by("created_at", "id")
    )
    locked_lines = list(
        InventoryDamageLossSettlementLine.objects.select_related(
            "return_operation_line",
            "return_operation_line__inventory_item",
        )
        .filter(settlement=locked_settlement)
        .order_by("created_at", "id")
    )
    locked_return_lines = list(
        InventoryReturnOperationLine.objects.select_for_update()
        .select_related("inventory_item")
        .filter(return_operation=locked_settlement.return_operation)
        .order_by("created_at", "id")
    )
    if locked_settlement.settlement_status != InventoryDamageLossSettlementStatus.DRAFT:
        raise InventoryStockMovementError(
            "Damage/loss settlement is not in draft state.",
            code=INVALID_DAMAGE_LOSS_SETTLEMENT_STATE,
        )

    if locked_settlement.return_operation.status != InventoryReturnOperationStatus.VALIDATED:
        raise InventoryStockMovementError(
            "Damage/loss settlement requires a validated return operation.",
            code=INVALID_DAMAGE_LOSS_SETTLEMENT_RETURN_OPERATION_STATE,
        )

    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(
        locked_settlement.return_operation.reservation_draft_id
    ) or is_hahitantsoa_event_closed(locked_settlement.return_operation.hahitantsoa_event_draft_id):
        raise InventoryStockMovementError(
            "Ce dossier est clôturé. Aucun règlement n'est autorisé post-clôture.",
            code="dossier_already_closed",
        )

    _validate_damage_loss_settlement_classification(
        return_operation=locked_settlement.return_operation,
        return_lines=locked_return_lines,
        settlement_lines=locked_lines,
    )

    # Normalize legacy draft rows before the financial snapshot is taken.
    # This keeps existing UI payloads readable while making persisted truth
    # unambiguously casse-only.
    for line in locked_lines:
        original_kind = line.settlement_line_kind
        original_label = line.manual_label
        try:
            line.full_clean()
        except ValidationError as error:
            first_field_errors = next(iter(error.message_dict.values()), error.messages)
            message = first_field_errors[0] if first_field_errors else "Invalid damage/loss line."
            raise InventoryStockMovementError(
                message,
                code=INVALID_DAMAGE_LOSS_SETTLEMENT_CLASSIFICATION,
            ) from error
        if line.settlement_line_kind != original_kind or line.manual_label != original_label:
            line.save(update_fields=["settlement_line_kind", "manual_label", "total_amount"])

    damage_loss_total = sum(
        (_coerce_decimal_amount(line.total_amount) for line in locked_lines),
        Decimal("0.00"),
    )

    res_id = locked_settlement.return_operation.reservation_draft_id
    event_id = locked_settlement.return_operation.hahitantsoa_event_draft_id
    if res_id is not None:
        dossier_filter = {"reservation_draft_id": res_id}
        settlement_filter = {"return_operation__reservation_draft_id": res_id}
    else:
        dossier_filter = {"hahitantsoa_event_draft_id": event_id}
        settlement_filter = {"return_operation__hahitantsoa_event_draft_id": event_id}

    list(
        Payment.objects.select_for_update().filter(
            payment_kind=PaymentKind.CAUTION,
            payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES,
            **dossier_filter,
        )
    )
    list(
        InventoryDamageLossSettlement.objects.select_for_update().filter(
            **settlement_filter,
        )
    )

    caution_available = calculate_caution_available_for_return_operation(
        locked_settlement.return_operation,
        exclude_settlement=locked_settlement,
    )
    caution_applied = min(damage_loss_total, caution_available)
    refund_due = max(caution_available - damage_loss_total, Decimal("0.00"))
    excess_due = max(damage_loss_total - caution_available, Decimal("0.00"))
    actor_id = getattr(actor, "pk", None)
    validated_at = timezone.now()

    locked_settlement.damage_loss_total = damage_loss_total
    locked_settlement.caution_available = caution_available
    locked_settlement.caution_applied = caution_applied
    locked_settlement.refund_due = refund_due
    locked_settlement.excess_due = excess_due
    locked_settlement.settlement_status = InventoryDamageLossSettlementStatus.VALIDATED
    locked_settlement.validated_at = validated_at
    locked_settlement.validated_by_id = actor_id
    locked_settlement.updated_by_id = actor_id
    try:
        locked_settlement.full_clean()
    except ValidationError as error:
        first_field_errors = next(iter(error.message_dict.values()), error.messages)
        message = first_field_errors[0] if first_field_errors else "Invalid damage/loss settlement."
        raise InventoryStockMovementError(
            message,
            code=INVALID_DAMAGE_LOSS_SETTLEMENT,
        ) from error
    locked_settlement.save()

    record_audit_event_on_commit(
        actor=actor,
        action="inventory.damage_loss_settlement_validated",
        target_type="inventory_damage_loss_settlement",
        target_id=str(locked_settlement.id),
        metadata={
            "return_operation_id": str(locked_settlement.return_operation_id),
            "reservation_draft_id": (
                str(locked_settlement.return_operation.reservation_draft_id)
                if locked_settlement.return_operation.reservation_draft_id
                else None
            ),
            "damage_loss_total": str(damage_loss_total),
            "caution_available": str(caution_available),
            "caution_applied": str(caution_applied),
            "refund_due": str(refund_due),
            "excess_due": str(excess_due),
            "line_count": len(locked_lines),
        },
    )
    return DamageLossSettlementValidationResult(settlement=locked_settlement)


@transaction.atomic
def execute_inventory_damage_loss_settlement_execution(
    *,
    execution: InventoryDamageLossSettlementExecution,
    actor: object | None = None,
) -> DamageLossSettlementExecutionResult:
    locked_execution = InventoryDamageLossSettlementExecution.objects.select_for_update().get(
        pk=execution.pk
    )
    locked_execution = InventoryDamageLossSettlementExecution.objects.select_related(
        "settlement",
        "settlement__return_operation",
    ).get(pk=locked_execution.pk)
    if locked_execution.status != InventoryDamageLossSettlementExecutionStatus.DRAFT:
        raise InventoryStockMovementError(
            "Damage/loss settlement execution is not in draft state.",
            code=INVALID_DAMAGE_LOSS_SETTLEMENT_EXECUTION_STATE,
        )

    if (
        locked_execution.settlement.settlement_status
        != InventoryDamageLossSettlementStatus.VALIDATED
    ):
        raise InventoryStockMovementError(
            "Damage/loss settlement execution requires a validated settlement.",
            code=INVALID_DAMAGE_LOSS_SETTLEMENT_EXECUTION_SETTLEMENT_STATE,
        )

    return_op = locked_execution.settlement.return_operation
    from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed
    from apps.reservations.closeout import is_reservation_closed

    if is_reservation_closed(return_op.reservation_draft_id) or is_hahitantsoa_event_closed(
        return_op.hahitantsoa_event_draft_id
    ):
        raise InventoryStockMovementError(
            "Ce dossier est clôturé. Aucune exécution n'est autorisée post-clôture.",
            code="dossier_already_closed",
        )

    actor_id = getattr(actor, "pk", None)
    executed_at = timezone.now()
    locked_settlement = locked_execution.settlement
    locked_execution.damage_loss_total_snapshot = locked_settlement.damage_loss_total
    locked_execution.caution_available_snapshot = locked_settlement.caution_available
    locked_execution.caution_applied_snapshot = locked_settlement.caution_applied
    locked_execution.refund_due_snapshot = locked_settlement.refund_due
    locked_execution.excess_due_snapshot = locked_settlement.excess_due
    locked_execution.status = InventoryDamageLossSettlementExecutionStatus.EXECUTED
    locked_execution.executed_at = executed_at
    locked_execution.executed_by_id = actor_id
    locked_execution.updated_by_id = actor_id
    try:
        locked_execution.full_clean()
    except ValidationError as error:
        first_field_errors = next(iter(error.message_dict.values()), error.messages)
        message = (
            first_field_errors[0]
            if first_field_errors
            else "Invalid damage/loss settlement execution."
        )
        raise InventoryStockMovementError(
            message,
            code=INVALID_DAMAGE_LOSS_SETTLEMENT_EXECUTION,
        ) from error
    locked_execution.save()

    refund_obligation = None
    if locked_execution.refund_due_snapshot > Decimal("0.00"):
        refund_obligation = InventoryCautionRefundObligation(
            settlement_execution=locked_execution,
            amount=locked_execution.refund_due_snapshot,
            created_by_id=actor_id,
            updated_by_id=actor_id,
        )
        refund_obligation.full_clean()
        refund_obligation.save()

    excess_receivable = None
    if locked_execution.excess_due_snapshot > Decimal("0.00"):
        excess_receivable = InventoryDamageLossExcessReceivable(
            settlement_execution=locked_execution,
            amount=locked_execution.excess_due_snapshot,
            created_by_id=actor_id,
            updated_by_id=actor_id,
        )
        excess_receivable.full_clean()
        excess_receivable.save()

    record_audit_event_on_commit(
        actor=actor,
        action="inventory.damage_loss_settlement_execution_executed",
        target_type="inventory_damage_loss_settlement_execution",
        target_id=str(locked_execution.id),
        metadata={
            "settlement_id": str(locked_execution.settlement_id),
            "damage_loss_total_snapshot": str(locked_execution.damage_loss_total_snapshot),
            "caution_available_snapshot": str(locked_execution.caution_available_snapshot),
            "caution_applied_snapshot": str(locked_execution.caution_applied_snapshot),
            "refund_due_snapshot": str(locked_execution.refund_due_snapshot),
            "excess_due_snapshot": str(locked_execution.excess_due_snapshot),
            "refund_obligation_id": str(refund_obligation.id) if refund_obligation else None,
            "excess_receivable_id": str(excess_receivable.id) if excess_receivable else None,
        },
    )
    return DamageLossSettlementExecutionResult(
        execution=locked_execution,
        refund_obligation=refund_obligation,
        excess_receivable=excess_receivable,
    )


@transaction.atomic
def generate_excess_receivable_invoice_document(
    *,
    excess_receivable: InventoryDamageLossExcessReceivable,
    actor: object | None = None,
    notes: str = "",
) -> DocumentInstance:
    """
    Generate an invoice/document for an excess receivable and link it to the settlement.

    Args:
        excess_receivable: The excess receivable to generate an invoice for
        actor: The user performing the action
        notes: Optional notes to include with the document instance

    Returns:
        The generated DocumentInstance

    Raises:
        ValidationError: If the excess receivable is not in PENDING_INVOICE
            status or has zero amount
    """
    # Cross-app runtime import is local to keep the module import cycle-safe.
    from apps.documents.runtime import generate_document_instance_html

    # Validate that the excess receivable is ready for invoicing
    if excess_receivable.status != InventoryDamageLossExcessReceivableStatus.PENDING_INVOICE:
        raise ValidationError(
            f"Excess receivable must be in PENDING_INVOICE status to generate invoice. "
            f"Current status: {excess_receivable.status}"
        )

    if excess_receivable.amount <= 0:
        raise ValidationError("Excess receivable must have a positive amount to generate invoice.")

    # Get the actor ID for audit trails
    actor_id = getattr(actor, "pk", None) if actor else None

    # Build the context for the excess receivable invoice
    context = build_excess_receivable_invoice_context(excess_receivable=excess_receivable)

    return_op = excess_receivable.settlement_execution.settlement.return_operation
    is_hahitantsoa = return_op.hahitantsoa_event_draft_id is not None
    reservation_draft = return_op.reservation_draft
    hahitantsoa_event_draft = return_op.hahitantsoa_event_draft
    customer = (
        hahitantsoa_event_draft.customer
        if is_hahitantsoa
        else (reservation_draft.customer if reservation_draft is not None else None)
    )

    # Create the DocumentInstance with the excess receivable invoice template
    template_key = context.template.key
    instance = DocumentInstance.objects.create(
        reservation_draft=reservation_draft,
        hahitantsoa_event_draft=hahitantsoa_event_draft,
        customer=customer,
        template_key=context.template.key,
        template_version=context.template.version,
        template_label=context.template.label,
        business_scope=context.template.business_scope,
        document_type=context.template.document_type,
        template_status=context.template.status,
        template_source_kind=context.template.source_kind,
        template_source_reference=context.template.source_reference,
        template_path=context.template.template_path,
        template_preview_path=context.template.preview_path,
        template_validated_by_client=context.template.validated_by_client,
        template_notes=context.template.notes,
        document_reference=(
            f"{context.excess_receivable.reservation_public_reference}-FC"
            if context.excess_receivable.reservation_public_reference
            else ""
        ),
        # Customer and reservation data from context
        reservation_public_reference=context.excess_receivable.reservation_public_reference,
        reservation_status=context.excess_receivable.reservation_status,
        customer_display_name=context.excess_receivable.customer_display_name,
        customer_email=context.excess_receivable.customer_email,
        customer_phone=context.excess_receivable.customer_phone,
        customer_address=context.excess_receivable.customer_address,
        status="prepared",
        prepared_at=timezone.now(),
        prepared_by_id=actor_id,
        notes=notes,
    )

    # Link the document instance to the settlement
    settlement = excess_receivable.settlement_execution.settlement
    settlement.document_instance = instance
    settlement.save(update_fields=["document_instance", "updated_at"])

    # Generate the document HTML content
    result = generate_document_instance_html(document_instance=instance, actor=actor)

    # Update the excess receivable status to INVOICED
    excess_receivable.status = InventoryDamageLossExcessReceivableStatus.INVOICED
    excess_receivable.save(update_fields=["status", "updated_at"])

    # Record audit events
    record_audit_event_on_commit(
        actor=actor,
        action="excess_receivable.invoice_document_prepared",
        target_type="document_instance",
        target_id=str(instance.id),
        metadata={
            "excess_receivable_id": str(excess_receivable.id),
            "template_key": template_key,
            "status": instance.status,
        },
    )

    record_audit_event_on_commit(
        actor=actor,
        action="excess_receivable.invoice_document_generated",
        target_type="document_instance",
        target_id=str(instance.id),
        metadata={
            "excess_receivable_id": str(excess_receivable.id),
            "template_key": template_key,
            "status": instance.status,
            "content_checksum": result.content_checksum,
        },
    )

    return instance


@dataclass(frozen=True)
class OperationsCompletenessReport:
    event_id: str
    has_return_operation: bool
    return_operation_id: str | None
    return_operation_validated: bool
    has_classification_proposals: bool
    proposal_count: int
    intact_line_count: int
    all_lines_accounted: bool
    is_complete: bool


def check_event_operations_completeness(
    *,
    event: LogisticsEvent,
) -> OperationsCompletenessReport:
    return_op = InventoryReturnOperation.objects.filter(logistics_event=event).first()
    has_return_operation = return_op is not None
    return_operation_id = str(return_op.id) if return_op else None
    return_operation_validated = (
        return_op.status == InventoryReturnOperationStatus.VALIDATED if return_op else False
    )

    proposal_count = 0
    intact_line_count = 0
    has_classification_proposals = False

    if return_op and return_operation_validated:
        result = propose_damage_loss_classification_lines(return_operation=return_op)
        proposal_count = len(result.proposals)
        intact_line_count = len(result.intact_summary)
        has_classification_proposals = proposal_count > 0

    all_lines_accounted = (proposal_count + intact_line_count) > 0 if return_op else False

    is_complete = has_return_operation and return_operation_validated and all_lines_accounted

    return OperationsCompletenessReport(
        event_id=str(event.id),
        has_return_operation=has_return_operation,
        return_operation_id=return_operation_id,
        return_operation_validated=return_operation_validated,
        has_classification_proposals=has_classification_proposals,
        proposal_count=proposal_count,
        intact_line_count=intact_line_count,
        all_lines_accounted=all_lines_accounted,
        is_complete=is_complete,
    )


@transaction.atomic
def save_inventory_catalog_item(*, actor, attributes, instance=None):
    from apps.identity.authorization import is_inventory_management_actor
    from apps.inventory.stock_alerts import reconcile_inventory_stock_alerts

    if not is_inventory_management_actor(actor=actor):
        raise PermissionError("Inventory management access is required.")
    item = (
        InventoryItem.objects.select_for_update().get(pk=instance.pk)
        if instance is not None
        else InventoryItem(created_by=actor)
    )
    if instance is not None:
        for field in ("reported_inventory_quantity", "reported_damaged_quantity"):
            if field in attributes and attributes[field] != getattr(item, field):
                raise ValidationError(
                    {
                        field: (
                            "La quantité initiale est immuable. "
                            "Utilisez un mouvement de stock motivé."
                        )
                    }
                )
    for key, value in attributes.items():
        setattr(item, key, value)
    item.updated_by = actor
    item.full_clean()
    item.save()
    reconcile_inventory_stock_alerts(item_ids=[item.pk])
    return item
