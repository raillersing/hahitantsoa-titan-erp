"""Qualification services for new render-bound contract and amendment proposals.

No API or automatic production workflow invokes this service. It deliberately does
not reconstruct old contracts, apply amendments, select an effective version or sign.
"""

from datetime import datetime

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.documents.contract_revision_proposals import (
    _scope_model,
    persist_contract_revision_proposal,
    read_proposal_chain,
)
from apps.documents.contract_revision_render import (
    read_contract_artifact,
    verify_contract_artifact_bytes,
    verify_contract_pdf_bytes,
)
from apps.documents.contract_revision_snapshot import (
    capture_locked_business_snapshot,
    lock_contract_business_lines,
)
from apps.documents.contract_revision_transition import build_expected_signature_binding
from apps.documents.models import (
    ContractRevisionApplication,
    ContractRevisionProposal,
    DocumentInstance,
)
from apps.documents.runtime import generate_document_instance_html
from apps.documents.services import (
    create_document_instance_from_hahitantsoa_event_draft,
    create_document_instance_from_reservation_draft,
    generate_document_instance_pdf,
    prepare_contract_from_proforma,
)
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


def has_legacy_contract_history(draft):
    return (
        draft.document_instances.filter(template_key__in=CONTRACT_KEYS)
        .filter(
            Q(status__in=("generated", "issued", "voided"))
            | Q(pdf_generated_at__isnull=False)
            | (Q(storage_path__isnull=False) & ~Q(storage_path=""))
            | (Q(pdf_storage_path__isnull=False) & ~Q(pdf_storage_path=""))
            | (Q(content_checksum__isnull=False) & ~Q(content_checksum=""))
            | (Q(pdf_content_checksum__isnull=False) & ~Q(pdf_content_checksum=""))
        )
        .exists()
    )


def _current_initial_proposal(*, scope, draft, owner):
    """Resolve one current root and verify the explicit replacement lineage."""
    roots = list(draft.contract_revision_proposals.filter(revision_number=1))
    if not roots:
        return None, None, None
    entries = {}
    for root in roots:
        content = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=root)[0]["content"]
        identity = content.get("artifacts", {}).get("identity", {})
        document = DocumentInstance.objects.select_for_update().get(
            pk=identity.get("document_id"), template_key=INITIAL_KEYS[scope], **owner
        )
        entries[str(root.pk)] = (root, document, content)
    active = [entry for entry in entries.values() if entry[1].status in ("generated", "issued")]
    if len(active) != 1:
        raise ValueError("Conflicting initial proposals require review.")
    current = active[0]
    cursor = current
    seen = {str(cursor[0].pk)}
    while cursor[2].get("replaces_initial") is not None:
        link = cursor[2]["replaces_initial"]
        if not isinstance(link, dict) or set(link) != {"proposal_id", "content_sha256", "reason"}:
            raise ValueError("Invalid initial proposal replacement link.")
        previous = entries.get(link["proposal_id"])
        if (
            previous is None
            or link["proposal_id"] in seen
            or previous[0].content_sha256 != link["content_sha256"]
            or previous[1].status != "voided"
            or previous[1].voided_at is None
            or previous[1].voided_by_id is None
            or previous[1].valid_until is None
            or previous[1].void_reason != link["reason"]
        ):
            raise ValueError("Invalid initial proposal replacement lineage.")
        seen.add(link["proposal_id"])
        cursor = previous
    if seen != set(entries):
        raise ValueError("Conflicting initial proposals require review.")
    return current


@transaction.atomic
def read_retired_initial_pdf(*, scope, dossier_id, document_id, actor):
    """Read exact retained bytes of a replaced initial proposal, never a signing target."""
    from django.core.files.storage import default_storage

    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    owner = {owner_field: draft.pk}
    current, _, _ = _current_initial_proposal(scope=scope, draft=draft, owner=owner)
    if current is None:
        raise ValueError("No verified replacement history.")
    document = DocumentInstance.objects.select_for_update().get(
        pk=document_id, template_key=INITIAL_KEYS[scope], status="voided", **owner
    )
    matches = []
    for root in draft.contract_revision_proposals.filter(revision_number=1).exclude(pk=current.pk):
        content = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=root)[0]["content"]
        evidence = content.get("artifacts", {})
        if evidence.get("identity", {}).get("document_id") == str(document.pk):
            matches.append(evidence)
    if len(matches) != 1:
        raise ValueError("Document is not an explicitly replaced initial proposal.")
    data = read_contract_artifact(storage=default_storage, path=document.pdf_storage_path)
    fingerprint = verify_contract_pdf_bytes(data)
    if (
        fingerprint != matches[0].get("pdf")
        or fingerprint["sha256"] != document.pdf_content_checksum
    ):
        raise ValueError("Retired PDF integrity mismatch.")
    return data


