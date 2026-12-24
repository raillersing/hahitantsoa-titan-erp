from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.services import record_audit_event_on_commit
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.documents.services import (
    create_document_instance_from_hahitantsoa_event_draft,
    generate_document_instance_pdf,
    generate_hahitantsoa_event_draft_document_instance_html,
    revise_hahitantsoa_preparation_document_for_amendment,
)
from apps.hahitantsoa.commercial_terms import (
    calculate_space_rental_amount,
    get_hahitantsoa_commercial_terms,
    recalculate_hahitantsoa_event_draft_totals,
)
from apps.hahitantsoa.models import (
    HahitantsoaEventCloseout,
    HahitantsoaEventDraft,
    HahitantsoaEventDraftAmendmentRequest,
    HahitantsoaEventDraftAmendmentRequestLine,
    HahitantsoaEventDraftLine,
    HahitantsoaEventDraftStatus,
    HahitantsoaVenueOccupancyLock,
    normalize_hahitantsoa_venue_key,
)
from apps.hahitantsoa.selectors import _get_available_hahitantsoa_shared_inventory_items_for_period
from apps.inventory.availability import is_inventory_item_available
from apps.inventory.models import InventoryAvailability, InventoryAvailabilityStatus, InventoryItem
from apps.payments.models import CONFIRMED_PAYMENT_STATUS_VALUES, Payment, PaymentKind
from apps.reservations.attribution import capture_reservation_sensitive_actor_attribution
from apps.reservations.confirmation import (
    RESERVATION_CONFIRMATION_BLOCKER_ACTIVE_AVAILABILITY_CONFLICT,
    RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
    RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DEPOSIT,
    RESERVATION_CONFIRMATION_BLOCKER_MISSING_SIGNED_CONTRACT,
    ReservationConfirmationPreflightError,
    ReservationLifecyclePrerequisiteError,
    ReservationLifecycleStateError,
)
from apps.reservations.periods import ReservationPeriod, make_reservation_period
from apps.reservations.preview import ReservationItemPreview, preview_reservation_item_request

HAHITANTSOA_CONTRACT_TEMPLATE_KEY = "hahitantsoa.contract.v1"
HAHITANTSOA_CONFIRMATION_BLOCKER_VENUE_CONFLICT = "venue_availability_conflict"


def _venue_has_confirmed_overlap(*, venue_key: str, start_at, end_at, exclude_id) -> bool:
    return (
        HahitantsoaEventDraft.objects.filter(
            status="confirmed",
            is_deleted=False,
            venue_key=venue_key,
            start_at__lt=end_at,
            end_at__gt=start_at,
        )
        .exclude(pk=exclude_id)
        .exists()
    )


def _lock_hahitantsoa_venue(*, venue_key: str) -> None:
    """Serialize same-venue confirmation before checking the overlap predicate."""
    try:
        HahitantsoaVenueOccupancyLock.objects.select_for_update().get(venue_key=venue_key)
    except HahitantsoaVenueOccupancyLock.DoesNotExist:
        try:
            with transaction.atomic():
                HahitantsoaVenueOccupancyLock.objects.create(venue_key=venue_key)
        except IntegrityError:
            # A concurrent confirmation may have created the unique lock row.
            pass
        HahitantsoaVenueOccupancyLock.objects.select_for_update().get(venue_key=venue_key)


def _replace_hahitantsoa_availability_blocks(
    *,
    event_draft: HahitantsoaEventDraft,
    lines: tuple,
    start_at,
    end_at,
    actor,
) -> None:
    """Atomically replace confirmed event availability after an allowed amendment."""
    existing_blocks = InventoryAvailability.objects.select_for_update().filter(
        hahitantsoa_event_draft=event_draft,
        is_deleted=False,
    )
    now = timezone.now()
    existing_blocks.update(is_deleted=True, deleted_at=now, updated_by=actor, updated_at=now)
    InventoryAvailability.objects.bulk_create(
        [
            InventoryAvailability(
                inventory_item=line.inventory_item,
                hahitantsoa_event_draft=event_draft,
                status=InventoryAvailabilityStatus.RESERVED,
                start_at=start_at,
                end_at=end_at,
                notes=f"Amendment availability for {event_draft.public_reference}.",
                created_by=actor,
                updated_by=actor,
            )
            for line in lines
        ]
    )


@dataclass(frozen=True)
class HahitantsoaSharedAvailabilityItemPreview:
    inventory_item: InventoryItem
    period: ReservationPeriod
    status: str
    available_quantity: int | None = None


@dataclass(frozen=True)
class HahitantsoaEventDraftAvailabilityLinePreview:
    event_draft_line_id: str
    quantity: int
    inventory_item_id: str
    inventory_item_name: str
    inventory_item_kind: str
    status: str
    conflict_count: int


@dataclass(frozen=True)
class HahitantsoaEventDraftAvailabilityPreview:
    event_draft_id: str
    public_reference: str
    start_at: datetime
    end_at: datetime
    line_count: int
    available_line_count: int
    unavailable_line_count: int
    lines: tuple[HahitantsoaEventDraftAvailabilityLinePreview, ...]


@dataclass(frozen=True)
class HahitantsoaEventDraftConfirmationPreflight:
    event_draft_id: str
    public_reference: str
    status: str
    can_confirm: bool
    blockers: tuple[str, ...]
    active_line_count: int
    unavailable_line_count: int


@dataclass(frozen=True)
class HahitantsoaEventDraftPrerequisiteStatusItem:
    status: str
    label: str
    truth_present: bool
    marker_present: bool
    source_id: str | None
    recorded_at: datetime | None


@dataclass(frozen=True)
class HahitantsoaEventDraftPrerequisiteStatus:
    contract: HahitantsoaEventDraftPrerequisiteStatusItem
    deposit: HahitantsoaEventDraftPrerequisiteStatusItem
    ready_for_confirmation: bool


@dataclass(frozen=True)
class HahitantsoaEventDraftAmendmentPreflight:
    event_draft_id: str
    public_reference: str
    status: str
    can_amend: bool
    blockers: tuple[str, ...]
    active_line_count: int


@dataclass(frozen=True)
class HahitantsoaEventDraftAmendmentRequestAvailabilityLinePreview:
    amendment_request_line_id: str
    quantity: int
    inventory_item_id: str
    inventory_item_name: str
    inventory_item_kind: str
    status: str
    conflict_count: int


@dataclass(frozen=True)
class HahitantsoaEventDraftAmendmentRequestAvailabilityPreview:
    amendment_request_id: str
    event_draft_id: str
    public_reference: str
    status: str
    start_at: datetime
    end_at: datetime
    line_count: int
    available_line_count: int
    unavailable_line_count: int
    lines: tuple[HahitantsoaEventDraftAmendmentRequestAvailabilityLinePreview, ...]


@dataclass(frozen=True)
class HahitantsoaEventDraftConfirmationResult:
    event_draft: HahitantsoaEventDraft
    blocked_item_count: int


@dataclass(frozen=True)
class HahitantsoaEventDraftAmendmentRequestResult:
    amendment_request: HahitantsoaEventDraftAmendmentRequest


