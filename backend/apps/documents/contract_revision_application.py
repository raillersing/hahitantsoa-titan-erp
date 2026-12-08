"""ERP preflight for application receipts, with no operational mutation.

Verified claims must come from a trusted server-side verifier, never an API payload.
This read-only preflight does not authorize or commit an application. A future
transactional writer must repeat it within the actual business operation.
"""

from uuid import UUID

from django.db import transaction

from apps.documents.contract_revision_binding import get_bound_signature_target
from apps.documents.contract_revision_proposals import _scope_model, read_proposal_chain
from apps.documents.contract_revision_transition import validate_revision_application_binding
from apps.documents.contract_scan_review import PAPER_SCAN_PROVIDER, resolve_approved_paper_scan
from apps.documents.models import ContractRevisionApplication
from apps.identity.authorization import require_reservation_sensitive_actor


def _identifier(value, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError("Invalid provider proof identity.")
    return value


@transaction.atomic
def inspect_application_candidate(
    *,
    scope,
    dossier_id,
    proposal_id,
    operation_id,
    verified_claims,
    signed_pdf_bytes,
    actor,
):
    """Check lineage, scoped target and receipt identity under the dossier lock."""
    require_reservation_sensitive_actor(actor=actor)
    if not isinstance(operation_id, UUID) or type(verified_claims) is not dict:
        raise ValueError("A server-verified proof and operation UUID are required.")
    provider = _identifier(verified_claims.get("provider"), 64)
    proof_id = _identifier(verified_claims.get("proof_id"), 255)
    model, owner_field = _scope_model(scope)
    draft = model.objects.select_for_update().get(pk=dossier_id)
    owner = {owner_field: draft.pk}
    if provider == PAPER_SCAN_PROVIDER:
        trusted_claims, trusted_bytes = resolve_approved_paper_scan(
            scope=scope,
            dossier_id=draft.pk,
            proposal_id=proposal_id,
            review_id=proof_id,
            actor=actor,
        )
        if verified_claims != trusted_claims or signed_pdf_bytes != trusted_bytes:
            raise ValueError("Paper scan claims must match the persisted human review.")
    expected = get_bound_signature_target(
        scope=scope, dossier_id=draft.pk, proposal_id=proposal_id, actor=actor
    )
    receipts = ContractRevisionApplication.objects.filter(**owner)
    current = receipts.select_related("proposal").order_by("-revision_number").first()
    effective_digest = current.proposal.content_sha256 if current else None
    disposition = validate_revision_application_binding(
        expected=expected,
        verified_claims=verified_claims,
        signed_pdf_bytes=signed_pdf_bytes,
        current_effective_sha256=effective_digest,
    )
    operation = ContractRevisionApplication.objects.filter(operation_id=operation_id).first()
    proof = ContractRevisionApplication.objects.filter(provider=provider, proof_id=proof_id).first()

    if disposition == "already_effective_candidate":
        if (
            current is None
            or str(current.proposal_id) != str(proposal_id)
            or operation is None
            or proof is None
            or operation.pk != current.pk
            or proof.pk != current.pk
            or current.signed_pdf_sha256 != verified_claims["signed_pdf_sha256"]
        ):
            raise ValueError("Replay differs from the recorded application receipt.")
        return {
            "disposition": "recorded_replay",
            "receipt_id": str(current.pk),
            "current_effective_sha256": effective_digest,
        }
    if operation is not None or proof is not None:
        raise ValueError("Operation or provider proof is already recorded.")
    return {
        "disposition": "requires_transactional_application",
        "receipt_id": None,
        "current_effective_sha256": effective_digest,
    }


def require_bound_initial_application(*, scope, draft, document):
    """Prevent legacy mark-signed calls from bypassing newly bound contract evidence.

    Caller holds the dossier and document locks. Existing unbound history is not
    reclassified. This gate requires a receipt created by the trusted application
    writer in the same transaction or a previously completed application.
    """
    _, owner_field = _scope_model(scope)
    if not draft.contract_revision_proposals.exists():
        return
    receipt = (
        ContractRevisionApplication.objects.filter(**{owner_field: draft.pk}, revision_number=1)
        .select_related("proposal")
        .first()
    )
    if receipt is None:
        raise ValueError("A bound contract requires an approved application receipt.")
    chain = read_proposal_chain(scope=scope, dossier_id=draft.pk, proposal=receipt.proposal)
    content = chain[0]["content"]
    identity = content.get("artifacts", {}).get("identity", {})
    if identity.get("document_id") != str(document.pk):
        raise ValueError("The current contract differs from the applied initial proposal.")
