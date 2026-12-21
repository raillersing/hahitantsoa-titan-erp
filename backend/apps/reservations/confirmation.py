"""Reservation draft confirmation helpers.

F121G keeps this module backend-internal. It persists the smallest durable
contract/deposit prerequisite markers on reservation drafts, exposes an
advisory preflight, and implements the first transactional confirmation write
with durable inventory blocking.
"""

from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.audit.services import record_audit_event_on_commit
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.identity.authorization import require_super_admin_actor
from apps.inventory.models import (
    InventoryAvailability,
    InventoryAvailabilityStatus,
    InventoryItem,
)
from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES, Payment, PaymentKind
from apps.reservations.attribution import (
    ReservationSensitiveActorAttribution,
    capture_reservation_sensitive_actor_attribution,
)
from apps.reservations.availability import (
    validate_reservation_item_availability_request,
)
from apps.reservations.models import (
    ReservationDraft,
    ReservationDraftLine,
    ReservationDraftStatus,
)

RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA = "missing_required_data"
RESERVATION_CONFIRMATION_BLOCKER_ACTIVE_AVAILABILITY_CONFLICT = "active_availability_conflict"
RESERVATION_CONFIRMATION_BLOCKER_MISSING_SIGNED_CONTRACT = "missing_signed_contract"
RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DEPOSIT = "missing_required_deposit"
RESERVATION_CONFIRMATION_BLOCKER_PERMISSION_DENIED = "permission_denied"
REQUIRED_DEPOSIT_PAYMENT_TRUTH_MISSING = "required_deposit_payment_truth_missing"
REQUIRED_CONTRACT_DOCUMENT_TRUTH_MISSING = "required_contract_document_truth_missing"
RESERVATION_CONTRACT_TEMPLATE_KEY = "titan.material_contract.v1"
CONFIRMED_RESERVATION_AVAILABILITY_NOTE_TEMPLATE = "Confirmed reservation draft {public_reference}."
CANCELLED_RESERVATION_AVAILABILITY_NOTE_TEMPLATE = "Cancelled reservation draft {public_reference}."