@transaction.atomic
def prepare_initial_contract_proposal(
    *,
    scope,
    dossier_id,
    actor,
    document_id=None,
    proforma_id=None,
    replace_proposal_id=None,
    replacement_reason=None,
):
    """Prepare V1 or explicitly replace an unsigned V1 under the dossier lock."""
    require_reservation_sensitive_actor(actor=actor)
    if document_id is not None and proforma_id is not None:
        raise ValueError("Choose a prepared contract or a source proforma.")
    if replace_proposal_id is not None:
        if (
            proforma_id is not None
            or not isinstance(replacement_reason, str)
            or not replacement_reason.strip()
            or len(replacement_reason) > 2000
        ):
            raise ValueError("Explicit replacement reason and fresh contract required.")
        replacement_reason = replacement_reason.strip()
    elif replacement_reason is not None:
        raise ValueError("Replacement requires an exact prior proposal.")
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    if (
        draft.is_deleted
        or draft.status != "draft"
        or draft.contract_signed_at is not None
        or draft.contract_signed_by_id is not None
        or draft.required_deposit_received_at is not None
        or draft.required_deposit_received_by_id is not None
        or draft.payments.exists()
    ):
        raise ValueError("Initial proposal requires an active, unsigned and unpaid draft.")
    owner = {owner_field: draft.pk}
    source = None
    if proforma_id is not None:
        source = DocumentInstance.objects.select_for_update().get(pk=proforma_id, **owner)
        if (
            source.template_key != f"{scope}.proforma.v1"
            or source.business_scope != scope
            or source.customer_id != draft.customer_id
            or source.reservation_public_reference != draft.public_reference
        ):
            raise ValueError("Invalid source proforma.")
        latest_proforma = (
            draft.document_instances.filter(template_key=source.template_key, status="issued")
            .order_by("-created_at", "-id")
            .first()
        )
        if latest_proforma is None or latest_proforma.pk != source.pk:
            raise ValueError("Select the latest issued proforma.")
    proposal, doc, content = _current_initial_proposal(scope=scope, draft=draft, owner=owner)
    if proposal is not None:
        target = get_bound_signature_target(
            scope=scope, dossier_id=draft.pk, proposal_id=proposal.pk, actor=actor
        )
        if str(doc.pk) != target["document_id"]:
            raise ValueError("Current proposal document identity differs.")
        if replace_proposal_id is not None:
            link = content.get("replaces_initial")
            if link and link["proposal_id"] == str(replace_proposal_id):
                if link["reason"] != replacement_reason or (
                    document_id is not None and doc.pk != document_id
                ):
                    raise ValueError("Replacement retry differs from the recorded operation.")
                return proposal
            if proposal.pk != replace_proposal_id:
                raise ValueError("Only the current initial proposal can be replaced.")
            return _replace_unsigned_initial(
                scope=scope,
                draft=draft,
                owner=owner,
                proposal=proposal,
                document=doc,
                replacement_id=document_id,
                reason=replacement_reason,
                actor=actor,
            )
        if document_id is not None and doc.pk != document_id:
            raise ValueError("A different initial proposal already exists.")
        if source is not None and doc.notes != f"Converted from proforma {source.pk}":
            raise ValueError("The existing proposal belongs to a different source proforma.")
        if doc.valid_until is not None and doc.valid_until <= timezone.now():
            raise ValueError("The initial proposal has expired.")
        return proposal
    if replace_proposal_id is not None:
        raise ValueError("No initial proposal exists to replace.")
    if has_legacy_contract_history(draft):
        raise ValueError("Historical contract artifacts cannot be retroactively bound.")
    if source is not None:
        document, _ = prepare_contract_from_proforma(document_instance_id=source.pk, actor=actor)
        document_id = document.pk
    elif document_id is None:
        prepared = list(
            draft.document_instances.select_for_update()
            .filter(template_key=INITIAL_KEYS[scope], status="prepared")
            .order_by("pk")[:2]
        )
        if len(prepared) > 1:
            raise ValueError("Multiple prepared contracts require explicit selection.")
        if prepared:
            document_id = prepared[0].pk
        elif scope == "titan":
            document = create_document_instance_from_reservation_draft(
                reservation_draft=draft, template_key=INITIAL_KEYS[scope], actor=actor
            )
            document_id = document.pk
        else:
            document = create_document_instance_from_hahitantsoa_event_draft(
                event_draft=draft, template_key=INITIAL_KEYS[scope], actor=actor
            )
            document_id = document.pk
    return generate_initial_render_bound_proposal(
        scope=scope, dossier_id=draft.pk, document_id=document_id, actor=actor
    )


