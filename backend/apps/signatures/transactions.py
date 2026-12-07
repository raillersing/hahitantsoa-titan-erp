"""Internal draft TS-007G consumption primitive; not a signature service.

Only use inside a caller-owned PostgreSQL transaction that will also persist
verified evidence and consent. Authorization, policy/participant order, document
immutability and evidence verification remain mandatory before production use.
All future writers must acquire locks in request, participant, session order.
"""

import hashlib
from uuid import UUID

from django.db import connections, transaction
from django.utils import timezone

from apps.signatures.challenge import ChallengeScope
from apps.signatures.completion import require_completion_preconditions
from apps.signatures.consent import ConsentAcceptance, consent_fingerprint
from apps.signatures.evidence import (
    EvidenceReference,
    evidence_manifest_fingerprint,
    require_artifact_integrity,
)
from apps.signatures.evidence_crypto import EvidenceBinding
from apps.signatures.evidence_keys import EvidenceKeyProvider, encrypt_with_provider
from apps.signatures.idempotency import completion_fingerprint
from apps.signatures.lifecycle import RequestState, SessionState, SignatureLifecycleError
from apps.signatures.models import (
    SignatureConsumptionReceipt,
    SignatureEvidenceEnvelope,
    SignatureParticipant,
    SignatureRecord,
    SignatureRequest,
    SignatureSession,
)
from apps.signatures.participants import (
    ParticipantOrderError,
    ParticipantStatus,
    require_participant_turn,
)


def consume_session_in_transaction(
    *,
    expected_scope: ChallengeScope,
    expected_policy_sha256: str,
    token: str,
    using: str = "default",
) -> None:
    """Consume one challenge, without committing or claiming a signature.

    Expected scope and policy must be independently established by the trusted
    caller, not accepted as client-supplied authorization. The caller must roll
    back on any failure and must not commit consumption without its evidence.
    """
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    if not isinstance(expected_scope, ChallengeScope):
        raise SignatureLifecycleError("signature_challenge_invalid")

    try:
        requests = SignatureRequest.objects.using(using).select_for_update()
        request = requests.get(
            pk=expected_scope.request_id,
            tenant_id=expected_scope.tenant_id,
            revision_id=expected_scope.revision_id,
        )
        participants = SignatureParticipant.objects.using(using).select_for_update()
        participant = participants.get(pk=expected_scope.participant_id, request=request)
        sessions = SignatureSession.objects.using(using).select_for_update()
        session = sessions.get(pk=expected_scope.session_id, participant=participant)
    except (
        SignatureRequest.DoesNotExist,
        SignatureParticipant.DoesNotExist,
        SignatureSession.DoesNotExist,
    ) as exc:
        raise SignatureLifecycleError("signature_challenge_invalid") from exc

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
    if actual_scope != expected_scope or request.policy_sha256 != expected_policy_sha256:
        raise SignatureLifecycleError("signature_challenge_invalid")

    # Sample the server clock only after obtaining the locks.
    now = timezone.now()
    if now < request.created_at or now < session.created_at:
        raise SignatureLifecycleError("signature_session_clock_invalid")
    if now >= request.expires_at:
        raise SignatureLifecycleError("signature_request_expired")

    already_consumed = (
        SignatureSession.objects.using(using)
        .filter(participant=participant, state=SessionState.CONSUMED.value)
        .exclude(pk=session.pk)
        .exists()
    )
    require_completion_preconditions(
        scope=actual_scope,
        token=token,
        stored_digest=session.challenge_digest,
        request_state=RequestState(request.state),
        session_state=SessionState(session.state),
        participant_already_signed=already_consumed,
        now=now,
        expires_at=session.expires_at,
    )
    updated = (
        SignatureSession.objects.using(using)
        .filter(pk=session.pk, state=SessionState.ACTIVE.value)
        .update(state=SessionState.CONSUMED.value, consumed_at=now)
    )
    if updated != 1:
        raise SignatureLifecycleError("signature_session_already_consumed")


