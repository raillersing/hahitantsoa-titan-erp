"""Pure ERP-side transition checks; no signature verification or operational writes.

A future server adapter must verify the signature with TitanSign and supply trusted
claims from that verification. Never accept these claims directly from an API client.
The caller must lock and read the current effective revision from authoritative
persistence, and perform availability/payment checks and application atomically.
"""

import re
from uuid import UUID

from apps.documents.contract_revision_content import verify_contract_revision_chain
from apps.documents.contract_revision_render import verify_contract_pdf_bytes


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Expected a lowercase SHA-256 digest.")
    return value


def _uuid(value):
    try:
        parsed = UUID(str(value))
    except (TypeError, ValueError) as error:
        raise ValueError("Expected a valid identifier.") from error
    return str(parsed)


def build_expected_signature_binding(*, scope, dossier_id, revisions):
    """Build an exact signing target from a trusted canonical proposal chain."""
    verified = verify_contract_revision_chain(
        scope=scope, dossier_id=dossier_id, revisions=revisions
    )
    if not verified:
        raise ValueError("A persisted contract proposal is required.")
    final = verified[-1]
    try:
        evidence = final["content"]["artifacts"]
        identity = evidence["identity"]
        document_id = _uuid(identity["document_id"])
        unsigned_pdf_sha256 = _digest(evidence["pdf"]["sha256"])
        render_capture = final["content"]["render_capture"]
        if identity != render_capture["identity"]:
            raise ValueError("Render and artifact identity differ.")
        if identity["scope"] != scope or identity["dossier_id"] != str(dossier_id):
            raise ValueError("Artifact belongs to a different dossier.")
        if evidence["html"] != render_capture["html"]:
            raise ValueError("Render and artifact HTML fingerprints differ.")
    except (KeyError, TypeError) as error:
        raise ValueError("Proposal lacks render-bound artifact evidence.") from error
    return {
        "scope": scope,
        "dossier_id": str(dossier_id),
        "revision": final["revision"],
        "predecessor_sha256": final["predecessor_sha256"],
        "content_sha256": revisions[-1][1],
        "document_id": document_id,
        "unsigned_pdf_sha256": unsigned_pdf_sha256,
    }


def validate_revision_application_binding(
    *, expected, verified_claims, signed_pdf_bytes, current_effective_sha256
):
    """Check a trusted verifier's claims against ERP state and signed artifact bytes.

    Return a disposition, not a signature proof or permission to mutate. An adapter
    must authenticate and validate the provider proof independently before invoking
    this check. A digest alone does not demonstrate a valid electronic signature.
    """
    if type(verified_claims) is not dict or type(expected) is not dict:
        raise ValueError("Verified server-side signature claims are required.")
    required = (
        "scope",
        "dossier_id",
        "revision",
        "predecessor_sha256",
        "content_sha256",
        "document_id",
        "unsigned_pdf_sha256",
    )
    if any(key not in expected or key not in verified_claims for key in required):
        raise ValueError("Signature binding is incomplete.")
    if any(
        type(verified_claims[key]) is not type(expected[key])
        or verified_claims[key] != expected[key]
        for key in required
    ):
        raise ValueError("Signature is bound to a different contract proposal.")
    _digest(expected["content_sha256"])
    _digest(expected["unsigned_pdf_sha256"])
    if expected["predecessor_sha256"] is not None:
        _digest(expected["predecessor_sha256"])
    if current_effective_sha256 is not None:
        _digest(current_effective_sha256)
    proof_id = verified_claims.get("proof_id")
    if not isinstance(proof_id, str) or not proof_id.strip():
        raise ValueError("Verified provider proof identity is required.")
    signed_digest = _digest(verified_claims.get("signed_pdf_sha256"))
    try:
        fingerprint = verify_contract_pdf_bytes(signed_pdf_bytes)
    except ValueError as error:
        raise ValueError("Signed PDF is invalid or exceeds the artifact bound.") from error
    if fingerprint["sha256"] != signed_digest:
        raise ValueError("Signed PDF differs from the verified artifact.")
    if current_effective_sha256 == expected["content_sha256"]:
        # Replay is only a candidate for idempotency. Persistence must additionally
        # check the original application operation and proof identity.
        return "already_effective_candidate"
    if current_effective_sha256 != expected["predecessor_sha256"]:
        raise ValueError("Effective predecessor has changed.")
    return "eligible_for_transactional_checks"
