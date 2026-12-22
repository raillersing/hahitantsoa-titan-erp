"""Detached Hahitantsoa candidate based on the existing amendment request."""

from copy import copy
from decimal import Decimal

from django.utils import timezone

from apps.documents.contract_amendment_common import AmendmentCandidate, plan_amendment_lines
from apps.documents.contract_revision_render import _json_value
from apps.documents.formatting import parse_hahitantsoa_services_total
from apps.hahitantsoa.commercial_terms import (
    calculate_space_rental_amount,
    default_deposit_amount,
    get_hahitantsoa_commercial_terms,
)
from apps.hahitantsoa.models import (
    HahitantsoaCommercialTerms,
    HahitantsoaEventCloseout,
    HahitantsoaEventDraftAmendmentRequest,
    normalize_hahitantsoa_venue_key,
)
from apps.hahitantsoa.services import _lock_hahitantsoa_venue, _venue_has_confirmed_overlap

CHANGED_FIELDS = (
    "event_name",
    "event_type",
    "rental_type",
    "duration_option",
    "guest_count",
    "space_rental_amount",
    "venue_name",
    "location_details",
    "service_notes",
    "notes",
)
APPLICATION_FIELDS = (
    *CHANGED_FIELDS,
    "venue_key",
    "logistics_amount",
    "total_amount",
    "required_deposit_amount",
)


def _has_post_execution_state(draft) -> bool:
    return (
        draft.logistics_events.filter(status__in=("dispatched", "completed")).exists()
        or draft.return_operations.exists()
        or draft.billing_invoices.exclude(invoice_status="cancelled").exists()
    )


def plan_hahitantsoa_amendment(*, draft, request_id, corrective: bool = False):
    if (
        draft.is_deleted
        or draft.contract_signed_at is None
        or draft.contract_signed_by_id is None
        or HahitantsoaEventCloseout.objects.filter(event_draft=draft).exists()
    ):
        raise ValueError("Event dossier is not eligible for a signed amendment.")
    if corrective:
        if (
            draft.status != "confirmed"
            or draft.confirmed_at is None
            or not _has_post_execution_state(draft)
        ):
            raise ValueError("Event dossier is not eligible for a corrective signed amendment.")
        if timezone.localdate() > timezone.localtime(draft.end_at).date():
            raise ValueError("Corrective amendment deadline passed.")
    else:
        if (
            draft.status not in {"draft", "confirmed"}
            or (draft.status == "confirmed" and draft.confirmed_at is None)
            or _has_post_execution_state(draft)
        ):
            raise ValueError("Event dossier is not eligible for a signed amendment.")
        if timezone.localdate() > timezone.localtime(draft.start_at).date():
            raise ValueError("Amendment deadline passed.")
    request = HahitantsoaEventDraftAmendmentRequest.objects.select_for_update().get(
        pk=request_id, event_draft=draft
    )
    if (
        request.status != "draft"
        or request.changed_start_at is not None
        or request.changed_end_at is not None
        or not request.reason.strip()
    ):
        raise ValueError("Amendment must be pending, motivated and preserve the period.")
    candidate = copy(draft)
    changes = {}
    for field in CHANGED_FIELDS:
        value = getattr(request, f"changed_{field}")
        if value is not None and (value != "" or field == "service_notes"):
            setattr(candidate, field, value)
            changes[field] = _json_value(value)
    candidate.venue_key = normalize_hahitantsoa_venue_key(candidate.venue_name)
    for venue_key in sorted({draft.venue_key, candidate.venue_key}):
        _lock_hahitantsoa_venue(venue_key=venue_key)
    if _venue_has_confirmed_overlap(
        venue_key=candidate.venue_key,
        start_at=draft.start_at,
        end_at=draft.end_at,
        exclude_id=draft.pk,
    ):
        raise ValueError("Amendment venue is unavailable.")

    terms = get_hahitantsoa_commercial_terms()
    terms = HahitantsoaCommercialTerms.objects.select_for_update().get(pk=terms.pk)
    if "space_rental_amount" not in changes and (
        "duration_option" in changes or "guest_count" in changes
    ):
        candidate.space_rental_amount = calculate_space_rental_amount(
            terms=terms,
            guest_count=candidate.guest_count,
            duration_option=candidate.duration_option,
        )
    if candidate.rental_type != draft.rental_type:
        candidate.required_deposit_amount = default_deposit_amount(
            terms=terms, rental_type=candidate.rental_type
        )
    requested = list(request.lines.select_for_update().filter(is_deleted=False).order_by("pk"))
    if candidate.rental_type == "bare":
        if requested:
            raise ValueError("Bare rental cannot contain additional material lines.")
        selected = []
    else:
        selected = requested or list(draft.lines.filter(is_deleted=False))
    rows = [
        {
            "inventory_item_id": str(line.inventory_item_id),
            "quantity": line.quantity,
            "notes": line.notes,
        }
        for line in selected
    ]
    lines, canonical_rows, base = plan_amendment_lines(
        scope="hahitantsoa", draft=draft, candidate=candidate, rows=rows
    )
    if candidate.rental_type == "logistics" and not lines:
        raise ValueError("Logistics rental requires at least one material line.")
    candidate.logistics_amount = sum(
        (line.unit_rental_price * line.quantity for line in lines), Decimal("0")
    ).quantize(Decimal("0.01"))
    services = parse_hahitantsoa_services_total(candidate.service_notes)
    candidate.total_amount = (
        candidate.space_rental_amount + candidate.logistics_amount + services
    ).quantize(Decimal("0.01"))
    if candidate.total_amount <= 0 or candidate.required_deposit_amount > candidate.total_amount:
        raise ValueError("Amendment requires valid commercial amounts.")
    candidate.full_clean()
    request_payload = {
        "request_id": str(request.pk),
        "reason": request.reason,
        "notes": request.notes,
        "changes": changes,
        "lines": canonical_rows,
    }
    if corrective:
        request_payload["amendment_mode"] = "corrective"
    return AmendmentCandidate(
        draft=candidate,
        lines=lines,
        request=request_payload,
        base_snapshot=base,
    )