def apply_hahitantsoa_event_draft_amendment_request(
    *,
    event_draft: HahitantsoaEventDraft,
    amendment_request: HahitantsoaEventDraftAmendmentRequest,
    actor: object | None,
) -> HahitantsoaEventDraftAmendmentRequestResult:
    """Apply one amendment atomically and create its immutable document artifact."""
    from apps.reservations.periods import validate_reservation_period

    capture_reservation_sensitive_actor_attribution(actor=actor)
    with transaction.atomic():
        locked_event_draft = _get_locked_hahitantsoa_event_draft(event_draft=event_draft)
        locked_request = (
            HahitantsoaEventDraftAmendmentRequest.objects.select_for_update()
            .prefetch_related("lines__inventory_item")
            .get(pk=amendment_request.pk, event_draft=locked_event_draft)
        )
        if locked_request.status == "applied":
            return HahitantsoaEventDraftAmendmentRequestResult(amendment_request=locked_request)
        if locked_event_draft.contract_revision_proposals.exists():
            raise ReservationLifecycleStateError(
                "Un avenant versionné doit être proposé et signé avant application.",
                code="signed_amendment_required",
            )
        if not _is_confirmed(event_draft=locked_event_draft):
            raise ReservationLifecycleStateError(
                "Hahitantsoa event draft amendment application preflight failed: "
                "draft_not_confirmed_for_amendment",
                code="draft_not_confirmed_for_amendment",
            )
        if locked_request.changed_start_at is not None or locked_request.changed_end_at is not None:
            raise ReservationLifecycleStateError(
                "Les dates du dossier ne peuvent pas être modifiées par avenant.",
                code="amendment_date_change_forbidden",
            )
        if (
            locked_event_draft.logistics_events.filter(
                status__in=("dispatched", "completed")
            ).exists()
            or locked_event_draft.return_operations.exists()
            or locked_event_draft.billing_invoices.exists()
            or HahitantsoaEventCloseout.objects.filter(event_draft=locked_event_draft).exists()
        ):
            raise ReservationLifecycleStateError(
                "An event with dispatched or completed logistics requires a corrective workflow.",
                code="amendment_operationally_locked",
            )
        preflight = get_hahitantsoa_event_draft_amendment_preflight(event_draft=locked_event_draft)
        if not preflight.can_amend:
            raise ReservationLifecycleStateError(
                "Hahitantsoa event draft amendment application preflight failed: "
                + ", ".join(preflight.blockers),
                code=preflight.blockers[0] if preflight.blockers else "amendment_not_allowed",
            )
        source_contract = (
            _contract_truth_documents(event_draft=locked_event_draft)
            .order_by("-created_at", "-id")
            .first()
        )
        if source_contract is None:
            raise ReservationLifecycleStateError(
                "A generated contract is required before applying an amendment.",
                code="missing_contract_document",
            )

        start_at = locked_request.changed_start_at or locked_event_draft.start_at
        end_at = locked_request.changed_end_at or locked_event_draft.end_at
        try:
            validate_reservation_period(start_at=start_at, end_at=end_at)
        except ValueError as error:
            raise ReservationLifecycleStateError(
                str(error), code="invalid_amendment_period"
            ) from error

        target_venue_name = locked_request.changed_venue_name or locked_event_draft.venue_name
        target_venue_key = normalize_hahitantsoa_venue_key(target_venue_name)
        _lock_hahitantsoa_venue(venue_key=target_venue_key)
        if _venue_has_confirmed_overlap(
            venue_key=target_venue_key,
            start_at=start_at,
            end_at=end_at,
            exclude_id=locked_event_draft.pk,
        ):
            raise ReservationLifecycleStateError(
                "Le lieu est déjà réservé pour la période modifiée.",
                code="amendment_venue_unavailable",
            )

        target_rental_type = locked_request.changed_rental_type or locked_event_draft.rental_type
        requested_lines = list(locked_request.lines.filter(is_deleted=False))
        now = timezone.now()

        # F10: If explicitly switching to bare rental, material lines must be empty and cleared
        if locked_request.changed_rental_type == "bare":
            if requested_lines:
                raise ReservationLifecycleStateError(
                    "Location nue ne peut contenir aucun article.",
                    code="bare_rental_lines_forbidden",
                )
            active_lines = ()
            locked_event_draft.lines.filter(is_deleted=False).update(
                is_deleted=True,
                deleted_at=now,
                updated_by=actor,
                updated_at=now,
            )
        elif requested_lines:
            item_ids = {line.inventory_item_id for line in requested_lines}
            locked_items = {
                item.id: item
                for item in InventoryItem.objects.select_for_update()
                .filter(id__in=item_ids)
                .order_by("id")
            }
            for line in requested_lines:
                if line.inventory_item_id not in locked_items:
                    raise ReservationLifecycleStateError(
                        "An amendment item is no longer available.", code="amendment_item_missing"
                    )
                item = locked_items[line.inventory_item_id]
                if not item.is_active or item.is_deleted:
                    raise ReservationLifecycleStateError(
                        f"Article indisponible pour la période modifiée: {item.name}.",
                        code="amendment_unavailable",
                    )
                if not is_inventory_item_available(
                    inventory_item=item,
                    start_at=start_at,
                    end_at=end_at,
                    requested_quantity=line.quantity,
                    exclude_owner=("hahitantsoa", locked_event_draft.pk),
                ):
                    raise ReservationLifecycleStateError(
                        f"Article indisponible pour la période modifiée: {item.name}.",
                        code="amendment_unavailable",
                    )
            active_lines = tuple(requested_lines)
        else:
            active_lines = _locked_active_hahitantsoa_event_draft_lines(
                event_draft=locked_event_draft
            )
        # Date-only amendments also require a fresh capacity check under item locks.
        if not requested_lines and active_lines:
            from apps.inventory.quantity_availability import quantitative_availability_enabled

            if quantitative_availability_enabled():
                locked_items = {
                    item.pk: item
                    for item in _lock_inventory_items_for_active_lines(active_lines=active_lines)
                }
                for line in active_lines:
                    if not is_inventory_item_available(
                        inventory_item=locked_items[line.inventory_item_id],
                        start_at=start_at,
                        end_at=end_at,
                        requested_quantity=line.quantity,
                        exclude_owner=("hahitantsoa", locked_event_draft.pk),
                    ):
                        raise ReservationLifecycleStateError(
                            "Article indisponible pour la période modifiée.",
                            code="amendment_unavailable",
                        )
        if target_rental_type == "logistics" and not active_lines:
            raise ReservationLifecycleStateError(
                "An amendment for logistics rental must keep at least one article.",
                code="empty_amendment_lines",
            )

        previous = (
            HahitantsoaEventDraftAmendmentRequest.objects.filter(
                event_draft=locked_event_draft, status="applied"
            )
            .order_by("-amendment_sequence")
            .first()
        )
        sequence = (
            previous.amendment_sequence if previous and previous.amendment_sequence else 0
        ) + 1
        locked_event_draft.start_at = start_at
        locked_event_draft.end_at = end_at
        for field in (
            "changed_event_name",
            "changed_event_type",
            "changed_rental_type",
            "changed_space_rental_amount",
            "changed_duration_option",
            "changed_guest_count",
            "changed_venue_name",
            "changed_location_details",
            "changed_notes",
        ):
            value = getattr(locked_request, field, None)
            if value is not None and value != "":
                setattr(locked_event_draft, field.removeprefix("changed_"), value)

        # F11: Explicitly clear or update service_notes when changed_service_notes is specified
        if locked_request.changed_service_notes is not None:
            locked_event_draft.service_notes = locked_request.changed_service_notes

        # Recalculate the venue price when duration or guests change, unless negotiated.
        guest_count_changed = locked_request.changed_guest_count is not None
        needs_repricing = locked_request.changed_duration_option or guest_count_changed
        if needs_repricing and locked_request.changed_space_rental_amount is None:
            locked_event_draft.space_rental_amount = calculate_space_rental_amount(
                terms=get_hahitantsoa_commercial_terms(),
                guest_count=locked_event_draft.guest_count,
                duration_option=locked_event_draft.duration_option,
            )
        locked_event_draft.updated_by = actor
        try:
            locked_event_draft.full_clean()
        except ValidationError as error:
            field_errors = getattr(error, "message_dict", {})
            messages = field_errors.get("event_type", error.messages)
            message = messages[0] if messages else "Invalid amendment data."
            raise ReservationLifecycleStateError(
                message,
                code="invalid_amendment_data",
            ) from error
        locked_event_draft.save()

        if locked_request.changed_rental_type != "bare" and requested_lines:
            requested_item_ids = {line.inventory_item_id for line in active_lines}
            locked_event_draft.lines.filter(is_deleted=False).exclude(
                inventory_item_id__in=requested_item_ids
            ).update(is_deleted=True, deleted_at=now, updated_by=actor, updated_at=now)
            existing_lines_by_item_id = {
                line.inventory_item_id: line for line in locked_event_draft.lines.all()
            }
            for line in active_lines:
                existing_line = existing_lines_by_item_id.get(line.inventory_item_id)
                if existing_line is None:
                    unit_price = (
                        getattr(line.inventory_item, "rental_price", None)
                        or getattr(line.inventory_item, "rental_price_per_day", None)
                        or Decimal("0.00")
                    )
                    HahitantsoaEventDraftLine.objects.create(
                        event_draft=locked_event_draft,
                        inventory_item=line.inventory_item,
                        quantity=line.quantity,
                        unit_rental_price=unit_price,
                        notes=line.notes,
                        created_by=actor,
                        updated_by=actor,
                    )
                else:
                    existing_line.quantity = line.quantity
                    existing_line.notes = line.notes
                    # ponytail: preserve existing contractual unit price (F12)
                    existing_line.is_deleted = False
                    existing_line.deleted_at = None
                    existing_line.updated_by = actor
                    existing_line.save(
                        update_fields=[
                            "quantity",
                            "notes",
                            "is_deleted",
                            "deleted_at",
                            "updated_by",
                            "updated_at",
                        ]
                    )

        recalculate_hahitantsoa_event_draft_totals(event_draft=locked_event_draft)
        _replace_hahitantsoa_availability_blocks(
            event_draft=locked_event_draft,
            lines=active_lines,
            start_at=start_at,
            end_at=end_at,
            actor=actor,
        )

        document = create_document_instance_from_hahitantsoa_event_draft(
            event_draft=locked_event_draft,
            template_key="hahitantsoa.contract_amendment.v1",
            actor=actor,
            notes=f"Avenant {sequence}: {locked_request.reason}. {locked_request.notes}".strip(),
            amendment_sequence=sequence,
            amendment_source_document_id=source_contract.id,
        )
        document = generate_hahitantsoa_event_draft_document_instance_html(
            event_draft=locked_event_draft, document_instance_id=document.id, actor=actor
        )
        document = generate_document_instance_pdf(document_instance=document, actor=actor)
        revise_hahitantsoa_preparation_document_for_amendment(
            event_draft=locked_event_draft,
            actor=actor,
            amendment_sequence=sequence,
            amendment_document_id=document.id,
        )
        locked_request.status = "applied"
        locked_request.amendment_sequence = sequence
        locked_request.document_instance_id = document.id
        locked_request.source_contract_document_id = source_contract.id
        locked_request.applied_at = timezone.now()
        locked_request.applied_by = actor
        locked_request.updated_by = actor
        locked_request.save()
        record_audit_event_on_commit(
            actor=actor,
            action="hahitantsoa.event_draft.amendment_request.applied",
            target_type="hahitantsoa_event_draft_amendment_request",
            target_id=str(locked_request.id),
            metadata={
                "event_draft_id": str(locked_event_draft.id),
                "document_instance_id": str(document.id),
                "amendment_sequence": sequence,
            },
        )
        return HahitantsoaEventDraftAmendmentRequestResult(amendment_request=locked_request)


