from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, DecimalException

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.hahitantsoa.models import (
    HahitantsoaCommercialTerms,
    HahitantsoaDurationOption,
    HahitantsoaEventDraft,
    HahitantsoaRentalType,
)

MONEY_QUANTUM = Decimal("0.01")


def get_hahitantsoa_commercial_terms() -> HahitantsoaCommercialTerms:
    terms, created = HahitantsoaCommercialTerms.objects.get_or_create(key="default")
    if created:
        terms.refresh_from_db()
    return terms


def calculate_duration_supplement(
    *, terms: HahitantsoaCommercialTerms, duration_option: str
) -> Decimal:
    if duration_option == HahitantsoaDurationOption.NIGHT_1:
        return terms.night_option_1_amount.quantize(MONEY_QUANTUM)
    if duration_option == HahitantsoaDurationOption.NIGHT_2:
        return terms.night_option_2_amount.quantize(MONEY_QUANTUM)
    return Decimal("0.00")


def get_required_night_security_amount(
    *, terms: HahitantsoaCommercialTerms, duration_option: str
) -> Decimal:
    """Security fee applies strictly to Night Option 2.

    Excluded from proforma/invoice total amount and recorded separately
    with its own receipt, non-refundable like caution.
    """
    if duration_option == HahitantsoaDurationOption.NIGHT_2:
        return terms.night_security_amount.quantize(MONEY_QUANTUM)
    return Decimal("0.00")


def calculate_space_rental_amount(
    *,
    terms: HahitantsoaCommercialTerms,
    guest_count: int,
    duration_option: str = HahitantsoaDurationOption.DAY,
) -> Decimal:
    excess_guests = max(guest_count - terms.included_guest_count, 0)
    return (
        terms.base_space_rental_amount
        + terms.excess_guest_amount * excess_guests
        + calculate_duration_supplement(terms=terms, duration_option=duration_option)
    ).quantize(MONEY_QUANTUM)


def get_hahitantsoa_event_draft_access_schedule(*, event_draft: HahitantsoaEventDraft) -> str:
    """Return the contract access rule from confirmed prior-day venue occupancy."""
    event_day = timezone.localtime(event_draft.start_at).date()
    previous_day = event_day - timedelta(days=1)
    current_timezone = timezone.get_current_timezone()
    previous_day_start = timezone.make_aware(
        datetime.combine(previous_day, time.min), current_timezone
    )
    event_day_start = timezone.make_aware(datetime.combine(event_day, time.min), current_timezone)
    prior_night_exists = (
        HahitantsoaEventDraft.objects.filter(
            status="confirmed",
            is_deleted=False,
            venue_key=event_draft.venue_key,
            duration_option__in=[
                HahitantsoaDurationOption.NIGHT_1,
                HahitantsoaDurationOption.NIGHT_2,
            ],
            start_at__gte=previous_day_start,
            start_at__lt=event_day_start,
        )
        .exclude(pk=event_draft.pk)
        .exists()
    )
    return "same_day" if prior_night_exists else "day_before"


def get_hahitantsoa_contract_article_3_access_text(*, event_draft: HahitantsoaEventDraft) -> str:
    """Return the exact Article 3 access text based on confirmed event on the eve (D-1)."""
    event_day = timezone.localtime(event_draft.start_at).date()
    previous_day = event_day - timedelta(days=1)
    current_timezone = timezone.get_current_timezone()
    previous_day_start = timezone.make_aware(
        datetime.combine(previous_day, time.min), current_timezone
    )
    event_day_start = timezone.make_aware(datetime.combine(event_day, time.min), current_timezone)

    prior_event = (
        HahitantsoaEventDraft.objects.filter(
            status="confirmed",
            is_deleted=False,
            venue_key=event_draft.venue_key,
            start_at__gte=previous_day_start,
            start_at__lt=event_day_start,
        )
        .exclude(pk=event_draft.pk)
        .order_by("-start_at")
        .first()
    )

    if prior_event is None:
        # Case 1: no event on D-1
        return "Les intervenants du client peuvent accéder aux locaux à 15 heures 30"

    if prior_event.duration_option == HahitantsoaDurationOption.DAY:
        # Case 2: event on D-1 fête de jour (sortie 20:00)
        return "Les intervenants du client peuvent accéder aux locaux à 23 heures 30"

    if prior_event.duration_option in (
        HahitantsoaDurationOption.NIGHT_1,
        HahitantsoaDurationOption.NIGHT_2,
    ):
        # Cases 3 & 4: Utilisation de nuit Option 1 ou Option 2
        return "Les intervenants du client peuvent accéder aux locaux à le jour-J à 07 heures"

    return "Les intervenants du client peuvent accéder aux locaux à 23 heures 30"