def record_session_consumption(
    *,
    expected_scope: ChallengeScope,
    expected_policy_sha256: str,
    token: str,
    idempotency_key: UUID,
    submission_sha256: str,
    ordered_roles: tuple[str, ...],
    acceptance: ConsentAcceptance,
    consent_version: str,
    consent_text_sha256: str,
    consent_locale: str,
    using: str = "default",
) -> None:
    """Persist a fingerprint alongside consumption within the caller's transaction.

    The key is scoped to a session. This is not evidence of a signature or an
    authorization to return a prior result. The trusted caller supplies the roles
    from the verified frozen policy. Prior receipts establish consumption order
    only, not signature validity. Retries still fail closed until the evidence
    and authorized result lookup are implemented.
    """
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    if not isinstance(idempotency_key, UUID) or not idempotency_key.int:
        raise SignatureLifecycleError("signature_idempotency_key_invalid")
    submission_fingerprint = completion_fingerprint(expected_scope, submission_sha256)

    # Savepoint: a failed receipt insert must undo consumption even if the caller
    # catches the database exception and continues its outer transaction.
    with transaction.atomic(using=using):
        consume_session_in_transaction(
            expected_scope=expected_scope,
            expected_policy_sha256=expected_policy_sha256,
            token=token,
            using=using,
        )
        # The request lock acquired above serializes every cooperating writer.
        # Evaluate the prior consumption prefix, excluding this unreceipted write.
        participants = SignatureParticipant.objects.using(using).select_for_update()
        rows = list(participants.filter(request_id=expected_scope.request_id).order_by("position"))
        previous = (
            SignatureSession.objects.using(using)
            .filter(
                participant__request_id=expected_scope.request_id,
                state=SessionState.CONSUMED.value,
            )
            .exclude(pk=expected_scope.session_id)
        )
        consumed_ids = set(previous.values_list("participant_id", flat=True))
        receipted_ids = set(
            previous.filter(signatureconsumptionreceipt__isnull=False).values_list(
                "participant_id", flat=True
            )
        )
        if consumed_ids != receipted_ids:
            raise SignatureLifecycleError("signature_policy_not_satisfied")
        statuses = tuple(
            ParticipantStatus(str(row.pk), row.role, row.pk in receipted_ids) for row in rows
        )
        try:
            require_participant_turn(
                ordered_roles=ordered_roles,
                participants=statuses,
                participant_id=expected_scope.participant_id,
            )
        except ParticipantOrderError as exc:
            raise SignatureLifecycleError(str(exc)) from exc
        session = SignatureSession.objects.using(using).get(pk=expected_scope.session_id)
        signer = next(row for row in rows if str(row.pk) == expected_scope.participant_id)
        consent_digest = consent_fingerprint(
            acceptance,
            scope=expected_scope,
            policy_sha256=expected_policy_sha256,
            version=consent_version,
            text_sha256=consent_text_sha256,
            locale=consent_locale,
            signer_ref=signer.signer_ref,
            starts_at=session.created_at,
            ends_at=session.consumed_at,
        )
        fingerprint = hashlib.sha256(
            f"titansign-consumption-v2:{submission_fingerprint}:{consent_digest}".encode("ascii")
        ).hexdigest()
        SignatureConsumptionReceipt.objects.using(using).create(
            session_id=expected_scope.session_id,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
            consent_sha256=consent_digest,
        )


def stage_signature_record(
    *,
    expected_scope: ChallengeScope,
    expected_policy_sha256: str,
    token: str,
    idempotency_key: UUID,
    submission_sha256: str,
    ordered_roles: tuple[str, ...],
    acceptance: ConsentAcceptance,
    consent_version: str,
    consent_text_sha256: str,
    consent_locale: str,
    evidence: EvidenceReference,
    artifact: bytes,
    key_provider: EvidenceKeyProvider,
    using: str = "default",
) -> None:
    """Stage encrypted, unverified proof atomically with receipt and consumption.

    No signature is validated here. The caller must not expose this primitive
    until the vault, authorization, evidence verification and migrations exist.
    """
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")

    require_artifact_integrity(evidence, artifact)

    with transaction.atomic(using=using):
        record_session_consumption(
            expected_scope=expected_scope,
            expected_policy_sha256=expected_policy_sha256,
            token=token,
            idempotency_key=idempotency_key,
            submission_sha256=submission_sha256,
            ordered_roles=ordered_roles,
            acceptance=acceptance,
            consent_version=consent_version,
            consent_text_sha256=consent_text_sha256,
            consent_locale=consent_locale,
            using=using,
        )
        receipts = SignatureConsumptionReceipt.objects.using(using)
        receipt = receipts.get(pk=expected_scope.session_id)
        manifest_digest = evidence_manifest_fingerprint(
            scope=expected_scope,
            reference=evidence,
            receipt_fingerprint=receipt.fingerprint,
            consent_sha256=receipt.consent_sha256,
        )
        record = SignatureRecord.objects.using(using).create(
            receipt=receipt,
            evidence_id=evidence.evidence_id,
            artifact_sha256=evidence.artifact_sha256,
            artifact_size=evidence.artifact_size,
            manifest_sha256=manifest_digest,
        )
        binding = EvidenceBinding(
            scope=expected_scope,
            reference=evidence,
            receipt_fingerprint=receipt.fingerprint,
            consent_sha256=receipt.consent_sha256,
            manifest_sha256=manifest_digest,
        )
        envelope = encrypt_with_provider(
            provider=key_provider,
            binding=binding,
            artifact=artifact,
        )
        SignatureEvidenceEnvelope.objects.using(using).create(
            record=record,
            version=envelope.version,
            key_ref=envelope.key_ref,
            nonce=envelope.nonce,
            wrapped_key=envelope.wrapped_key,
            ciphertext=envelope.ciphertext,
        )