def get_hahitantsoa_shared_availability_item_previews(
    *,
    start_at: datetime,
    end_at: datetime,
) -> tuple[HahitantsoaSharedAvailabilityItemPreview, ...]:
    period = make_reservation_period(start_at=start_at, end_at=end_at)
    items = tuple(
        _get_available_hahitantsoa_shared_inventory_items_for_period(
            start_at=period.start_at,
            end_at=period.end_at,
        )
    )
    from apps.inventory.quantity_availability import quantitative_availability_enabled
    from apps.inventory.stock_selectors import inventory_stock_summaries

    summaries = (
        inventory_stock_summaries(items, start_at=period.start_at, end_at=period.end_at)
        if quantitative_availability_enabled()
        else {}
    )
    return tuple(
        HahitantsoaSharedAvailabilityItemPreview(
            inventory_item=item,
            period=period,
            status="available",
            available_quantity=summaries.get(item.pk, {}).get("available_stock"),
        )
        for item in items
        if not summaries or summaries[item.pk]["available_stock"] > 0
    )


def _build_hahitantsoa_event_draft_line_preview(
    *,
    preview: ReservationItemPreview,
    line,
) -> HahitantsoaEventDraftAvailabilityLinePreview:
    return HahitantsoaEventDraftAvailabilityLinePreview(
        event_draft_line_id=str(line.id),
        quantity=line.quantity,
        inventory_item_id=str(line.inventory_item.id),
        inventory_item_name=line.inventory_item.name,
        inventory_item_kind=line.inventory_item.kind,
        status=preview.status.value,
        conflict_count=len(preview.conflicts),
    )


def _build_hahitantsoa_event_draft_amendment_request_line_preview(
    *,
    preview: ReservationItemPreview,
    line: HahitantsoaEventDraftAmendmentRequestLine,
) -> HahitantsoaEventDraftAmendmentRequestAvailabilityLinePreview:
    return HahitantsoaEventDraftAmendmentRequestAvailabilityLinePreview(
        amendment_request_line_id=str(line.id),
        quantity=line.quantity,
        inventory_item_id=str(line.inventory_item.id),
        inventory_item_name=line.inventory_item.name,
        inventory_item_kind=line.inventory_item.kind,
        status=preview.status.value,
        conflict_count=len(preview.conflicts),
    )