def default_deposit_amount(*, terms: HahitantsoaCommercialTerms, rental_type: str) -> Decimal:
    if rental_type == HahitantsoaRentalType.LOGISTICS:
        return terms.logistics_deposit_amount.quantize(MONEY_QUANTUM)
    return terms.bare_deposit_amount.quantize(MONEY_QUANTUM)


def subtract_one_calendar_month(value: date) -> date:
    previous_month = value.month - 1 or 12
    previous_year = value.year - 1 if value.month == 1 else value.year
    return value.replace(
        year=previous_year,
        month=previous_month,
        day=min(value.day, calendar.monthrange(previous_year, previous_month)[1]),
    )


@dataclass(frozen=True)
class HahitantsoaPaymentSchedule:
    space_rental_amount: Decimal
    logistics_amount: Decimal
    total_amount: Decimal
    deposit_amount: Decimal
    remaining_after_deposit: Decimal
    first_installment_amount: Decimal
    second_installment_amount: Decimal
    first_installment_due_on: date
    second_installment_due_on: date
    night_security_amount: Decimal = Decimal("0.00")


def capped_hahitantsoa_deposit(*, required_deposit: Decimal, total: Decimal) -> Decimal:
    return min(required_deposit, total).quantize(MONEY_QUANTUM)


def get_hahitantsoa_payment_schedule(
    *, event_draft: HahitantsoaEventDraft
) -> HahitantsoaPaymentSchedule:
    terms = get_hahitantsoa_commercial_terms()
    logistics_amount = Decimal(str(event_draft.logistics_amount)).quantize(MONEY_QUANTUM)
    total_amount = Decimal(str(event_draft.total_amount)).quantize(MONEY_QUANTUM)
    deposit_amount = capped_hahitantsoa_deposit(
        required_deposit=Decimal(str(event_draft.required_deposit_amount)), total=total_amount
    )
    remaining_after_deposit = (total_amount - deposit_amount).quantize(MONEY_QUANTUM)
    first_installment_amount = (remaining_after_deposit / 2).quantize(
        MONEY_QUANTUM, rounding=ROUND_HALF_UP
    )
    second_installment_amount = (remaining_after_deposit - first_installment_amount).quantize(
        MONEY_QUANTUM
    )
    event_date = event_draft.start_at.date()
    night_sec = get_required_night_security_amount(
        terms=terms, duration_option=event_draft.duration_option
    )
    space_rental_amount = Decimal(str(event_draft.space_rental_amount)).quantize(MONEY_QUANTUM)
    return HahitantsoaPaymentSchedule(
        space_rental_amount=space_rental_amount,
        logistics_amount=logistics_amount,
        total_amount=total_amount,
        deposit_amount=deposit_amount,
        remaining_after_deposit=remaining_after_deposit,
        first_installment_amount=first_installment_amount,
        second_installment_amount=second_installment_amount,
        first_installment_due_on=subtract_one_calendar_month(event_date),
        second_installment_due_on=event_date.fromordinal(event_date.toordinal() - 10),
        night_security_amount=night_sec,
    )


def hahitantsoa_event_amounts(*, event_draft: HahitantsoaEventDraft, lines):
    from apps.documents.formatting import parse_hahitantsoa_services_total

    lines = list(lines)
    selections = (
        list(event_draft.package_selections.all()) if getattr(event_draft, "pk", None) else []
    )
    if selections:
        from apps.material_package.projection import dossier_package_billing_breakdown

        logistics_amount = dossier_package_billing_breakdown(
            selections=selections, lines=lines
        ).materials_total.quantize(MONEY_QUANTUM)
    else:
        logistics_amount = sum(
            (line.unit_rental_price * line.quantity for line in lines),
            Decimal("0"),
        ).quantize(MONEY_QUANTUM)
    try:
        services_amount = parse_hahitantsoa_services_total(event_draft.service_notes).quantize(
            MONEY_QUANTUM
        )
    except DecimalException as error:
        raise ValidationError(
            {"service_notes": "Le montant des services dépasse la capacité monétaire du dossier."}
        ) from error
    total = (event_draft.space_rental_amount + logistics_amount + services_amount).quantize(
        MONEY_QUANTUM
    )
    return logistics_amount, total


def recalculate_hahitantsoa_event_draft_totals(*, event_draft: HahitantsoaEventDraft) -> None:
    event_draft.logistics_amount, event_draft.total_amount = hahitantsoa_event_amounts(
        event_draft=event_draft, lines=event_draft.lines.filter(is_deleted=False)
    )
    event_draft.full_clean()
    event_draft.save(update_fields=["logistics_amount", "total_amount", "updated_at"])
