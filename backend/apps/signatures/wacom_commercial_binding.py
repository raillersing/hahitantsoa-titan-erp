"""TS-015 candidate: bind verified commercial proof to an explicit selection.

No Wacom SDK, licensing client, network, persistence or session completion.
Only a trusted server adapter may verify the ORIGINAL vendor artifact and
supply its independently established claims. A hash, a client assertion or a
successful return from this module is not proof of signer identity or consent.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from hmac import compare_digest
from uuid import UUID

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence import (
    MAX_ARTIFACT_BYTES,
    EvidenceReference,
    require_artifact_integrity,
)
from apps.signatures.frozen_policy_binding import require_frozen_policy
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.policies import SignaturePolicySnapshot
from apps.signatures.provider_registry import ProviderFacts, require_provider_selection

_PROVIDER = "wacom_commercial"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_PROOF_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ERROR = "signature_evidence_integrity_failed"


@dataclass(frozen=True, slots=True)
class CommercialProofClaims:
    """Server verifier output, never deserialized from an untrusted request.

    proof_id must be a stable, opaque, non-personal identifier in the provider
    namespace. The real adapter must establish all bindings independently,
    not just copy the expected values or compute an unverified artifact hash.
    """

    scope: ChallengeScope
    selection_sha256: str
    policy_sha256: str
    proof_id: str = field(repr=False)
    artifact_sha256: str
    artifact_size: int


@dataclass(frozen=True, slots=True)
class PreparedCommercialEvidence:
    reference: EvidenceReference
    claims: CommercialProofClaims = field(repr=False)


def prepare_wacom_commercial_evidence(
    *,
    scope: ChallengeScope,
    issued_selection_sha256: str,
    expected_policy_sha256: str,
    frozen_policy: SignaturePolicySnapshot,
    page_count: int,
    role: str,
    facts: ProviderFacts,
    now: datetime,
    evidence_id: UUID,
    artifact: bytes,
    verify_original_proof: Callable[[bytes], CommercialProofClaims],
) -> PreparedCommercialEvidence:
    """Validate a candidate without altering any request, quota or document.

    Caller must authenticate/authorize the participant, resolve the exact live
    session and persisted policy/selection, and provide current trusted facts
    for this operation (including its entitlement/quota accounting). It must
    use a qualified server verifier, independently check consent and legal
    permission BEFORE handling real proof, preserve the original bytes, and
    recheck state/expiry/entitlement under the transaction that consumes the
    session and writes evidence. Enforce unique provider proof IDs in durable
    storage. This function neither consumes a challenge nor prevents replay.
    """
    if (
        type(scope) is not ChallengeScope
        or scope.provider != _PROVIDER
        or not isinstance(issued_selection_sha256, str)
        or not _DIGEST.fullmatch(issued_selection_sha256)
        or not isinstance(evidence_id, UUID)
        or not evidence_id.int
        or type(artifact) is not bytes
        or not 0 < len(artifact) <= MAX_ARTIFACT_BYTES
        or not callable(verify_original_proof)
    ):
        raise SignatureLifecycleError(_ERROR)
    try:
        tenant_id = UUID(scope.tenant_id)
    except ValueError:
        raise SignatureLifecycleError(_ERROR) from None
    if str(tenant_id) != scope.tenant_id:
        raise SignatureLifecycleError(_ERROR)

    require_frozen_policy(
        frozen_policy, page_count=page_count, expected_sha256=expected_policy_sha256
    )
    rule = next((rule for rule in frozen_policy.ordered_roles if rule.role == role), None)
    if rule is None:
        raise SignatureLifecycleError("signature_policy_not_satisfied")
    selection = require_provider_selection(
        tenant_id=tenant_id,
        role_rule=rule,
        requested_provider=_PROVIDER,
        facts=facts,
        now=now,
    )
    if not compare_digest(selection.selection_sha256, issued_selection_sha256):
        raise SignatureLifecycleError("signature_provider_not_entitled")

    # Fail closed; do not expose provider exception messages or original bytes.
    try:
        claims = verify_original_proof(artifact)
    except Exception:
        raise SignatureLifecycleError(_ERROR) from None
    if (
        type(claims) is not CommercialProofClaims
        or type(claims.scope) is not ChallengeScope
        or claims.scope != scope
        or claims.selection_sha256 != issued_selection_sha256
        or claims.policy_sha256 != expected_policy_sha256
        or not isinstance(claims.proof_id, str)
        or not _PROOF_ID.fullmatch(claims.proof_id)
    ):
        raise SignatureLifecycleError(_ERROR)
    reference = EvidenceReference(evidence_id, claims.artifact_sha256, claims.artifact_size)
    require_artifact_integrity(reference, artifact)
    return PreparedCommercialEvidence(reference, claims)