def get_hahitantsoa_event_draft_availability_preview(
    *,
    event_draft: HahitantsoaEventDraft,
) -> HahitantsoaEventDraftAvailabilityPreview:
    period = make_reservation_period(start_at=event_draft.start_at, end_at=event_draft.end_at)
    lines = tuple(
        event_draft.lines.filter(is_deleted=False)
        .select_related("inventory_item")
        .order_by("created_at", "id")
    )
    line_previews = tuple(
        _build_hahitantsoa_event_draft_line_preview(
            line=line,
            preview=preview_reservation_item_request(
                inventory_item=line.inventory_item,
                inventory_item_kind=line.inventory_item.kind,
                start_at=period.start_at,
                end_at=period.end_at,
                requested_quantity=line.quantity,
                exclude_owner=("hahitantsoa", event_draft.pk),
            ),
        )
        for line in lines
    )
    available_line_count = sum(1 for line in line_previews if line.status == "available")
    unavailable_line_count = len(line_previews) - available_line_count

    return HahitantsoaEventDraftAvailabilityPreview(
        event_draft_id=str(event_draft.id),
        public_reference=event_draft.public_reference,
        start_at=period.start_at,
        end_at=period.end_at,
        line_count=len(line_previews),
        available_line_count=available_line_count,
        unavailable_line_count=unavailable_line_count,
        lines=line_previews,
    )


def get_hahitantsoa_event_draft_amendment_request_availability_preview(
    *,
    amendment_request: HahitantsoaEventDraftAmendmentRequest,
) -> HahitantsoaEventDraftAmendmentRequestAvailabilityPreview:
    event_draft = amendment_request.event_draft
    period = make_reservation_period(start_at=event_draft.start_at, end_at=event_draft.end_at)
    lines = tuple(
        amendment_request.lines.filter(is_deleted=False)
        .select_related("inventory_item")
        .order_by("created_at", "id")
    )
    line_previews = tuple(
        _build_hahitantsoa_event_draft_amendment_request_line_preview(
            line=line,
            preview=preview_reservation_item_request(
                inventory_item=line.inventory_item,
                inventory_item_kind=line.inventory_item.kind,
                start_at=period.start_at,
                end_at=period.end_at,
                requested_quantity=line.quantity,
                exclude_owner=("hahitantsoa", event_draft.pk),
            ),
        )
        for line in lines
    )
    available_line_count = sum(1 for line in line_previews if line.status == "available")
    unavailable_line_count = len(line_previews) - available_line_count

    return HahitantsoaEventDraftAmendmentRequestAvailabilityPreview(
        amendment_request_id=str(amendment_request.id),
        event_draft_id=str(event_draft.id),
        public_reference=event_draft.public_reference,
        status=amendment_request.status,
        start_at=period.start_at,
        end_at=period.end_at,
        line_count=len(line_previews),
        available_line_count=available_line_count,
        unavailable_line_count=unavailable_line_count,
        lines=line_previews,
    )


def _append_blocker(*, blockers: list[str], blocker: str) -> None:
    if blocker not in blockers:
        blockers.append(blocker)


def _is_contract_signed(*, event_draft: HahitantsoaEventDraft) -> bool:
    return (
        event_draft.contract_signed_at is not None and event_draft.contract_signed_by_id is not None
    )


def _is_required_deposit_received(*, event_draft: HahitantsoaEventDraft) -> bool:
    return (
        event_draft.required_deposit_received_at is not None
        and event_draft.required_deposit_received_by_id is not None
    )


def _contract_truth_documents(
    *,
    event_draft: HahitantsoaEventDraft,
):
    return DocumentInstance.objects.filter(
        hahitantsoa_event_draft=event_draft,
        template_key=HAHITANTSOA_CONTRACT_TEMPLATE_KEY,
        status__in=(
            DocumentInstanceStatus.GENERATED,
            DocumentInstanceStatus.ISSUED,
        ),
    ).order_by("created_at", "id")


def _has_contract_document_truth(
    *,
    event_draft: HahitantsoaEventDraft,
) -> bool:
    return _contract_truth_documents(event_draft=event_draft).exists()


def _lock_contract_truth_documents(
    *,
    event_draft: HahitantsoaEventDraft,
) -> tuple[DocumentInstance, ...]:
    return tuple(_contract_truth_documents(event_draft=event_draft).select_for_update())


def _has_signed_contract_truth(*, event_draft: HahitantsoaEventDraft) -> bool:
    return _is_contract_signed(event_draft=event_draft) and _has_contract_document_truth(
        event_draft=event_draft
    )


def _confirmed_required_deposit_payments(
    *,
    event_draft: HahitantsoaEventDraft,
):
    return Payment.objects.filter(
        hahitantsoa_event_draft=event_draft,
        payment_kind=PaymentKind.DEPOSIT,
        payment_status__in=CONFIRMED_PAYMENT_STATUS_VALUES,
    ).order_by("created_at", "id")


def _has_confirmed_required_deposit_payment(
    *,
    event_draft: HahitantsoaEventDraft,
) -> bool:
    payments = _confirmed_required_deposit_payments(event_draft=event_draft)
    if event_draft.required_deposit_amount <= Decimal("0"):
        return payments.exists()
    confirmed_amount = sum((payment.amount for payment in payments), Decimal("0"))
    return confirmed_amount >= event_draft.required_deposit_amount


def _lock_confirmed_required_deposit_payments(
    *,
    event_draft: HahitantsoaEventDraft,
) -> tuple[Payment, ...]:
    return tuple(_confirmed_required_deposit_payments(event_draft=event_draft).select_for_update())


def _build_prerequisite_status_item(
    *,
    truth_present: bool,
    marker_present: bool,
    source_id,
    recorded_at: datetime | None,
    satisfied_label: str,
    stale_marker_label: str,
    missing_label: str,
) -> HahitantsoaEventDraftPrerequisiteStatusItem:
    if truth_present:
        return HahitantsoaEventDraftPrerequisiteStatusItem(
            status="satisfied",
            label=satisfied_label,
            truth_present=True,
            marker_present=marker_present,
            source_id=str(source_id) if source_id is not None else None,
            recorded_at=recorded_at,
        )

    if marker_present:
        return HahitantsoaEventDraftPrerequisiteStatusItem(
            status="missing",
            label=stale_marker_label,
            truth_present=False,
            marker_present=True,
            source_id=None,
            recorded_at=recorded_at,
        )

    return HahitantsoaEventDraftPrerequisiteStatusItem(
        status="missing",
        label=missing_label,
        truth_present=False,
        marker_present=False,
        source_id=None,
        recorded_at=None,
    )


