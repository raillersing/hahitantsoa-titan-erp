"""Qualification services for new render-bound contract and amendment proposals.

No API or automatic production workflow invokes this service. It deliberately does
not reconstruct old contracts, apply amendments, select an effective version or sign.
"""

from datetime import datetime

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
from apps.documents.contract_revision_snapshot import (
    capture_locked_business_snapshot,
    lock_contract_business_lines,
)
from apps.documents.contract_revision_transition import build_expected_signature_binding
from apps.documents.models import ContractRevisionProposal, DocumentInstance
from apps.documents.runtime import generate_document_instance_html
from apps.documents.services import generate_document_instance_pdf
from apps.identity.authorization import require_reservation_sensitive_actor

INITIAL_KEYS = {
    "titan": "titan.material_contract.v1",
    "hahitantsoa": "hahitantsoa.contract.v1",
}
AMENDMENT_KEYS = {
    "titan": "titan.material_amendment.v1",
    "hahitantsoa": "hahitantsoa.contract_amendment.v1",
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
        or document.amendment_sequence is not None
        or document.amendment_source_document_id is not None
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

    return _generate_bound_proposal(scope=scope, draft=draft, document=document, actor=actor)


def _generate_bound_proposal(
    *, scope, draft, document, actor, predecessor=None, candidate=None
):
    lines = lock_contract_business_lines(draft=draft) if candidate is None else candidate.lines
    selected_draft = draft if candidate is None else candidate.draft
    result = generate_document_instance_html(
        document_instance=document,
        actor=actor,
        capture_contract_revision=True,
        contract_candidate=candidate,
    )
    capture = result.contract_render_capture
    if _render_period(scope, capture) != (draft.start_at, draft.end_at):
        raise ValueError("Rendered period differs from the locked dossier.")
    issued = generate_document_instance_pdf(
        document_instance=result.document_instance,
        actor=actor,
        contract_render_capture=capture,
    )
    evidence = _read_artifacts(issued, capture)
    snapshot = capture_locked_business_snapshot(
        scope=scope,
        draft=selected_draft,
        lines=lines,
        capture=capture,
        revision=predecessor.revision_number + 1 if predecessor else 1,
        predecessor_sha256=predecessor.content_sha256 if predecessor else None,
    )
    content = {"render_capture": capture, "artifacts": evidence, "business_snapshot": snapshot}
    if candidate is not None:
        content["amendment_request"] = candidate.request
        content["amendment_base_snapshot"] = candidate.base_snapshot
    return persist_contract_revision_proposal(
        scope=scope,
        dossier_id=draft.pk,
        predecessor_id=predecessor.pk if predecessor else None,
        content=content,
        actor=actor,
    )


def _render_period(scope, capture):
    key = "reservation_draft" if scope == "titan" else "event_draft"
    try:
        context = capture["context"]["context"][key]
        start = datetime.fromisoformat(context["start_at"])
        end = datetime.fromisoformat(context["end_at"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Proposal lacks a valid rendered period.") from error
    if start.utcoffset() is None or end.utcoffset() is None or start >= end:
        raise ValueError("Proposal lacks a valid rendered period.")
    return start, end


def _verify_bound_chain(*, scope, draft, owner_field, proposal):
    chain = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=proposal)
    root_id = None
    period = None
    document_ids = set()
    for index, entry in enumerate(chain):
        content = entry["content"]
        capture, evidence = content.get("render_capture"), content.get("artifacts")
        if not isinstance(capture, dict) or not isinstance(evidence, dict):
            raise ValueError("Proposal has no render-bound artifact evidence.")
        identity = capture["identity"]
        document = DocumentInstance.objects.select_for_update().get(
            pk=identity["document_id"], **{owner_field: draft.pk}
        )
        if document.pk in document_ids:
            raise ValueError("A document cannot represent two revisions.")
        document_ids.add(document.pk)
        if index == 0:
            if (
                document.template_key != INITIAL_KEYS[scope]
                or document.amendment_sequence is not None
                or document.amendment_source_document_id is not None
            ):
                raise ValueError("Invalid initial contract identity.")
            root_id = document.pk
            period = _render_period(scope, capture)
        elif (
            document.template_key != AMENDMENT_KEYS[scope]
            or document.amendment_sequence != index
            or document.amendment_source_document_id != root_id
            or _render_period(scope, capture) != period
        ):
            raise ValueError("Invalid amendment sequence, source contract or period.")
        if _read_artifacts(document, capture) != evidence:
            raise ValueError("Stored artifacts differ from immutable proposal evidence.")
    return chain, root_id, period


@transaction.atomic
def generate_amendment_render_bound_proposal(
    *, scope, dossier_id, document_id, predecessor_id, actor
):
    """Qualify a new amendment over already selected dossier values, without applying it.

    The caller must supply a prepared amendment after selecting candidate business values.
    This is NOT authority to alter the dossier or to treat its predecessor as effective.
    The operational amendment/signature workflow must separately enforce these conditions.
    """
    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    if draft.is_deleted or draft.status not in {"draft", "confirmed"}:
        raise ValueError("Amendment requires an active dossier.")
    owner = {owner_field: draft.pk}
    predecessor = ContractRevisionProposal.objects.get(pk=predecessor_id, **owner)
    _, root_id, period = _verify_bound_chain(
        scope=scope, draft=draft, owner_field=owner_field, proposal=predecessor
    )
    if period != (draft.start_at, draft.end_at):
        raise ValueError("Amendment cannot change the contract period.")
    document = DocumentInstance.objects.select_for_update().filter(pk=document_id, **owner).first()
    other_field = "hahitantsoa_event_draft_id" if scope == "titan" else "reservation_draft_id"
    if (
        document is None
        or document.business_scope != scope
        or document.template_key != AMENDMENT_KEYS[scope]
        or getattr(document, other_field) is not None
        or document.customer_id != draft.customer_id
        or document.reservation_public_reference != draft.public_reference
        or document.status != "prepared"
        or document.amendment_sequence != predecessor.revision_number
        or document.amendment_source_document_id != root_id
    ):
        raise ValueError("Expected a new amendment with the next sequence and root contract.")
    return _generate_bound_proposal(
        scope=scope, draft=draft, document=document, actor=actor, predecessor=predecessor
    )


@transaction.atomic
def verify_initial_bound_proposal(*, scope, dossier_id, proposal_id, actor):
    """Verify current artifact bytes against immutable persisted initial evidence."""
    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    proposal = ContractRevisionProposal.objects.get(pk=proposal_id, **{owner_field: draft.pk})
    if proposal.revision_number != 1:
        raise ValueError("Expected a bound initial proposal.")
    chain, _, _ = _verify_bound_chain(
        scope=scope, draft=draft, owner_field=owner_field, proposal=proposal
    )
    return chain[0]["content"]["artifacts"]


@transaction.atomic
def verify_bound_proposal_chain(*, scope, dossier_id, proposal_id, actor):
    """Return only artifact identities and digests, not private rendered content."""
    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    proposal = ContractRevisionProposal.objects.get(pk=proposal_id, **{owner_field: draft.pk})
    chain, _, _ = _verify_bound_chain(
        scope=scope, draft=draft, owner_field=owner_field, proposal=proposal
    )
    return tuple(entry["content"]["artifacts"] for entry in chain)


@transaction.atomic
def get_bound_signature_target(*, scope, dossier_id, proposal_id, actor):
    """Expose a scoped signing target only after checking every persisted artifact.

    This is not an effective revision and does not start or verify any signature.
    A future trusted signing adapter must repeat relevant checks under application locks.
    """
    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    if draft.is_deleted or draft.status not in {"draft", "confirmed"}:
        raise ValueError("Signing target requires an active dossier.")
    proposal = ContractRevisionProposal.objects.get(pk=proposal_id, **{owner_field: draft.pk})
    _, _, period = _verify_bound_chain(
        scope=scope, draft=draft, owner_field=owner_field, proposal=proposal
    )
    if period != (draft.start_at, draft.end_at):
        raise ValueError("Dossier period differs from the signing target.")
    rows = []
    cursor = proposal
    while cursor is not None:
        rows.append((bytes(cursor.canonical_content), cursor.content_sha256))
        cursor = cursor.predecessor
    rows.reverse()
    return build_expected_signature_binding(scope=scope, dossier_id=draft.pk, revisions=rows)
