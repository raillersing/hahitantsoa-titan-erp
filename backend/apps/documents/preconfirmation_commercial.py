"""Calculate detached contract terms and capture the official review layout."""

import re
from copy import copy
from decimal import Decimal
from types import SimpleNamespace

from django.core.exceptions import ValidationError

from apps.documents.runtime import (
    preview_hahitantsoa_event_draft_document_html,
    preview_reservation_draft_document_html,
)
from apps.hahitantsoa.commercial_terms import (
    capped_hahitantsoa_deposit,
    hahitantsoa_event_amounts,
)
from apps.reservations.commercial import reservation_amounts, snapshot_inventory_rental_price


def calculate_preconfirmation_terms(
    *, scope, draft, current_lines, items, quantities, template_key
):
    candidate = copy(draft)
    previous = {}
    for line in current_lines:
        if line.inventory_item_id in previous and line.inventory_item_id in quantities:
            raise ValueError("Les lignes historiques du même article doivent être rapprochées.")
        previous[line.inventory_item_id] = line

    proposed = []
    line_model = draft.lines.model
    for item in items:
        line = copy(previous[item.pk]) if item.pk in previous else line_model()
        line.inventory_item = item
        line.quantity = quantities[item.pk]
        if item.pk not in previous:
            line.unit_rental_price = snapshot_inventory_rental_price(inventory_item=item)
        proposed.append(line)

    if scope == "titan":
        candidate.subtotal_amount, candidate.total_amount, candidate.required_deposit_amount = (
            reservation_amounts(draft=candidate, lines=proposed)
        )
        renderer = preview_reservation_draft_document_html
        render_args = {"reservation_draft": candidate}
    else:
        candidate.logistics_amount, candidate.total_amount = hahitantsoa_event_amounts(
            event_draft=candidate, lines=proposed
        )
        if candidate.total_amount >= 0:
            candidate.required_deposit_amount = capped_hahitantsoa_deposit(
                required_deposit=Decimal(candidate.required_deposit_amount),
                total=candidate.total_amount,
            )
        renderer = preview_hahitantsoa_event_draft_document_html
        render_args = {"event_draft": candidate}
    for name in ("total_amount", "required_deposit_amount"):
        amount = getattr(candidate, name)
        if amount < 0:
            raise ValidationError({name: "Le montant ne peut pas être négatif."})
        candidate._meta.get_field(name).run_validators(amount)
    if candidate.required_deposit_amount > candidate.total_amount:
        raise ValidationError({"required_deposit_amount": "L’acompte dépasse le total proposé."})

    terms = {
        "total_amount": str(candidate.total_amount),
        "required_deposit_amount": str(candidate.required_deposit_amount),
        "lines": [
            {
                "item_id": str(line.inventory_item_id),
                "name": line.inventory_item.name,
                "quantity": line.quantity,
                "unit_price": str(line.unit_rental_price),
            }
            for line in proposed
        ],
    }
    html = renderer(
        **render_args,
        template_key=template_key,
        candidate=SimpleNamespace(draft=candidate, lines=tuple(proposed)),
    )
    html, count = re.subn(
        r"(<body\b[^>]*>)",
        r"\1<p style='font-weight:bold'>Projet de révision — document non signé</p>",
        html,
        count=1,
        flags=re.IGNORECASE,
    )
    if count != 1:
        raise ValueError("Impossible d’identifier le document comme projet de révision.")
    return terms, html
