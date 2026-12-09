"""Draft TS-011 -> TS-007/008 bridge, no HTTP endpoint or runtime activation.

Only trusted server callers can establish scope, authorization, frozen policy,
consent text, provider entitlement and a fresh server-owned evidence ID.
This stores canonical visual geometry through the existing encrypted record
primitive. It neither identifies the signer nor verifies a legal signature.
"""

from uuid import UUID

from django.db import connections, transaction

from apps.signatures.challenge import ChallengeScope
from apps.signatures.consent import ConsentAcceptance
from apps.signatures.evidence import EvidenceReference
from apps.signatures.evidence_keys import EvidenceKeyProvider
from apps.signatures.frozen_policy_binding import require_frozen_policy, require_native_role
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import SignatureParticipant, SignatureRequest
from apps.signatures.native_visual_submission import parse_visual_submission
from apps.signatures.policies import SignaturePolicySnapshot
from apps.signatures.transactions import stage_signature_record


def stage_native_visual_record(
    *,
    body: bytes,
    expected_scope: ChallengeScope,
    expected_policy_sha256: str,
    token: str,
    idempotency_key: UUID,
    frozen_policy: SignaturePolicySnapshot,
    page_count: int,
    acceptance: ConsentAcceptance,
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
    ordered_roles = require_frozen_policy(
        frozen_policy, page_count=page_count, expected_sha256=expected_policy_sha256
    )
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    with transaction.atomic(using=using):
        # Match the existing Core lock order: request, participant, then session.
        try:
            request = (
                SignatureRequest.objects.using(using)
                .select_for_update()
                .get(
                    pk=expected_scope.request_id,
                    tenant_id=expected_scope.tenant_id,
                    revision_id=expected_scope.revision_id,
                    document_sha256=expected_scope.document_sha256,
                    policy_sha256=expected_policy_sha256,
                )
            )
            participant = (
                SignatureParticipant.objects.using(using)
                .select_for_update()
                .get(pk=expected_scope.participant_id, request=request)
            )
        except SignatureRequest.DoesNotExist, SignatureParticipant.DoesNotExist:
            raise SignatureLifecycleError("signature_challenge_invalid") from None
        require_native_role(frozen_policy, role=participant.role)
        stage_signature_record(
            expected_scope=expected_scope,
            expected_policy_sha256=expected_policy_sha256,
            token=token,
            idempotency_key=idempotency_key,
            submission_sha256=submission.submission_sha256,
            ordered_roles=ordered_roles,
            acceptance=acceptance,
            consent_version=frozen_policy.consent_version,
            consent_text_sha256=consent_text_sha256,
            consent_locale=consent_locale,
            evidence=reference,
            artifact=submission.canonical_bytes,
            key_provider=key_provider,
            using=using,
        )
    return reference