def can_replace_unsigned_initial(*, draft, owner, proposal):
    return (
        draft.status == "draft"
        and not draft.is_deleted
        and draft.contract_signed_at is None
        and draft.contract_signed_by_id is None
        and draft.required_deposit_received_at is None
        and draft.required_deposit_received_by_id is None
        and not draft.payments.exists()
        and not draft.contract_revision_proposals.exclude(revision_number=1).exists()
        and not ContractRevisionApplication.objects.filter(**owner).exists()
        and not proposal.scan_reviews.filter(approved=True).exists()
    )


def _replace_unsigned_initial(
    *, scope, draft, owner, proposal, document, replacement_id, reason, actor
):
    now = timezone.now()
    if document.valid_until is None:
        raise ValueError("Replacement requires an existing contract with explicit validity.")
    if not can_replace_unsigned_initial(draft=draft, owner=owner, proposal=proposal):
        raise ValueError("Existing signature evidence or amendments require separate review.")
    current_documents = list(
        draft.document_instances.select_for_update()
        .filter(template_key__in=CONTRACT_KEYS, status__in=("generated", "issued"))
        .order_by("pk")
    )
    if [row.pk for row in current_documents] != [document.pk]:
        raise ValueError("Conflicting contract documents require review.")
    if replacement_id is None and scope == "titan":
        replacement = create_document_instance_from_reservation_draft(
            reservation_draft=draft, template_key=INITIAL_KEYS[scope], actor=actor
        )
    elif replacement_id is None:
        replacement = create_document_instance_from_hahitantsoa_event_draft(
            event_draft=draft, template_key=INITIAL_KEYS[scope], actor=actor
        )
    else:
        replacement = DocumentInstance.objects.select_for_update().get(pk=replacement_id, **owner)
    other_field = "hahitantsoa_event_draft_id" if scope == "titan" else "reservation_draft_id"
    if (
        replacement.business_scope != scope
        or replacement.template_key != INITIAL_KEYS[scope]
        or getattr(replacement, other_field) is not None
        or replacement.customer_id != draft.customer_id
        or replacement.reservation_public_reference != draft.public_reference
        or replacement.status != "prepared"
        or replacement.amendment_sequence is not None
        or replacement.amendment_source_document_id is not None
        or replacement.valid_until is None
        or replacement.valid_until <= now
    ):
        raise ValueError("Expected a fresh prepared contract with explicit future validity.")
    replacement.document_reference = (
        f"{replacement.document_reference[:55]}-{replacement.pk.hex[:8]}"
    )
    replacement.save(update_fields=["document_reference", "updated_at"])
    link = {
        "proposal_id": str(proposal.pk),
        "content_sha256": proposal.content_sha256,
        "reason": reason,
    }
    new = _generate_bound_proposal(
        scope=scope, draft=draft, document=replacement, actor=actor, replaces_initial=link
    )
    document.status = "voided"
    document.voided_at = now
    document.voided_by = actor
    document.void_reason = reason
    document.save(update_fields=["status", "voided_at", "voided_by", "void_reason", "updated_at"])
    AuditEvent.objects.create(
        actor=actor,
        action="contract_revision_proposal.replaced",
        target_type="contract_revision_proposal",
        target_id=str(new.pk),
        metadata={"scope": scope, "dossier_id": str(draft.pk), "previous_id": str(proposal.pk)},
    )
    return new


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
    *,
    scope,
    draft,
    document,
    actor,
    predecessor=None,
    candidate=None,
    replaces_initial=None,
    preparation_operation=None,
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
    if replaces_initial is not None:
        content["replaces_initial"] = replaces_initial
    if candidate is not None:
        content["amendment_request"] = candidate.request
        content["amendment_base_snapshot"] = candidate.base_snapshot
    if preparation_operation is not None:
        content["preparation_operation"] = preparation_operation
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