def get_hahitantsoa_event_draft_prerequisite_status(
    *,
    event_draft: HahitantsoaEventDraft,
) -> HahitantsoaEventDraftPrerequisiteStatus:
    contract_document = (
        _contract_truth_documents(event_draft=event_draft).order_by("-created_at", "-id").first()
    )
    deposit_payment = (
        _confirmed_required_deposit_payments(event_draft=event_draft)
        .order_by("-paid_at", "-created_at", "-id")
        .first()
    )

    contract_status = _build_prerequisite_status_item(
        truth_present=contract_document is not None
        and _is_contract_signed(event_draft=event_draft),
        marker_present=_is_contract_signed(event_draft=event_draft),
        source_id=getattr(contract_document, "id", None),
        recorded_at=(
            contract_document.created_at
            if contract_document is not None
            else event_draft.contract_signed_at
        ),
        satisfied_label="Signed contract is linked to this event draft.",
        stale_marker_label="Contract marker is present, but durable contract truth is missing.",
        missing_label="Generated contract truth is missing.",
    )
    deposit_status = _build_prerequisite_status_item(
        truth_present=_has_confirmed_required_deposit_payment(event_draft=event_draft),
        marker_present=_is_required_deposit_received(event_draft=event_draft),
        source_id=getattr(deposit_payment, "id", None),
        recorded_at=(
            (deposit_payment.paid_at or deposit_payment.confirmed_at)
            if deposit_payment is not None
            else event_draft.required_deposit_received_at
        ),
        satisfied_label="Confirmed deposit payment is linked to this event draft.",
        stale_marker_label="Deposit marker is present, but durable payment truth is missing.",
        missing_label="Confirmed deposit payment truth is missing.",
    )

    return HahitantsoaEventDraftPrerequisiteStatus(
        contract=contract_status,
        deposit=deposit_status,
        ready_for_confirmation=contract_status.truth_present and deposit_status.truth_present,
    )


def _active_hahitantsoa_event_draft_lines(
    *,
    event_draft: HahitantsoaEventDraft,
) -> tuple:
    return tuple(
        event_draft.lines.filter(is_deleted=False)
        .select_related("inventory_item")
        .order_by("created_at", "id")
    )


def _locked_active_hahitantsoa_event_draft_lines(
    *,
    event_draft: HahitantsoaEventDraft,
) -> tuple:
    return tuple(
        event_draft.lines.filter(is_deleted=False)
        .select_related("inventory_item")
        .select_for_update(of=("self",))
        .order_by("created_at", "id")
    )


def _is_confirmed(*, event_draft: HahitantsoaEventDraft) -> bool:
    return (
        event_draft.status == "confirmed"
        and event_draft.confirmed_at is not None
        and event_draft.confirmed_by_id is not None
    )


def _availability_revalidation_failed(
    *,
    event_draft: HahitantsoaEventDraft,
    active_lines: tuple,
) -> bool:
    for line in active_lines:
        if not line.inventory_item.is_active or line.inventory_item.is_deleted:
            return True

        preview = preview_reservation_item_request(
            inventory_item=line.inventory_item,
            inventory_item_kind=line.inventory_item.kind,
            start_at=event_draft.start_at,
            end_at=event_draft.end_at,
            requested_quantity=line.quantity,
        )
        if preview.status != "available":
            return True

    return False


def _get_locked_hahitantsoa_event_draft(
    *,
    event_draft: HahitantsoaEventDraft,
) -> HahitantsoaEventDraft:
    return HahitantsoaEventDraft.objects.select_for_update().get(pk=event_draft.pk)


def _assert_active_draft_state(*, event_draft: HahitantsoaEventDraft) -> None:
    if event_draft.is_deleted:
        raise ReservationLifecycleStateError(
            "Hahitantsoa event draft must not be soft-deleted.",
            code="soft_deleted_draft",
        )

    if event_draft.status != "draft":
        raise ReservationLifecycleStateError(
            "Hahitantsoa event draft must remain in draft state.",
            code="draft_not_in_draft_state",
        )

    if event_draft.confirmed_at is not None or event_draft.confirmed_by_id is not None:
        raise ReservationLifecycleStateError(
            "Hahitantsoa event draft already carries confirmation metadata.",
            code="draft_has_confirmation_metadata",
        )


def assert_hahitantsoa_event_draft_mutable(*, event_draft: HahitantsoaEventDraft) -> None:
    if _is_confirmed(event_draft=event_draft):
        raise ReservationLifecycleStateError(
            "Confirmed Hahitantsoa event drafts are immutable until amendment workflow exists.",
            code="confirmed_draft_is_immutable",
        )
    if event_draft.status == HahitantsoaEventDraftStatus.CANCELLED:
        raise ReservationLifecycleStateError(
            "Un événement annulé ne peut plus être modifié.",
            code="cancelled_draft_is_immutable",
        )


def get_hahitantsoa_event_draft_amendment_preflight(
    *,
    event_draft: HahitantsoaEventDraft,
    corrective: bool = False,
) -> HahitantsoaEventDraftAmendmentPreflight:
    active_line_count = len(_active_hahitantsoa_event_draft_lines(event_draft=event_draft))
    blockers: list[str] = []

    signed_versioned_draft = (
        not corrective
        and event_draft.status == "draft"
        and _is_contract_signed(event_draft=event_draft)
        and event_draft.contract_revision_proposals.exists()
    )
    if not _is_confirmed(event_draft=event_draft) and not signed_versioned_draft:
        blockers.append("draft_not_confirmed_for_amendment")
    else:
        from apps.hahitantsoa.closeout import is_hahitantsoa_event_closed

        if is_hahitantsoa_event_closed(event_draft.pk):
            blockers.append("event_already_closed")
        deadline = event_draft.end_at if corrective else event_draft.start_at
        if timezone.localdate() > timezone.localtime(deadline).date():
            blockers.append("amendment_deadline_passed")

    return HahitantsoaEventDraftAmendmentPreflight(
        event_draft_id=str(event_draft.id),
        public_reference=event_draft.public_reference,
        status=event_draft.status,
        can_amend=not blockers,
        blockers=tuple(blockers),
        active_line_count=active_line_count,
    )


