"""Persist new frozen proposals under the dossier lock; no signature or application."""

from django.db import transaction

from apps.audit.models import AuditEvent
from apps.documents.contract_revision_content import (
    freeze_contract_revision_content,
    verify_contract_revision_chain,
)
from apps.documents.models import ContractRevisionProposal
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.identity.authorization import require_reservation_sensitive_actor
from apps.reservations.models import ReservationDraft


def _scope_model(scope):
    if scope == "titan":
        return ReservationDraft, "reservation_draft_id"
    if scope == "hahitantsoa":
        return HahitantsoaEventDraft, "hahitantsoa_event_draft_id"
    raise ValueError("Unsupported contract scope.")


def read_proposal_chain(*, scope, dossier_id, proposal):
    """Resolve and verify a stored proposal's ancestry, not an effective version."""
    _, owner_field = _scope_model(scope)
    entries = []
    cursor = proposal
    seen = set()
    while cursor is not None:
        if cursor.pk in seen or getattr(cursor, owner_field) != dossier_id:
            raise ValueError("Invalid contract proposal ancestry.")
        seen.add(cursor.pk)
        entries.append(cursor)
        cursor = cursor.predecessor
    entries.reverse()
    verified = verify_contract_revision_chain(
        scope=scope,
        dossier_id=dossier_id,
        revisions=[(bytes(row.canonical_content), row.content_sha256) for row in entries],
    )
    if any(row.revision_number != payload["revision"] for row, payload in zip(entries, verified)):
        raise ValueError("Stored revision number mismatch.")
    return verified


@transaction.atomic
def persist_contract_revision_proposal(*, scope, dossier_id, predecessor_id, content, actor):
    """Store explicitly supplied new content, never infer history or update operational state.

    Caller must have obtained the proposal content under the appropriate business locks;
    this internal primitive does not validate rendering completeness or signature evidence.
    Multiple distinct proposals may compete for the same next version.
    """
    require_reservation_sensitive_actor(actor=actor)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    if draft.is_deleted or draft.status in {"cancelled", "archived"}:
        raise ValueError("Inactive dossier cannot receive a proposal.")
    owner = {owner_field: draft.pk}
    predecessor = None
    if predecessor_id is not None:
        predecessor = ContractRevisionProposal.objects.filter(pk=predecessor_id, **owner).first()
        if predecessor is None:
            raise ValueError("Unknown predecessor in this dossier.")
        read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=predecessor)
    number = predecessor.revision_number + 1 if predecessor else 1
    frozen, digest = freeze_contract_revision_content(
        scope=scope,
        dossier_id=draft.pk,
        revision=number,
        predecessor_sha256=predecessor.content_sha256 if predecessor else None,
        content=content,
    )
    proposal, created = ContractRevisionProposal.objects.get_or_create(
        content_sha256=digest,
        defaults={
            **owner,
            "revision_number": number,
            "predecessor": predecessor,
            "canonical_content": frozen,
            "created_by": actor,
        },
    )
    if (
        getattr(proposal, owner_field) != draft.pk
        or proposal.revision_number != number
        or proposal.predecessor_id != (predecessor.pk if predecessor else None)
        or bytes(proposal.canonical_content) != frozen
    ):
        raise ValueError("Stored proposal does not match the requested revision.")
    if created:
        AuditEvent.objects.create(
            actor=actor,
            action="contract_revision_proposal.created",
            target_type="contract_revision_proposal",
            target_id=str(proposal.pk),
            metadata={
                "scope": scope,
                "dossier_id": str(draft.pk),
                "revision_number": number,
                "content_sha256": digest,
            },
        )
    return proposal
