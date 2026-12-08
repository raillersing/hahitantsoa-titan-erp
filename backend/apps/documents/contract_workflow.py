"""Read model for versioned contracts; never infer acceptance from a generated PDF."""

from django.conf import settings

from apps.documents.contract_revision_binding import CONTRACT_KEYS, has_legacy_contract_history
from apps.documents.contract_revision_proposals import _scope_model, read_proposal_chain
from apps.documents.models import ContractRevisionApplication, ContractRevisionProposal


def get_contract_workflow(*, scope, dossier_id):
    model, owner_field = _scope_model(scope)
    draft = model.objects.get(pk=dossier_id)
    owner = {owner_field: draft.pk}
    bound = ContractRevisionProposal.objects.filter(**owner).exists()
    enabled = getattr(settings, "CONTRACT_SCAN_REVIEW_API_ENABLED", False) is True
    amendment_enabled = getattr(settings, "CONTRACT_AMENDMENT_API_ENABLED", False) is True
    initial_enabled = getattr(settings, "CONTRACT_INITIAL_APPLICATION_API_ENABLED", False) is True
    effective = ContractRevisionApplication.objects.filter(**owner).order_by("-revision_number")
    latest = effective.first()
    mode = "legacy"
    if bound:
        mode = "versioned" if enabled and amendment_enabled and latest else "blocked"
    if draft.is_deleted or draft.status not in {"draft", "confirmed"}:
        mode = "blocked"
    eligible = (
        enabled
        and initial_enabled
        and not bound
        and not draft.is_deleted
        and draft.status == "draft"
        and draft.contract_signed_at is None
        and draft.contract_signed_by_id is None
        and draft.required_deposit_received_at is None
        and draft.required_deposit_received_by_id is None
        and not draft.payments.exists()
        and not has_legacy_contract_history(draft)
    )
    return {
        "amendment_mode": mode,
        "initial_proposal_enabled": eligible,
        "has_bound_contract": bound,
        "effective_revision": latest.revision_number if latest else None,
    }


def project_contract_documents(*, scope, dossier_id):
    """Return receipt-backed state per document; no artifact or PII exposure."""
    _, owner_field = _scope_model(scope)
    owner = {owner_field: dossier_id}
    proposals = ContractRevisionProposal.objects.filter(**owner).select_related("predecessor")
    receipts = {row.proposal_id: row for row in ContractRevisionApplication.objects.filter(**owner)}
    latest = max(receipts.values(), key=lambda row: row.revision_number, default=None)
    result = {}
    for proposal in proposals:
        chain = read_proposal_chain(scope=scope, dossier_id=dossier_id, proposal=proposal)
        content = chain[-1]["content"]
        identity = content.get("artifacts", {}).get("identity", {})
        document_id = identity.get("document_id")
        if not document_id:
            continue
        if identity.get("scope") != scope or identity.get("dossier_id") != str(dossier_id):
            raise ValueError("Invalid proposal document ownership.")
        if document_id in result:
            raise ValueError("A document cannot represent multiple proposals.")
        receipt = receipts.get(proposal.pk)
        if receipt is not None:
            state = "effective" if receipt.pk == latest.pk else "superseded"
        elif (latest and latest.proposal_id != proposal.predecessor_id) or (
            latest is None and proposal.predecessor_id is not None
        ):
            state = "obsolete"
        else:
            state = "proposed"
        request = content.get("amendment_request") or {}
        result[document_id] = {
            "proposal_id": str(proposal.pk),
            "revision": proposal.revision_number,
            "state": state,
            "request_id": request.get("request_id"),
            "applied_at": receipt.applied_at.isoformat() if receipt else None,
        }
    return result


def contract_document_projection(instance, cache):
    if instance.template_key not in CONTRACT_KEYS:
        return None
    scope = instance.business_scope
    dossier_id = (
        instance.reservation_draft_id if scope == "titan" else instance.hahitantsoa_event_draft_id
    )
    if dossier_id is None or scope not in {"titan", "hahitantsoa"}:
        return None
    key = (scope, dossier_id)
    if key not in cache:
        cache[key] = project_contract_documents(scope=scope, dossier_id=dossier_id)
    return cache[key].get(str(instance.pk))