def create_hahitantsoa_event_draft_amendment_request(
    *,
    event_draft: HahitantsoaEventDraft,
    actor: object | None,
    reason: str = "",
    notes: str = "",
    changed_start_at=None,
    changed_end_at=None,
    changed_event_name: str = "",
    changed_event_type: str = "",
    changed_rental_type: str = "",
    changed_duration_option: str = "",
    changed_guest_count=None,
    changed_space_rental_amount=None,
    changed_venue_name: str = "",
    changed_location_details: str = "",
    changed_service_notes: str | None = None,
    changed_notes: str = "",
    corrective: bool = False,
) -> HahitantsoaEventDraftAmendmentRequestResult:
    capture_reservation_sensitive_actor_attribution(actor=actor)

    with transaction.atomic():
        locked_event_draft = _get_locked_hahitantsoa_event_draft(event_draft=event_draft)

        if changed_start_at is not None or changed_end_at is not None:
            raise ReservationLifecycleStateError(
                "Les dates du dossier ne peuvent pas être modifiées par avenant.",
                code="amendment_date_change_forbidden",
            )

        if locked_event_draft.is_deleted:
            raise ReservationLifecycleStateError(
                "Hahitantsoa event draft must not be soft-deleted.",
                code="soft_deleted_draft",
            )

        preflight = get_hahitantsoa_event_draft_amendment_preflight(
            event_draft=locked_event_draft, corrective=corrective
        )
        if not preflight.can_amend:
            raise ReservationLifecycleStateError(
                "Hahitantsoa event draft amendment request preflight failed: "
                + ", ".join(preflight.blockers),
                code=preflight.blockers[0] if preflight.blockers else "amendment_not_allowed",
            )

        amendment_request = HahitantsoaEventDraftAmendmentRequest(
            event_draft=locked_event_draft,
            reason=reason,
            notes=notes,
            changed_start_at=changed_start_at,
            changed_end_at=changed_end_at,
            changed_event_name=changed_event_name,
            changed_event_type=changed_event_type,
            changed_rental_type=changed_rental_type,
            changed_duration_option=changed_duration_option,
            changed_guest_count=changed_guest_count,
            changed_space_rental_amount=changed_space_rental_amount,
            changed_venue_name=changed_venue_name,
            changed_location_details=changed_location_details,
            changed_service_notes=changed_service_notes,
            changed_notes=changed_notes,
            created_by=actor,
        )
        amendment_request.full_clean()
        amendment_request.save()

        record_audit_event_on_commit(
            actor=actor,
            action="hahitantsoa.event_draft.amendment_request.created",
            target_type="hahitantsoa_event_draft_amendment_request",
            target_id=str(amendment_request.id),
            metadata={
                "event_draft_id": str(locked_event_draft.id),
                "status": amendment_request.status,
            },
        )

        return HahitantsoaEventDraftAmendmentRequestResult(amendment_request=amendment_request)


def _lock_inventory_items_for_active_lines(*, active_lines: tuple) -> tuple[InventoryItem, ...]:
    inventory_item_ids = sorted({line.inventory_item_id for line in active_lines})
    return tuple(
        InventoryItem.objects.select_for_update().filter(id__in=inventory_item_ids).order_by("id")
    )


def _create_confirmation_inventory_blocks(
    *,
    event_draft: HahitantsoaEventDraft,
    active_lines: tuple,
) -> tuple[InventoryAvailability, ...]:
    blocked_periods: list[InventoryAvailability] = []

    for line in active_lines:
        blocked_periods.append(
            InventoryAvailability.objects.create(
                inventory_item=line.inventory_item,
                hahitantsoa_event_draft=event_draft,
                status=InventoryAvailabilityStatus.RESERVED,
                start_at=event_draft.start_at,
                end_at=event_draft.end_at,
                notes=f"Confirmed Hahitantsoa event draft {event_draft.public_reference}.",
            )
        )

    return tuple(blocked_periods)


def _persist_hahitantsoa_event_draft_confirmation(
    *,
    event_draft: HahitantsoaEventDraft,
    actor: object,
) -> HahitantsoaEventDraft:
    attributed_at = timezone.now()
    event_draft.status = "confirmed"
    event_draft.confirmed_at = attributed_at
    event_draft.confirmed_by_id = actor.pk
    event_draft.updated_by = actor
    event_draft.save(
        update_fields=[
            "status",
            "confirmed_at",
            "confirmed_by",
            "updated_by",
            "updated_at",
        ]
    )
    return event_draft


def mark_hahitantsoa_event_draft_required_deposit_received(
    *,
    event_draft: HahitantsoaEventDraft,
    actor: object | None,
    auto_confirm: bool = False,
) -> HahitantsoaEventDraft:
    """Record the confirmed deposit and complete confirmation atomically."""
    capture_reservation_sensitive_actor_attribution(actor=actor)
    with transaction.atomic():
        locked_event_draft = _get_locked_hahitantsoa_event_draft(event_draft=event_draft)
        _assert_active_draft_state(event_draft=locked_event_draft)
        if not _is_contract_signed(event_draft=locked_event_draft):
            raise ReservationLifecycleStateError(
                "Le contrat doit être signé avant tout enregistrement de paiement.",
                code="contract_signature_required_before_payment",
            )
        locked_payments = _lock_confirmed_required_deposit_payments(event_draft=locked_event_draft)
        confirmed_amount = sum((payment.amount for payment in locked_payments), Decimal("0"))
        if not locked_payments:
            raise ReservationLifecycleStateError(
                "Hahitantsoa event draft must have its required deposit fully confirmed.",
                code="required_deposit_payment_truth_missing",
            )
        if locked_event_draft.total_amount > Decimal(
            "0"
        ) and locked_event_draft.required_deposit_amount <= Decimal("0"):
            raise ReservationLifecycleStateError(
                "Le montant du versement contractuel requis doit être strictement positif.",
                code="required_deposit_amount_missing",
            )
        if (
            locked_event_draft.required_deposit_amount > Decimal("0")
            and confirmed_amount < locked_event_draft.required_deposit_amount
        ):
            raise ReservationLifecycleStateError(
                "Hahitantsoa event draft must have its required deposit fully confirmed.",
                code="required_deposit_payment_truth_missing",
            )
        if _is_required_deposit_received(event_draft=locked_event_draft):
            return locked_event_draft
        contract_docs = _lock_contract_truth_documents(event_draft=locked_event_draft)
        if (
            contract_docs
            and contract_docs[-1].valid_until is not None
            and contract_docs[-1].valid_until < timezone.now()
        ):
            raise ReservationLifecyclePrerequisiteError(
                "Le délai de validité du contrat est expiré.",
                code="contract_expired",
            )
        now = timezone.now()
        locked_event_draft.required_deposit_received_at = now
        locked_event_draft.required_deposit_received_by_id = actor.pk
        locked_event_draft.updated_by = actor
        locked_event_draft.save(
            update_fields=[
                "required_deposit_received_at",
                "required_deposit_received_by",
                "updated_by",
                "updated_at",
            ]
        )
        if auto_confirm and _has_signed_contract_truth(event_draft=locked_event_draft):
            return confirm_hahitantsoa_event_draft(
                event_draft=locked_event_draft,
                actor=actor,
            ).event_draft
        return locked_event_draft


