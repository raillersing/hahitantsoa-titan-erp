"""Draft TS-011 -> TS-007/008 bridge, no HTTP endpoint or runtime activation.

Only trusted server callers can establish scope, authorization, frozen policy,
consent text, provider entitlement and a fresh server-owned evidence ID.
This stores canonical visual geometry through the existing encrypted record
primitive. It neither identifies the signer nor verifies a legal signature.
"""

from uuid import UUID

from apps.signatures.challenge import ChallengeScope
from apps.signatures.consent import ConsentAcceptance
from apps.signatures.evidence import EvidenceReference
from apps.signatures.evidence_keys import EvidenceKeyProvider
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.native_visual_submission import parse_visual_submission
from apps.signatures.transactions import stage_signature_record


def stage_native_visual_record(
    *,
    body: bytes,
    expected_scope: ChallengeScope,
    expected_policy_sha256: str,
    token: str,
    idempotency_key: UUID,
    ordered_roles: tuple[str, ...],
    acceptance: ConsentAcceptance,
    consent_version: str,
    consent_text_sha256: str,
    consent_locale: str,
    evidence_id: UUID,
    key_provider: EvidenceKeyProvider,
    using: str = "default",
) -> EvidenceReference:
    """Bind server-canonical bytes to the same single-use session and vault record.

    Caller owns the PostgreSQL transaction, with no external effects. Native
    visual capture is the only admitted method here; no implicit provider fallback.
    No client-supplied evidence hash, image, or biometric dynamics is trusted.
    """
    if (
        not isinstance(expected_scope, ChallengeScope)
        or expected_scope.provider != "native_web"
        or not isinstance(evidence_id, UUID)
        or not evidence_id.int
    ):
        raise SignatureLifecycleError("signature_capture_invalid")
    submission = parse_visual_submission(body, scope=expected_scope)
    reference = EvidenceReference(
        evidence_id, submission.submission_sha256, len(submission.canonical_bytes)
    )
    stage_signature_record(
        expected_scope=expected_scope,
        expected_policy_sha256=expected_policy_sha256,
        token=token,
        idempotency_key=idempotency_key,
        submission_sha256=submission.submission_sha256,
        ordered_roles=ordered_roles,
        acceptance=acceptance,
        consent_version=consent_version,
        consent_text_sha256=consent_text_sha256,
        consent_locale=consent_locale,
        evidence=reference,
        artifact=submission.canonical_bytes,
        key_provider=key_provider,
        using=using,
    )
    return reference