class ReservationLifecycleError(ValueError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


class ReservationLifecycleStateError(ReservationLifecycleError):
    pass


class ReservationLifecyclePrerequisiteError(ReservationLifecycleError):
    pass


class ReservationConfirmationPreflightError(ReservationLifecyclePrerequisiteError):
    def __init__(self, message: str, *, blockers: tuple[str, ...]) -> None:
        super().__init__(message, code="confirmation_preflight_failed")
        self.blockers = blockers


@dataclass(frozen=True)
class ReservationDraftConfirmationPreflight:
    can_confirm: bool
    blockers: tuple[str, ...]
    active_line_count: int
    attribution_ready: bool


@dataclass(frozen=True)
class ReservationDraftConfirmationResult:
    reservation_draft: ReservationDraft
    blocked_item_count: int


@dataclass(frozen=True)
class ReservationDraftCancellationResult:
    reservation_draft: ReservationDraft
    released_block_count: int


def _append_blocker(*, blockers: list[str], blocker: str) -> None:
    if blocker not in blockers:
        blockers.append(blocker)


def _is_contract_signed(*, reservation_draft: ReservationDraft) -> bool:
    return (
        reservation_draft.contract_signed_at is not None
        and reservation_draft.contract_signed_by_id is not None
    )


def _is_required_deposit_received(*, reservation_draft: ReservationDraft) -> bool:
    return (
        reservation_draft.required_deposit_received_at is not None
        and reservation_draft.required_deposit_received_by_id is not None
    )


def _confirmed_required_deposit_payments(
    *,
    reservation_draft: ReservationDraft,
):
    return Payment.objects.filter(
        reservation_draft=reservation_draft,
        payment_kind=PaymentKind.DEPOSIT,
        payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES,
    ).order_by("created_at", "id")


def _has_confirmed_required_deposit_payment(
    *,
    reservation_draft: ReservationDraft,
) -> bool:
    payments = _confirmed_required_deposit_payments(reservation_draft=reservation_draft)
    if not payments.exists():
        return False
    confirmed_amount = sum((payment.amount for payment in payments), Decimal("0"))
    return confirmed_amount >= reservation_draft.required_deposit_amount


def _lock_confirmed_required_deposit_payments(
    *,
    reservation_draft: ReservationDraft,
) -> tuple[Payment, ...]:
    return tuple(
        _confirmed_required_deposit_payments(
            reservation_draft=reservation_draft
        ).select_for_update()
    )


def _contract_truth_documents(
    *,
    reservation_draft: ReservationDraft,
):
    return DocumentInstance.objects.filter(
        reservation_draft=reservation_draft,
        template_key=RESERVATION_CONTRACT_TEMPLATE_KEY,
        status__in=(
            DocumentInstanceStatus.GENERATED,
            DocumentInstanceStatus.ISSUED,
        ),
    ).order_by("created_at", "id")


def _has_contract_document_truth(
    *,
    reservation_draft: ReservationDraft,
) -> bool:
    return _contract_truth_documents(reservation_draft=reservation_draft).exists()


def _lock_contract_truth_documents(
    *,
    reservation_draft: ReservationDraft,
) -> tuple[DocumentInstance, ...]:
    return tuple(_contract_truth_documents(reservation_draft=reservation_draft).select_for_update())


def _is_confirmed(*, reservation_draft: ReservationDraft) -> bool:
    return (
        reservation_draft.status == ReservationDraftStatus.CONFIRMED
        and reservation_draft.confirmed_at is not None
        and reservation_draft.confirmed_by_id is not None
    )


def _is_cancelled(*, reservation_draft: ReservationDraft) -> bool:
    return (
        reservation_draft.status == ReservationDraftStatus.CANCELLED
        and reservation_draft.cancelled_at is not None
        and reservation_draft.cancelled_by_id is not None
    )


def _active_reservation_draft_lines(
    *,
    reservation_draft: ReservationDraft,
) -> tuple[ReservationDraftLine, ...]:
    return tuple(
        reservation_draft.lines.filter(is_deleted=False)
        .select_related("inventory_item")
        .order_by(
            "created_at",
            "id",
        )
    )


def _locked_active_reservation_draft_lines(
    *,
    reservation_draft: ReservationDraft,
) -> tuple[ReservationDraftLine, ...]:
    return tuple(
        reservation_draft.lines.filter(is_deleted=False)
        .select_related("inventory_item")
        .select_for_update(of=("self",))
        .order_by("created_at", "id")
    )


def _availability_revalidation_failed(
    *,
    reservation_draft: ReservationDraft,
    active_lines: tuple[ReservationDraftLine, ...],
) -> bool:
    for line in active_lines:
        if not line.inventory_item.is_active or line.inventory_item.is_deleted:
            return True

        validation = validate_reservation_item_availability_request(
            inventory_item=line.inventory_item,
            inventory_item_kind=line.inventory_item.kind,
            start_at=reservation_draft.start_at,
            end_at=reservation_draft.end_at,
            requested_quantity=line.quantity,
        )
        if not validation.valid or not validation.available:
            return True

    return False


def _get_locked_reservation_draft(
    *,
    reservation_draft: ReservationDraft,
) -> ReservationDraft:
    return ReservationDraft.objects.select_for_update().get(pk=reservation_draft.pk)


def _assert_active_draft_state(*, reservation_draft: ReservationDraft) -> None:
    if reservation_draft.is_deleted:
        raise ReservationLifecycleStateError(
            "Reservation draft must not be soft-deleted.",
            code="soft_deleted_draft",
        )

    if reservation_draft.status != ReservationDraftStatus.DRAFT:
        raise ReservationLifecycleStateError(
            "Reservation draft must remain in draft state.",
            code="draft_not_in_draft_state",
        )

    if reservation_draft.cancelled_at is not None or reservation_draft.cancelled_by_id is not None:
        raise ReservationLifecycleStateError(
            "Reservation draft already carries cancellation metadata.",
            code="draft_has_cancellation_metadata",
        )

    if reservation_draft.confirmed_at is not None or reservation_draft.confirmed_by_id is not None:
        raise ReservationLifecycleStateError(
            "Reservation draft already carries confirmation metadata.",
            code="draft_has_confirmation_metadata",
        )


def _lock_inventory_items_for_active_lines(
    *,
    active_lines: tuple[ReservationDraftLine, ...],
) -> tuple[InventoryItem, ...]:
    inventory_item_ids = sorted({line.inventory_item_id for line in active_lines})
    return tuple(
        InventoryItem.objects.select_for_update().filter(id__in=inventory_item_ids).order_by("id")
    )


def _persist_contract_signed_marker(
    *,
    reservation_draft: ReservationDraft,
    attribution: ReservationSensitiveActorAttribution,
) -> ReservationDraft:
    if _is_contract_signed(reservation_draft=reservation_draft):
        return reservation_draft

    reservation_draft.contract_signed_at = attribution.attributed_at
    reservation_draft.contract_signed_by_id = attribution.actor_id
    reservation_draft.save(update_fields=["contract_signed_at", "contract_signed_by"])
    return reservation_draft


def _persist_required_deposit_received_marker(
    *,
    reservation_draft: ReservationDraft,
    attribution: ReservationSensitiveActorAttribution,
) -> ReservationDraft:
    if _is_required_deposit_received(reservation_draft=reservation_draft):
        return reservation_draft

    reservation_draft.required_deposit_received_at = attribution.attributed_at
    reservation_draft.required_deposit_received_by_id = attribution.actor_id
    reservation_draft.save(
        update_fields=[
            "required_deposit_received_at",
            "required_deposit_received_by",
        ]
    )
    return reservation_draft


def _create_confirmation_inventory_blocks(
    *,
    reservation_draft: ReservationDraft,
    active_lines: tuple[ReservationDraftLine, ...],
) -> tuple[InventoryAvailability, ...]:
    blocked_periods: list[InventoryAvailability] = []

    for line in active_lines:
        blocked_periods.append(
            InventoryAvailability.objects.create(
                inventory_item=line.inventory_item,
                reservation_draft=reservation_draft,
                status=InventoryAvailabilityStatus.RESERVED,
                start_at=reservation_draft.start_at,
                end_at=reservation_draft.end_at,
                notes=CONFIRMED_RESERVATION_AVAILABILITY_NOTE_TEMPLATE.format(
                    public_reference=reservation_draft.public_reference
                ),
            )
        )

    return tuple(blocked_periods)


def _persist_reservation_draft_confirmation(
    *,
    reservation_draft: ReservationDraft,
    attribution: ReservationSensitiveActorAttribution,
) -> ReservationDraft:
    reservation_draft.status = ReservationDraftStatus.CONFIRMED
    reservation_draft.confirmed_at = attribution.attributed_at
    reservation_draft.confirmed_by_id = attribution.actor_id
    reservation_draft.save(update_fields=["status", "confirmed_at", "confirmed_by"])
    return reservation_draft


def _assert_confirmed_draft_state(*, reservation_draft: ReservationDraft) -> None:
    if reservation_draft.is_deleted:
        raise ReservationLifecycleStateError(
            "Reservation draft must not be soft-deleted.",
            code="soft_deleted_draft",
        )

    if _is_cancelled(reservation_draft=reservation_draft):
        raise ReservationLifecycleStateError(
            "Reservation draft is already cancelled.",
            code="draft_already_cancelled",
        )

    if reservation_draft.status != ReservationDraftStatus.CONFIRMED:
        raise ReservationLifecycleStateError(
            "Reservation draft must already be confirmed.",
            code="draft_not_confirmed",
        )

    if reservation_draft.confirmed_at is None or reservation_draft.confirmed_by_id is None:
        raise ReservationLifecycleStateError(
            "Reservation draft must carry complete confirmation metadata.",
            code="incomplete_confirmation_metadata",
        )

    if reservation_draft.cancelled_at is not None or reservation_draft.cancelled_by_id is not None:
        raise ReservationLifecycleStateError(
            "Reservation draft must not carry partial cancellation metadata.",
            code="partial_cancellation_metadata",
        )


def _locked_active_confirmation_inventory_blocks(
    *,
    reservation_draft: ReservationDraft,
) -> tuple[InventoryAvailability, ...]:
    return tuple(
        InventoryAvailability.objects.select_for_update()
        .filter(reservation_draft=reservation_draft, is_deleted=False)
        .order_by("start_at", "end_at", "id")
    )


def _release_confirmation_inventory_blocks(
    *,
    reservation_draft: ReservationDraft,
    blocked_periods: tuple[InventoryAvailability, ...],
) -> tuple[InventoryAvailability, ...]:
    released_periods: list[InventoryAvailability] = []
    release_timestamp = timezone.now()
    release_note = CANCELLED_RESERVATION_AVAILABILITY_NOTE_TEMPLATE.format(
        public_reference=reservation_draft.public_reference
    )

    for blocked_period in blocked_periods:
        blocked_period.is_deleted = True
        blocked_period.deleted_at = release_timestamp
        blocked_period.notes = release_note
        blocked_period.save(update_fields=["is_deleted", "deleted_at", "notes"])
        released_periods.append(blocked_period)

    return tuple(released_periods)


def _persist_reservation_draft_cancellation(
    *,
    reservation_draft: ReservationDraft,
    attribution: ReservationSensitiveActorAttribution,
) -> ReservationDraft:
    reservation_draft.status = ReservationDraftStatus.CANCELLED
    reservation_draft.cancelled_at = attribution.attributed_at
    reservation_draft.cancelled_by_id = attribution.actor_id
    reservation_draft.save(update_fields=["status", "cancelled_at", "cancelled_by"])
    return reservation_draft


def _schedule_confirmation_success_audit(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None,
    blocked_item_count: int,
) -> None:
    record_audit_event_on_commit(
        actor=actor,
        action="reservation.confirmed",
        target_type="reservation_draft",
        target_id=str(reservation_draft.id),
        metadata={
            "public_reference": reservation_draft.public_reference,
            "result": "confirmed",
            "blocked_item_count": blocked_item_count,
        },
    )


def _schedule_cancellation_success_audit(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None,
    released_block_count: int,
) -> None:
    record_audit_event_on_commit(
        actor=actor,
        action="reservation.cancelled",
        target_type="reservation_draft",
        target_id=str(reservation_draft.id),
        metadata={
            "public_reference": reservation_draft.public_reference,
            "result": "cancelled",
            "released_block_count": released_block_count,
        },
    )


def mark_reservation_draft_contract_signed(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None,
) -> ReservationDraft:
    attribution = capture_reservation_sensitive_actor_attribution(actor=actor)

    with transaction.atomic():
        locked_reservation_draft = _get_locked_reservation_draft(
            reservation_draft=reservation_draft
        )
        _assert_active_draft_state(reservation_draft=locked_reservation_draft)
        contract_docs = _lock_contract_truth_documents(reservation_draft=locked_reservation_draft)
        if not contract_docs:
            raise ReservationLifecyclePrerequisiteError(
                (
                    "Reservation draft must have a generated or issued material contract "
                    "document before the contract marker can be recorded."
                ),
                code=REQUIRED_CONTRACT_DOCUMENT_TRUTH_MISSING,
            )
        latest_contract = contract_docs[-1]
        from apps.documents.contract_revision_application import require_bound_initial_application

        try:
            require_bound_initial_application(
                scope="titan", draft=locked_reservation_draft, document=latest_contract
            )
        except ValueError as error:
            raise ReservationLifecyclePrerequisiteError(
                str(error), code="bound_contract_application_required"
            ) from error
        if latest_contract.valid_until is not None and latest_contract.valid_until < timezone.now():
            raise ReservationLifecyclePrerequisiteError(
                "Le délai de validité du contrat est expiré.",
                code="contract_expired",
            )
        return _persist_contract_signed_marker(
            reservation_draft=locked_reservation_draft,
            attribution=attribution,
        )


def mark_reservation_draft_required_deposit_received(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None,
    auto_confirm: bool = False,
) -> ReservationDraft:
    attribution = capture_reservation_sensitive_actor_attribution(actor=actor)

    with transaction.atomic():
        locked_reservation_draft = _get_locked_reservation_draft(
            reservation_draft=reservation_draft
        )
        _assert_active_draft_state(reservation_draft=locked_reservation_draft)
        if not _is_contract_signed(reservation_draft=locked_reservation_draft):
            raise ReservationLifecyclePrerequisiteError(
                "Le contrat doit être signé avant tout enregistrement de paiement.",
                code="contract_signature_required_before_payment",
            )
        locked_payments = _lock_confirmed_required_deposit_payments(
            reservation_draft=locked_reservation_draft
        )
        confirmed_amount = sum((payment.amount for payment in locked_payments), Decimal("0"))
        if (
            not locked_payments
            or confirmed_amount < locked_reservation_draft.required_deposit_amount
        ):
            raise ReservationLifecyclePrerequisiteError(
                (
                    "Reservation draft must have its contractual deposit fully confirmed "
                    "before the deposit marker can be recorded."
                ),
                code=REQUIRED_DEPOSIT_PAYMENT_TRUTH_MISSING,
            )
        if not _is_required_deposit_received(reservation_draft=locked_reservation_draft):
            contract_docs = _lock_contract_truth_documents(
                reservation_draft=locked_reservation_draft
            )
            if (
                contract_docs
                and contract_docs[-1].valid_until is not None
                and contract_docs[-1].valid_until < timezone.now()
            ):
                raise ReservationLifecyclePrerequisiteError(
                    "Le délai de validité du contrat est expiré.",
                    code="contract_expired",
                )
        marked_draft = _persist_required_deposit_received_marker(
            reservation_draft=locked_reservation_draft,
            attribution=attribution,
        )
        if (
            auto_confirm
            and _is_contract_signed(reservation_draft=marked_draft)
            and _has_contract_document_truth(reservation_draft=marked_draft)
        ):
            return confirm_reservation_draft(
                reservation_draft=marked_draft,
                actor=actor,
            ).reservation_draft
        return marked_draft


def confirm_reservation_draft(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None,
) -> ReservationDraftConfirmationResult:
    attribution = capture_reservation_sensitive_actor_attribution(actor=actor)

    with transaction.atomic():
        locked_reservation_draft = _get_locked_reservation_draft(
            reservation_draft=reservation_draft
        )
        _assert_active_draft_state(reservation_draft=locked_reservation_draft)

        from apps.documents.preconfirmation_revision import has_active_preconfirmation_revision

        if has_active_preconfirmation_revision(
            scope="titan", dossier_id=locked_reservation_draft.pk
        ):
            raise ReservationLifecycleStateError(
                "Une proposition de révision du contrat est en cours.",
                code="preconfirmation_revision_active",
            )

        active_lines = _locked_active_reservation_draft_lines(
            reservation_draft=locked_reservation_draft
        )
        if not active_lines:
            raise ReservationLifecycleStateError(
                "Reservation draft must have at least one active line.",
                code="draft_has_no_active_lines",
            )

        _lock_inventory_items_for_active_lines(active_lines=active_lines)
        _lock_contract_truth_documents(reservation_draft=locked_reservation_draft)
        _lock_confirmed_required_deposit_payments(reservation_draft=locked_reservation_draft)

        preflight = get_reservation_draft_confirmation_preflight(
            reservation_draft=locked_reservation_draft,
            actor=actor,
        )
        if not preflight.can_confirm:
            raise ReservationConfirmationPreflightError(
                "Reservation draft confirmation preflight failed: " + ", ".join(preflight.blockers),
                blockers=preflight.blockers,
            )

        blocked_periods = _create_confirmation_inventory_blocks(
            reservation_draft=locked_reservation_draft,
            active_lines=active_lines,
        )
        confirmed_reservation_draft = _persist_reservation_draft_confirmation(
            reservation_draft=locked_reservation_draft,
            attribution=attribution,
        )
        _schedule_confirmation_success_audit(
            reservation_draft=confirmed_reservation_draft,
            actor=actor,
            blocked_item_count=len(blocked_periods),
        )

        return ReservationDraftConfirmationResult(
            reservation_draft=confirmed_reservation_draft,
            blocked_item_count=len(blocked_periods),
        )


def cancel_confirmed_reservation_draft(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None,
) -> ReservationDraftCancellationResult:
    attribution = capture_reservation_sensitive_actor_attribution(actor=actor)

    with transaction.atomic():
        locked_reservation_draft = _get_locked_reservation_draft(
            reservation_draft=reservation_draft
        )
        _assert_confirmed_draft_state(reservation_draft=locked_reservation_draft)

        blocked_periods = _locked_active_confirmation_inventory_blocks(
            reservation_draft=locked_reservation_draft
        )
        released_periods = _release_confirmation_inventory_blocks(
            reservation_draft=locked_reservation_draft,
            blocked_periods=blocked_periods,
        )
        cancelled_reservation_draft = _persist_reservation_draft_cancellation(
            reservation_draft=locked_reservation_draft,
            attribution=attribution,
        )
        _schedule_cancellation_success_audit(
            reservation_draft=cancelled_reservation_draft,
            actor=actor,
            released_block_count=len(released_periods),
        )

        return ReservationDraftCancellationResult(
            reservation_draft=cancelled_reservation_draft,
            released_block_count=len(released_periods),
        )


def soft_delete_reservation_draft(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None,
) -> ReservationDraft:
    """Hide an unconfirmed draft without physically deleting business evidence."""
    require_super_admin_actor(actor=actor)
    attribution = capture_reservation_sensitive_actor_attribution(actor=actor)

    with transaction.atomic():
        locked_reservation_draft = _get_locked_reservation_draft(
            reservation_draft=reservation_draft
        )
        if locked_reservation_draft.is_deleted:
            raise ReservationLifecycleStateError(
                "Reservation draft is already deleted.",
                code="draft_already_deleted",
            )
        active_blocks = list(
            InventoryAvailability.objects.filter(
                reservation_draft=locked_reservation_draft,
                is_deleted=False,
            ).select_for_update()
        )
        deleted_at = attribution.attributed_at
        for block in active_blocks:
            block.is_deleted = True
            block.deleted_at = deleted_at
            block.notes = (
                f"Released by super-admin cleanup for {locked_reservation_draft.public_reference}."
            )
            block.save(update_fields=["is_deleted", "deleted_at", "notes"])

        locked_reservation_draft.is_deleted = True
        locked_reservation_draft.deleted_at = deleted_at
        locked_reservation_draft.updated_by_id = attribution.actor_id
        locked_reservation_draft.save(
            update_fields=["is_deleted", "deleted_at", "updated_by", "updated_at"]
        )
        locked_reservation_draft.lines.filter(is_deleted=False).update(
            is_deleted=True,
            deleted_at=deleted_at,
            updated_by_id=attribution.actor_id,
            updated_at=deleted_at,
        )
        record_audit_event_on_commit(
            actor=actor,
            action="reservation.deleted",
            target_type="reservation_draft",
            target_id=str(locked_reservation_draft.id),
            metadata={
                "public_reference": locked_reservation_draft.public_reference,
                "result": "soft_deleted_by_super_admin",
                "released_block_count": len(active_blocks),
            },
        )
        return locked_reservation_draft


def get_reservation_draft_confirmation_preflight(
    *,
    reservation_draft: ReservationDraft,
    actor: object | None,
) -> ReservationDraftConfirmationPreflight:
    blockers: list[str] = []
    attribution_ready = False

    try:
        capture_reservation_sensitive_actor_attribution(actor=actor)
        attribution_ready = True
    except PermissionError:
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_PERMISSION_DENIED,
        )
    except ValueError:
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
        )

    if reservation_draft.is_deleted:
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
        )

    if reservation_draft.status != ReservationDraftStatus.DRAFT:
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
        )

    active_lines = _active_reservation_draft_lines(reservation_draft=reservation_draft)
    if not active_lines:
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
        )
    elif not reservation_draft.is_deleted and _availability_revalidation_failed(
        reservation_draft=reservation_draft,
        active_lines=active_lines,
    ):
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_ACTIVE_AVAILABILITY_CONFLICT,
        )

    # Contract and deposit prerequisites are required by accepted decisions but are not yet
    # sufficient for confirmation until both timestamp and actor are durable.
    if not _is_contract_signed(reservation_draft=reservation_draft):
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_SIGNED_CONTRACT,
        )
        if (
            reservation_draft.contract_signed_at is not None
            or reservation_draft.contract_signed_by_id is not None
        ):
            _append_blocker(
                blockers=blockers,
                blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
            )
    elif not _has_contract_document_truth(reservation_draft=reservation_draft):
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_SIGNED_CONTRACT,
        )
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
        )

    if not _is_required_deposit_received(reservation_draft=reservation_draft):
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DEPOSIT,
        )
        if (
            reservation_draft.required_deposit_received_at is not None
            or reservation_draft.required_deposit_received_by_id is not None
        ):
            _append_blocker(
                blockers=blockers,
                blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
            )
    elif not _has_confirmed_required_deposit_payment(reservation_draft=reservation_draft):
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DEPOSIT,
        )

    return ReservationDraftConfirmationPreflight(
        can_confirm=not blockers,
        blockers=tuple(blockers),
        active_line_count=len(active_lines),
        attribution_ready=attribution_ready,
    )
