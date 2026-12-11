"""Read-only commercial position for the currently applied contract revision."""

from decimal import Decimal

from django.contrib.auth import get_user_model

from apps.billing.amendment_projection import project_amendment_finance
from apps.billing.commercial_ledger import read_commercial_ledger
from apps.billing.financial_snapshot import financial_read_snapshot
from apps.documents.contract_revision_proposals import _scope_model, read_proposal_chain
from apps.documents.models import ContractRevisionApplication
from apps.identity.authorization import (
    is_financial_operation_actor,
    require_reservation_sensitive_actor,
)


def get_current_contract_finance(*, scope, dossier_id, actor):
    with financial_read_snapshot():
        return _read_current_contract_finance(scope=scope, dossier_id=dossier_id, actor=actor)


def _read_current_contract_finance(*, scope, dossier_id, actor):
    if actor is None or getattr(actor, "pk", None) is None:
        raise PermissionError("Financial access required.")
    current_actor = get_user_model().objects.get(pk=actor.pk)
    require_reservation_sensitive_actor(actor=current_actor)
    if not is_financial_operation_actor(actor=current_actor):
        raise PermissionError("Financial access required.")
    model, owner_field = _scope_model(scope)
    draft = model.objects.get(pk=dossier_id, is_deleted=False)
    receipt = (
        ContractRevisionApplication.objects.filter(**{owner_field: draft.pk})
        .select_related("proposal")
        .order_by("-revision_number")
        .first()
    )
    result = {
        "scope": scope,
        "dossier_id": str(draft.pk),
        "application_id": str(receipt.pk) if receipt else None,
        "revision": receipt.revision_number if receipt else None,
        "state": "unversioned",
        "effective_contract_total": None,
        "commercial_received": None,
        "executed_commercial_refunds": None,
        "pending_billing_refunds": None,
        "commercial_net": None,
        "remaining_due": None,
        "overpayment": None,
        "caution_received": None,
        "night_security_received": None,
        "accounting_ledger": read_commercial_ledger(scope=scope, dossier_id=draft.pk),
    }
    if receipt is None:
        return result
    result["state"] = "requires_review"
    if draft.status not in {"draft", "confirmed"}:
        return result
    chain = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=receipt.proposal)
    if chain[-1]["revision"] != receipt.revision_number:
        return result
    total = Decimal(chain[-1]["content"]["business_snapshot"]["total_amount"])
    if not total.is_finite() or total < 0 or total != draft.total_amount:
        return result
    projection = project_amendment_finance(draft=draft, proposed_total=total)
    if projection["requires_review"] or projection["live_dossier_total"] != total:
        return result
    result["state"] = "available"
    result["effective_contract_total"] = str(total)
    for key in (
        "commercial_received",
        "executed_commercial_refunds",
        "pending_billing_refunds",
        "commercial_net",
        "caution_received",
        "night_security_received",
    ):
        result[key] = str(projection[key])
    result["remaining_due"] = str(projection["projected_remaining_due"])
    result["overpayment"] = str(projection["projected_overpayment"])
    return result
