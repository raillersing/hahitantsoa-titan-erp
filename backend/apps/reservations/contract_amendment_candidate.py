"""Isolated Titan amendment composition; no candidate business writes."""

from copy import copy
from decimal import Decimal

from django.utils import timezone

from apps.documents.contract_amendment_common import AmendmentCandidate, plan_amendment_lines
from apps.reservations.models import ReservationCloseout


def ensure_amendable(draft):
    if (
        draft.is_deleted
        or draft.status not in {"draft", "confirmed"}
        or draft.contract_signed_at is None
        or draft.contract_signed_by_id is None
        or draft.logistics_events.filter(status__in=("dispatched", "completed")).exists()
        or draft.return_operations.exists()
        or draft.billing_invoices.exists()
        or ReservationCloseout.objects.filter(reservation_draft=draft).exists()
    ):
        raise ValueError("Dossier is not eligible for a signed amendment.")
    if timezone.localdate() > timezone.localtime(draft.start_at).date():
        raise ValueError("Amendment deadline passed.")


def plan_titan_amendment(*, draft, request):
    """Validate a full replacement line set and retain existing contractual prices."""
    ensure_amendable(draft)
    if type(request) is not dict or set(request) != {"reason", "notes", "lines"}:
        raise ValueError("Expected amendment reason, notes and complete replacement lines.")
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
    return AmendmentCandidate(
        draft=candidate,
        lines=tuple(lines),
        request={"reason": reason.strip(), "notes": notes, "lines": canonical_rows},
        base_snapshot=base,
    )