def mark_hahitantsoa_event_draft_contract_signed(
    *,
    event_draft: HahitantsoaEventDraft,
    actor: object | None,
) -> HahitantsoaEventDraft:
    """Record an explicit contract-signature action after a generated contract exists."""
    attribution = capture_reservation_sensitive_actor_attribution(actor=actor)
    with transaction.atomic():
        locked_event_draft = _get_locked_hahitantsoa_event_draft(event_draft=event_draft)
        _assert_active_draft_state(event_draft=locked_event_draft)
        contract_docs = _lock_contract_truth_documents(event_draft=locked_event_draft)
        if not contract_docs:
            raise ReservationLifecyclePrerequisiteError(
                "Hahitantsoa event draft must have a generated contract before it can be signed.",
                code="missing_contract_document_truth",
            )
        latest_contract = contract_docs[-1]
        from apps.documents.contract_revision_application import require_bound_initial_application

        try:
            require_bound_initial_application(
                scope="hahitantsoa", draft=locked_event_draft, document=latest_contract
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
        if _is_contract_signed(event_draft=locked_event_draft):
            return locked_event_draft
        locked_event_draft.contract_signed_at = attribution.attributed_at
        locked_event_draft.contract_signed_by_id = attribution.actor_id
        locked_event_draft.updated_by_id = attribution.actor_id
        locked_event_draft.save(
            update_fields=[
                "contract_signed_at",
                "contract_signed_by",
                "updated_by",
                "updated_at",
            ]
        )
        return locked_event_draft


def _schedule_confirmation_success_audit(
    *,
    event_draft: HahitantsoaEventDraft,
    actor: object | None,
    blocked_item_count: int,
) -> None:
    record_audit_event_on_commit(
        actor=actor,
        action="hahitantsoa.event_draft.confirmed",
        target_type="hahitantsoa_event_draft",
        target_id=str(event_draft.id),
        metadata={"blocked_item_count": blocked_item_count},
    )


def get_hahitantsoa_event_draft_confirmation_preflight(
    *,
    event_draft: HahitantsoaEventDraft,
) -> HahitantsoaEventDraftConfirmationPreflight:
    blockers: list[str] = []

    if event_draft.is_deleted:
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
        )

    if event_draft.status != "draft":
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
        )

    if _venue_has_confirmed_overlap(
        venue_key=event_draft.venue_key,
        start_at=event_draft.start_at,
        end_at=event_draft.end_at,
        exclude_id=event_draft.pk,
    ):
        _append_blocker(blockers=blockers, blocker=HAHITANTSOA_CONFIRMATION_BLOCKER_VENUE_CONFLICT)

    customer = event_draft.customer
    if (not customer.is_active) or customer.is_deleted:
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
        )

    active_lines = _active_hahitantsoa_event_draft_lines(event_draft=event_draft)
    if event_draft.rental_type == "logistics" and not active_lines:
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
        )
        return HahitantsoaEventDraftConfirmationPreflight(
            event_draft_id=str(event_draft.id),
            public_reference=event_draft.public_reference,
            status=event_draft.status,
            can_confirm=not blockers,
            blockers=tuple(blockers),
            active_line_count=0,
            unavailable_line_count=0,
        )

    unavailable_line_count = 0
    for line in active_lines:
        inventory_item = line.inventory_item
        if not inventory_item.is_active or inventory_item.is_deleted:
            unavailable_line_count += 1
            _append_blocker(
                blockers=blockers,
                blocker=RESERVATION_CONFIRMATION_BLOCKER_ACTIVE_AVAILABILITY_CONFLICT,
            )
            continue

        preview = preview_reservation_item_request(
            inventory_item=inventory_item,
            inventory_item_kind=inventory_item.kind,
            start_at=event_draft.start_at,
            end_at=event_draft.end_at,
            requested_quantity=line.quantity,
        )
        if preview.status != "available":
            unavailable_line_count += 1
            _append_blocker(
                blockers=blockers,
                blocker=RESERVATION_CONFIRMATION_BLOCKER_ACTIVE_AVAILABILITY_CONFLICT,
            )

    if not _has_signed_contract_truth(event_draft=event_draft):
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_SIGNED_CONTRACT,
        )
        if _is_contract_signed(event_draft=event_draft) and not _has_contract_document_truth(
            event_draft=event_draft
        ):
            _append_blocker(
                blockers=blockers,
                blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
            )

    if not (
        _has_confirmed_required_deposit_payment(event_draft=event_draft)
        and _is_required_deposit_received(event_draft=event_draft)
    ):
        _append_blocker(
            blockers=blockers,
            blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DEPOSIT,
        )
        if _is_required_deposit_received(
            event_draft=event_draft
        ) and not _has_confirmed_required_deposit_payment(event_draft=event_draft):
            _append_blocker(
                blockers=blockers,
                blocker=RESERVATION_CONFIRMATION_BLOCKER_MISSING_REQUIRED_DATA,
            )

    return HahitantsoaEventDraftConfirmationPreflight(
        event_draft_id=str(event_draft.id),
        public_reference=event_draft.public_reference,
        status=event_draft.status,
        can_confirm=not blockers,
        blockers=tuple(blockers),
        active_line_count=len(active_lines),
        unavailable_line_count=unavailable_line_count,
    )


def confirm_hahitantsoa_event_draft(
    *,
    event_draft: HahitantsoaEventDraft,
    actor: object | None,
) -> HahitantsoaEventDraftConfirmationResult:
    capture_reservation_sensitive_actor_attribution(actor=actor)

    with transaction.atomic():
        locked_event_draft = _get_locked_hahitantsoa_event_draft(event_draft=event_draft)
        _assert_active_draft_state(event_draft=locked_event_draft)

        from apps.documents.preconfirmation_revision import has_active_preconfirmation_revision

        if has_active_preconfirmation_revision(
            scope="hahitantsoa", dossier_id=locked_event_draft.pk
        ):
            raise ReservationLifecycleStateError(
                "Une proposition de révision du contrat est en cours.",
                code="preconfirmation_revision_active",
            )
        _lock_hahitantsoa_venue(venue_key=locked_event_draft.venue_key)

        active_lines = _locked_active_hahitantsoa_event_draft_lines(event_draft=locked_event_draft)
        if locked_event_draft.rental_type == "logistics" and not active_lines:
            raise ReservationLifecycleStateError(
                "Hahitantsoa event draft must have at least one active line.",
                code="draft_has_no_active_lines",
            )

        if active_lines:
            _lock_inventory_items_for_active_lines(active_lines=active_lines)
        _lock_contract_truth_documents(event_draft=locked_event_draft)
        _lock_confirmed_required_deposit_payments(event_draft=locked_event_draft)

        preflight = get_hahitantsoa_event_draft_confirmation_preflight(
            event_draft=locked_event_draft
        )
        if not preflight.can_confirm:
            raise ReservationConfirmationPreflightError(
                "Hahitantsoa event draft confirmation preflight failed: "
                + ", ".join(preflight.blockers),
                blockers=preflight.blockers,
            )

        blocked_periods = (
            _create_confirmation_inventory_blocks(
                event_draft=locked_event_draft,
                active_lines=active_lines,
            )
            if active_lines
            else ()
        )
        confirmed_event_draft = _persist_hahitantsoa_event_draft_confirmation(
            event_draft=locked_event_draft,
            actor=actor,
        )

        competing_drafts = HahitantsoaEventDraft.objects.filter(
            venue_key=locked_event_draft.venue_key,
            status=HahitantsoaEventDraftStatus.DRAFT,
            is_deleted=False,
            start_at__lt=locked_event_draft.end_at,
            end_at__gt=locked_event_draft.start_at,
        ).exclude(pk=locked_event_draft.pk)

        for competing in competing_drafts:
            competing.status = HahitantsoaEventDraftStatus.ARCHIVED
            competing.updated_by = actor
            archive_note = (
                f"Dossier archivé automatiquement suite à la confirmation du dossier "
                f"{locked_event_draft.public_reference} sur le même lieu et créneau."
            )
            competing.notes = (
                f"{competing.notes}\n{archive_note}".strip() if competing.notes else archive_note
            )
            competing.save(update_fields=["status", "notes", "updated_by", "updated_at"])
            record_audit_event_on_commit(
                actor=actor,
                action="hahitantsoa.event_draft.auto_archived",
                target_type="hahitantsoa_event_draft",
                target_id=str(competing.id),
                metadata={
                    "confirmed_event_draft_id": str(locked_event_draft.id),
                    "venue_key": locked_event_draft.venue_key,
                },
            )

        from apps.documents.services import (
            create_document_instance_from_hahitantsoa_event_draft,
            generate_document_instance_pdf,
            generate_hahitantsoa_event_draft_document_instance_html,
        )

        discharge = (
            DocumentInstance.objects.filter(
                hahitantsoa_event_draft=confirmed_event_draft,
                template_key="hahitantsoa.liability_release.v1",
            )
            .order_by("created_at", "id")
            .first()
        )
        if discharge is None:
            discharge = create_document_instance_from_hahitantsoa_event_draft(
                event_draft=confirmed_event_draft,
                template_key="hahitantsoa.liability_release.v1",
                actor=actor,
                notes="Décharge générée automatiquement lors de la confirmation.",
            )
        if discharge.status == DocumentInstanceStatus.PREPARED:
            generate_hahitantsoa_event_draft_document_instance_html(
                event_draft=confirmed_event_draft,
                document_instance_id=discharge.id,
                actor=actor,
            )
        if discharge.pdf_storage_path is None:
            generate_document_instance_pdf(document_instance=discharge, actor=actor)

        from apps.documents.services import ensure_hahitantsoa_preparation_document

        ensure_hahitantsoa_preparation_document(event_draft=confirmed_event_draft, actor=actor)
        _schedule_confirmation_success_audit(
            event_draft=confirmed_event_draft,
            actor=actor,
            blocked_item_count=len(blocked_periods),
        )

        return HahitantsoaEventDraftConfirmationResult(
            event_draft=confirmed_event_draft,
            blocked_item_count=len(blocked_periods),
        )


