"""Draft evidence retrieval primitive, not an authorized download endpoint.

Only a trusted caller may supply the scope, evidence ID and expected key
reference after establishing access rights. No signature authenticity is inferred.
"""

from uuid import UUID, uuid4

from django.utils import timezone

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence import EvidenceReference, require_manifest_integrity
from apps.signatures.evidence_access import EvidenceReadGrant, require_evidence_read
from apps.signatures.evidence_audit import append_read_event
from apps.signatures.evidence_crypto import EncryptedEvidence, EvidenceBinding
from apps.signatures.evidence_keys import EvidenceKeyProvider, decrypt_with_provider
from apps.signatures.lifecycle import SessionState, SignatureLifecycleError
from apps.signatures.models import SignatureEvidenceEnvelope

_ERROR = "signature_evidence_integrity_failed"


def read_staged_evidence(
    *,
    expected_scope: ChallengeScope,
    expected_evidence_id: UUID,
    expected_policy_sha256: str,
    expected_key_ref: str,
    key_provider: EvidenceKeyProvider,
    using: str = "default",
) -> bytes:
    """Read one consistent joined row snapshot and verify before returning bytes.

    This is an internal draft. Scope matching is not actor authorization.
    The caller must independently authorize access and supply trusted metadata.
    """
    if not isinstance(expected_scope, ChallengeScope):
        raise SignatureLifecycleError(_ERROR)
    if not isinstance(expected_evidence_id, UUID) or not expected_evidence_id.int:
        raise SignatureLifecycleError(_ERROR)
    try:
        tenant_id = UUID(expected_scope.tenant_id)
        request_id = UUID(expected_scope.request_id)
    except ValueError:
        raise SignatureLifecycleError(_ERROR) from None

    envelopes = SignatureEvidenceEnvelope.objects.using(using).select_related(
        "record__receipt__session__participant__request"
    )
    try:
        stored = envelopes.get(
            pk=expected_scope.session_id,
            record__evidence_id=expected_evidence_id,
            record__receipt__session__state=SessionState.CONSUMED.value,
            record__receipt__session__consumed_at__isnull=False,
            record__receipt__session__participant__request_id=request_id,
            record__receipt__session__participant__request__tenant_id=tenant_id,
            record__receipt__session__participant__request__policy_sha256=expected_policy_sha256,
        )
    except SignatureEvidenceEnvelope.DoesNotExist:
        raise SignatureLifecycleError(_ERROR) from None

    record = stored.record
    receipt = record.receipt
    session = receipt.session
    participant = session.participant
    request = participant.request
    try:
        actual_scope = ChallengeScope(
            session_id=session.pk,
            tenant_id=str(request.tenant_id),
            request_id=str(request.pk),
            revision_id=str(request.revision_id),
            participant_id=str(participant.pk),
            provider=session.provider,
            capabilities_sha256=session.capabilities_sha256,
            document_sha256=request.document_sha256,
        )
    except ValueError:
        raise SignatureLifecycleError(_ERROR) from None
    if actual_scope != expected_scope or stored.key_ref != expected_key_ref:
        raise SignatureLifecycleError(_ERROR)

    reference = EvidenceReference(record.evidence_id, record.artifact_sha256, record.artifact_size)
    binding = EvidenceBinding(
        scope=actual_scope,
        reference=reference,
        receipt_fingerprint=receipt.fingerprint,
        consent_sha256=receipt.consent_sha256,
        manifest_sha256=record.manifest_sha256,
    )
    require_manifest_integrity(
        scope=binding.scope,
        reference=binding.reference,
        receipt_fingerprint=binding.receipt_fingerprint,
        consent_sha256=binding.consent_sha256,
        expected_manifest_sha256=binding.manifest_sha256,
    )
    envelope = EncryptedEvidence(
        version=stored.version,
        key_ref=stored.key_ref,
        nonce=bytes(stored.nonce),
        wrapped_key=bytes(stored.wrapped_key),
        ciphertext=bytes(stored.ciphertext),
    )
    return decrypt_with_provider(
        provider=key_provider,
        binding=binding,
        envelope=envelope,
        expected_key_ref=expected_key_ref,
    )


def read_authorized_evidence(
    *,
    grant: EvidenceReadGrant,
    expected_scope: ChallengeScope,
    expected_evidence_id: UUID,
    expected_policy_sha256: str,
    expected_key_ref: str,
    key_provider: EvidenceKeyProvider,
    audit_using: str,
    using: str = "default",
) -> bytes:
    """Draft employee-only read boundary with mandatory committed audit events.

    The caller must resolve current identity/object permissions and trusted DB
    aliases. release_ready records the decision to return, not client receipt.
    """
    audit_facts = {
        "audit_using": audit_using,
        "read_using": using,
        "attempt_id": uuid4(),
        "grant": grant,
    }
    append_read_event(**audit_facts, outcome="attempt")
    try:
        require_evidence_read(
            grant=grant,
            scope=expected_scope,
            evidence_id=expected_evidence_id,
            now=timezone.now(),
        )
        artifact = read_staged_evidence(
            expected_scope=expected_scope,
            expected_evidence_id=expected_evidence_id,
            expected_policy_sha256=expected_policy_sha256,
            expected_key_ref=expected_key_ref,
            key_provider=key_provider,
            using=using,
        )
        require_evidence_read(
            grant=grant,
            scope=expected_scope,
            evidence_id=expected_evidence_id,
            now=timezone.now(),
        )
    except SignatureLifecycleError as exc:
        outcome = "denied" if exc.code == "signature_evidence_access_denied" else "failed"
        append_read_event(**audit_facts, outcome=outcome)
        raise
    except Exception:
        append_read_event(**audit_facts, outcome="failed")
        raise SignatureLifecycleError(_ERROR) from None
    append_read_event(**audit_facts, outcome="release_ready")
    return artifact
