"""Read model for versioned contracts; never infer acceptance from a generated PDF."""

from datetime import datetime

from django.conf import settings
from django.utils import timezone

from apps.documents.contract_revision_binding import (
    CONTRACT_KEYS,
    INITIAL_KEYS,
    has_legacy_contract_history,
)
from apps.documents.contract_revision_proposals import _scope_model, read_proposal_chain
from apps.documents.models import (
    ContractRevisionApplication,
    ContractRevisionProposal,
    DocumentInstance,
)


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
    voided_documents = {
        str(pk)
        for pk in DocumentInstance.objects.filter(**owner, status="voided").values_list(
            "pk", flat=True
        )
    }
    now = timezone.now()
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
        elif (
            document_id in voided_documents
            or (latest and latest.proposal_id != proposal.predecessor_id)
            or (latest is None and proposal.predecessor_id is not None)
        ):
            state = "obsolete"
        else:
            valid_until = identity.get("valid_until")
            deadline = datetime.fromisoformat(valid_until) if valid_until is not None else None
            if deadline is not None and timezone.is_naive(deadline):
                raise ValueError("Invalid proposal validity.")
            state = "obsolete" if deadline is not None and deadline <= now else "proposed"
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


def operational_document_binding(instance, cache):
    """Expose the recorded revision binding, not current fiscal or signature validity."""
    application_id = instance.effective_contract_application_id
    if application_id is None or instance.document_type not in {
        "invoice",
        "credit_note",
        "delivery_note",
    }:
        return None
    scope = instance.business_scope
    if scope == "titan" and instance.hahitantsoa_event_draft_id is None:
        dossier_id = instance.reservation_draft_id
        owner_field = "reservation_draft_id"
        other_field = "hahitantsoa_event_draft_id"
    elif scope == "hahitantsoa" and instance.reservation_draft_id is None:
        dossier_id = instance.hahitantsoa_event_draft_id
        owner_field = "hahitantsoa_event_draft_id"
        other_field = "reservation_draft_id"
    else:
        return None
    if dossier_id is None:
        return None
    key = (scope, dossier_id)
    if key not in cache:
        cache[key] = dict(
            ContractRevisionApplication.objects.filter(
                **{owner_field: dossier_id, f"{other_field}__isnull": True}
            ).values_list("pk", "revision_number")
        )
    revision = cache[key].get(application_id)
    if revision is None or revision < 1:
        return None
    return {"application_id": str(application_id), "revision": revision}


def lock_contract_generation_owner(instance):
    """Lock dossier before document; all versioned rendering paths use this order."""
    if instance.template_key not in CONTRACT_KEYS:
        return None
    scope = instance.business_scope
    if scope not in INITIAL_KEYS:
        raise ValueError("Invalid contract scope.")
    model, owner_field = _scope_model(scope)
    dossier_id = getattr(instance, owner_field)
    if dossier_id is None:
        return None
    return model.objects.select_for_update().get(pk=dossier_id)


def requires_bound_contract_generation_for_template(*, template_key, draft):
    """Prevent unbound initial contract writes once enrolled; preserve historical dossiers."""
    if draft is None:
        return False
    if template_key not in CONTRACT_KEYS:
        return False
    if draft.contract_revision_proposals.exists():
        return True
    return (
        template_key in INITIAL_KEYS.values()
        and getattr(settings, "CONTRACT_SCAN_REVIEW_API_ENABLED", False) is True
        and getattr(settings, "CONTRACT_INITIAL_APPLICATION_API_ENABLED", False) is True
        and draft.status == "draft"
        and not draft.is_deleted
        and draft.contract_signed_at is None
        and draft.contract_signed_by_id is None
        and not draft.payments.exists()
        and not has_legacy_contract_history(draft)
    )


def requires_bound_contract_generation(instance, draft):
    """Prevent unbound writes once enrolled; preserve genuinely historical dossiers."""
    return requires_bound_contract_generation_for_template(
        template_key=instance.template_key,
        draft=draft,
    )


def read_existing_bound_pdf(*, instance, draft, actor):
    """A repeated legacy PDF request may read, but never regenerate, the exact bound artifact."""
    if draft is None or not draft.contract_revision_proposals.exists():
        return None
    from apps.documents.contract_revision_binding import get_bound_signature_target

    projection = project_contract_documents(scope=instance.business_scope, dossier_id=draft.pk)
    entry = projection.get(str(instance.pk))
    if entry is None:
        raise ValueError("Document is not a versioned contract proposal.")
    target = get_bound_signature_target(
        scope=instance.business_scope,
        dossier_id=draft.pk,
        proposal_id=entry["proposal_id"],
        actor=actor,
    )
    return DocumentInstance.objects.get(pk=target["document_id"])