def cancel_hahitantsoa_event(
    *,
    event_draft: HahitantsoaEventDraft,
    actor: object | None,
    reason: str,
    cancelled_by_provider: bool = False,
) -> HahitantsoaEventDraft:
    """Cancel a confirmed Hahitantsoa event draft under force majeure.

    Per Hahitantsoa contract Articles 10 & 11:
    - Only allowed for confirmed events.
    - Requires sensitive reservation authorization (and superadmin for provider force majeure).
    - Requires a detailed cancellation reason (at least 15 characters).
    - Client cancellation: strictly NO refund of received commercial payments.
    - Provider force majeure (Article 10 al. 3): recorded explicitly to allow full refund.
    - Releases inventory reservation blocks so materials are available again.
    - Releases venue occupancy lock.
    - Emits hahitantsoa.event_cancelled audit event.
    """
    if cancelled_by_provider:
        from apps.identity.authorization import require_super_admin_actor

        require_super_admin_actor(actor=actor)
    capture_reservation_sensitive_actor_attribution(actor=actor)

    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 15:
        raise ReservationLifecycleStateError(
            (
                "Un motif d'annulation détaillé (au moins 15 caractères) "
                "est obligatoire en cas de force majeure."
            ),
            code="cancellation_reason_insufficient",
        )

    with transaction.atomic():
        locked_draft = _get_locked_hahitantsoa_event_draft(event_draft=event_draft)

        if locked_draft.is_deleted:
            raise ReservationLifecycleStateError(
                "Hahitantsoa event draft must not be soft-deleted.",
                code="soft_deleted_draft",
            )

        if locked_draft.status != HahitantsoaEventDraftStatus.CONFIRMED:
            raise ReservationLifecycleStateError(
                "Seul un événement confirmé peut être annulé.",
                code="draft_not_confirmed",
            )

        now = timezone.now()
        locked_draft.status = HahitantsoaEventDraftStatus.CANCELLED
        locked_draft.cancellation_reason = cleaned_reason
        locked_draft.cancelled_at = now
        locked_draft.cancelled_by = actor
        locked_draft.updated_by = actor
        locked_draft.save(
            update_fields=[
                "status",
                "cancellation_reason",
                "cancelled_at",
                "cancelled_by",
                "updated_by",
                "updated_at",
            ]
        )

        inventory_blocks = InventoryAvailability.objects.filter(
            hahitantsoa_event_draft=locked_draft,
            is_deleted=False,
        )
        released_count = inventory_blocks.count()
        inventory_blocks.update(
            is_deleted=True,
            deleted_at=now,
            updated_by=actor,
            updated_at=now,
        )

        record_audit_event_on_commit(
            actor=actor,
            action="hahitantsoa.event_cancelled",
            target_type="hahitantsoa_event_draft",
            target_id=str(locked_draft.id),
            metadata={
                "public_reference": locked_draft.public_reference,
                "cancellation_reason": cleaned_reason,
                "released_inventory_blocks": released_count,
                "no_refund_policy_applied": not cancelled_by_provider,
                "cancellation_origin": (
                    "provider_force_majeure" if cancelled_by_provider else "client_force_majeure"
                ),
            },
        )

        return locked_draft


def resume_hahitantsoa_event_draft(
    *,
    event_draft: HahitantsoaEventDraft,
    actor: object | None,
) -> HahitantsoaEventDraft:
    """Resume an archived Hahitantsoa event draft back to draft status,

    provided there is no confirmed overlap on its venue and date.
    """
    capture_reservation_sensitive_actor_attribution(actor=actor)

    with transaction.atomic():
        locked_draft = _get_locked_hahitantsoa_event_draft(event_draft=event_draft)

        if locked_draft.is_deleted:
            raise ReservationLifecycleStateError(
                "Hahitantsoa event draft must not be soft-deleted.",
                code="soft_deleted_draft",
            )

        if locked_draft.status != HahitantsoaEventDraftStatus.ARCHIVED:
            raise ReservationLifecycleStateError(
                "Seul un dossier archivé peut être réactivé.",
                code="draft_not_archived",
            )

        if _venue_has_confirmed_overlap(
            venue_key=locked_draft.venue_key,
            start_at=locked_draft.start_at,
            end_at=locked_draft.end_at,
            exclude_id=locked_draft.pk,
        ):
            raise ReservationLifecycleStateError(
                (
                    "Impossible de réactiver ce dossier : le lieu est réservé "
                    "par un autre événement confirmé sur ce créneau."
                ),
                code="venue_has_confirmed_overlap",
            )

        locked_draft.status = HahitantsoaEventDraftStatus.DRAFT
        locked_draft.updated_by = actor
        resume_note = "Dossier réactivé depuis l'état archivé."
        locked_draft.notes = (
            f"{locked_draft.notes}\n{resume_note}".strip() if locked_draft.notes else resume_note
        )
        locked_draft.save(update_fields=["status", "notes", "updated_by", "updated_at"])

        record_audit_event_on_commit(
            actor=actor,
            action="hahitantsoa.event_draft.resumed",
            target_type="hahitantsoa_event_draft",
            target_id=str(locked_draft.id),
            metadata={"public_reference": locked_draft.public_reference},
        )

        return locked_draft
