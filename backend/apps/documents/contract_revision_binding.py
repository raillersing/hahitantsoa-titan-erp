"""Qualification service for new initial contract render-bound proposals.

No API or automatic production workflow invokes this service. It deliberately does
not reconstruct old contracts, apply amendments, select an effective version or sign.
"""

from django.db import transaction
from django.db.models import Q

from apps.documents.contract_revision_proposals import (
    _scope_model,
    persist_contract_revision_proposal,
    read_proposal_chain,
)
from apps.documents.contract_revision_render import (
    read_contract_artifact,
    verify_contract_artifact_bytes,
)
from apps.documents.models import ContractRevisionProposal, DocumentInstance
from apps.documents.runtime import generate_document_instance_html
from apps.documents.services import generate_document_instance_pdf
from apps.identity.authorization import require_reservation_sensitive_actor

INITIAL_KEYS = {
    "titan": "titan.material_contract.v1",
    "hahitantsoa": "hahitantsoa.contract.v1",
}
CONTRACT_KEYS = (
    "titan.material_contract.v1",
    "titan.material_amendment.v1",
    "hahitantsoa.contract.v1",
    "hahitantsoa.contract_amendment.v1",
)


def _read_artifacts(document, capture):
    from django.core.files.storage import default_storage

    return verify_contract_artifact_bytes(
        document=document,
        render_capture=capture,
        html_bytes=read_contract_artifact(storage=default_storage, path=document.storage_path),
        pdf_bytes=read_contract_artifact(storage=default_storage, path=document.pdf_storage_path),
    )


@transaction.atomic
def generate_initial_render_bound_proposal(*, scope, dossier_id, document_id, actor):
    """Generate and bind the first new contract under the dossier/document locks.

    This qualification path refuses existing contract artifacts and legacy signature
    markers. It does not implement regeneration or retry after committed issuance.
    Storage is not transactional: a database rollback can leave an orphan artifact
    for separately reviewed cleanup. Never put captured personal data in audit logs.
    """
    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    if (
        draft.is_deleted
        or draft.status != "draft"
        or draft.contract_signed_at is not None
        or draft.contract_signed_by_id is not None
    ):
        raise ValueError("Initial proposal requires an unsigned active draft.")
    owner = {owner_field: draft.pk}
    other_field = "hahitantsoa_event_draft_id" if scope == "titan" else "reservation_draft_id"
    document = DocumentInstance.objects.select_for_update().filter(pk=document_id, **owner).first()
    if (
        document is None
        or document.business_scope != scope
        or document.template_key != INITIAL_KEYS[scope]
        or getattr(document, other_field) is not None
        or document.customer_id != draft.customer_id
        or document.reservation_public_reference != draft.public_reference
        or document.status != "prepared"
    ):
        raise ValueError("Expected a new initial contract belonging to the dossier.")

    if draft.contract_revision_proposals.exists() or (
        draft.document_instances.filter(template_key__in=CONTRACT_KEYS)
        .exclude(pk=document.pk)
        .filter(
            Q(status__in=("generated", "issued", "voided"))
            | Q(pdf_generated_at__isnull=False)
            | (Q(storage_path__isnull=False) & ~Q(storage_path=""))
            | (Q(pdf_storage_path__isnull=False) & ~Q(pdf_storage_path=""))
            | (Q(content_checksum__isnull=False) & ~Q(content_checksum=""))
            | (Q(pdf_content_checksum__isnull=False) & ~Q(pdf_content_checksum=""))
        )
        .exists()
    ):
        raise ValueError("Existing contract history requires a separate revision workflow.")

    result = generate_document_instance_html(
        document_instance=document, actor=actor, capture_contract_revision=True
    )
    capture = result.contract_render_capture
    issued = generate_document_instance_pdf(
        document_instance=result.document_instance,
        actor=actor,
        contract_render_capture=capture,
    )
    evidence = _read_artifacts(issued, capture)
    return persist_contract_revision_proposal(
        scope=scope,
        dossier_id=draft.pk,
        predecessor_id=None,
        content={"render_capture": capture, "artifacts": evidence},
        actor=actor,
    )


@transaction.atomic
def verify_initial_bound_proposal(*, scope, dossier_id, proposal_id, actor):
    """Verify current artifact bytes against immutable persisted initial evidence."""
    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    proposal = ContractRevisionProposal.objects.get(
        pk=proposal_id, **{owner_field: draft.pk}
    )
    chain = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=proposal)
    if len(chain) != 1:
        raise ValueError("Expected a bound initial proposal.")
    content = chain[0]["content"]
    capture, evidence = content.get("render_capture"), content.get("artifacts")
    if not isinstance(capture, dict) or not isinstance(evidence, dict):
        raise ValueError("Proposal has no render-bound artifact evidence.")
    document = DocumentInstance.objects.select_for_update().get(
        pk=capture["identity"]["document_id"], **{owner_field: draft.pk}
    )
    current = _read_artifacts(document, capture)
    if current != evidence:
        raise ValueError("Stored artifacts differ from immutable proposal evidence.")
    return current
