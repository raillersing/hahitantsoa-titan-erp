"""Isolated Titan amendment composition; no candidate business writes."""

from copy import copy
from decimal import Decimal

from django.utils import timezone

from apps.documents.contract_amendment_common import AmendmentCandidate, plan_amendment_lines
from apps.reservations.models import ReservationCloseout


def _has_post_execution_state(draft) -> bool:
    return (
        draft.logistics_events.filter(status__in=("dispatched", "completed")).exists()
        or draft.return_operations.exists()
        or draft.billing_invoices.exclude(invoice_status="cancelled").exists()
    )


def ensure_amendable(draft, *, corrective: bool = False):
    if (
        draft.is_deleted
        or draft.contract_signed_at is None
        or draft.contract_signed_by_id is None
        or ReservationCloseout.objects.filter(reservation_draft=draft).exists()
    ):
        raise ValueError("Dossier is not eligible for a signed amendment.")
    if corrective:
        if (
            draft.status != "confirmed"
            or draft.confirmed_at is None
            or not _has_post_execution_state(draft)
        ):
            raise ValueError("Dossier is not eligible for a corrective signed amendment.")
        if timezone.localdate() > timezone.localtime(draft.end_at).date():
            raise ValueError("Corrective amendment deadline passed.")
        return
    if draft.status not in {"draft", "confirmed"} or _has_post_execution_state(draft):
        raise ValueError("Dossier is not eligible for a signed amendment.")
    if timezone.localdate() > timezone.localtime(draft.start_at).date():
        raise ValueError("Amendment deadline passed.")


def plan_titan_amendment(*, draft, request, corrective: bool = False):
    """Validate a full replacement line set and retain existing contractual prices."""
    ensure_amendable(draft, corrective=corrective)
    allowed_keys = (
        {"reason", "notes", "lines", "amendment_mode"}
        if corrective
        else {"reason", "notes", "lines"}
    )
    required_keys = {"reason", "notes", "lines"}
    if (
        type(request) is not dict
        or not required_keys.issubset(request)
        or not set(request).issubset(allowed_keys)
    ):
        raise ValueError("Expected amendment reason, notes and complete replacement lines.")
    if corrective and "amendment_mode" in request and request["amendment_mode"] != "corrective":
        raise ValueError("Invalid corrective amendment mode.")
    reason, notes, rows = request["reason"], request["notes"], request["lines"]
    if (
        not isinstance(reason, str)
        or not reason.strip()
        or len(reason) > 255
        or not isinstance(notes, str)
        or len(notes) > 5000
        or type(rows) is not list
        or not 1 <= len(rows) <= 500
    ):
        raise ValueError("Invalid amendment request.")
    candidate = copy(draft)
    lines, canonical_rows, base = plan_amendment_lines(
        scope="titan", draft=draft, candidate=candidate, rows=rows
    )
    # New row IDs are immaterial to commercial content; order by inventory ID.
    candidate.subtotal_amount = sum(
        (line.unit_rental_price * line.quantity for line in lines), Decimal("0")
    )
    candidate.total_amount = (
        candidate.subtotal_amount + candidate.delivery_fee - candidate.discount_amount
    )
    candidate.required_deposit_amount = (candidate.total_amount * Decimal("0.25")).quantize(
        Decimal("0.01")
    )
    if candidate.total_amount <= 0:
        raise ValueError("Amendment requires a positive total.")
    candidate.full_clean()
    request_payload = {"reason": reason.strip(), "notes": notes, "lines": canonical_rows}
    if corrective:
        request_payload["amendment_mode"] = "corrective"
    return AmendmentCandidate(
        draft=candidate,
        lines=tuple(lines),
        request=request_payload,
        base_snapshot=base,
    )
