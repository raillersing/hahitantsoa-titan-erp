"""Candidate employee-only capture orchestration; never expose directly as HTTP.

The caller authenticates the actor and authorizes the exact current revision,
resolves the frozen policy and provider entitlement, and holds the business
revision lock before entering these services. The authorization database is
the existing ERP default alias. The signature alias must use the dedicated
schema and restricted runtime role. Revocation concurrency and the customer
signing flow require separate qualification.
"""

from uuid import UUID, uuid4

from django.db import connections, transaction

from apps.signatures.challenge import ChallengeScope
from apps.signatures.consent import ConsentAcceptance
from apps.signatures.employee_authorization import require_employee_operator
from apps.signatures.evidence import EvidenceReference
from apps.signatures.evidence_keys import EvidenceKeyProvider
from apps.signatures.finalization_transaction import require_finalization_vault_ready
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import SignatureParticipant, SignatureRequest
from apps.signatures.native_visual_record import stage_native_visual_record
from apps.signatures.policies import SignaturePolicySnapshot
from apps.signatures.session_issuance import IssuedNativeSession, issue_native_session

_ERROR = "signature_employee_access_denied"


def _locked_operator(
    *,
    actor: object,
    tenant_id: UUID,
    request_id: UUID,
    revision_id: UUID,
    participant_id: UUID,
    document_sha256: str,
    schema: str,
    using: str,
) -> str:
    if not connections[using].in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    require_finalization_vault_ready(schema=schema, using=using)
    try:
        request = (
            SignatureRequest.objects.using(using)
            .select_for_update()
            .get(
                pk=request_id,
                tenant_id=tenant_id,
                revision_id=revision_id,
                document_sha256=document_sha256,
            )
        )
        participant = (
            SignatureParticipant.objects.using(using)
            .select_for_update()
            .get(pk=participant_id, request=request)
        )
    except SignatureRequest.DoesNotExist, SignatureParticipant.DoesNotExist:
        raise SignatureLifecycleError(_ERROR) from None
    return require_employee_operator(
        actor=actor, tenant_id=tenant_id, role=participant.role, signer_ref=participant.signer_ref
    )


def issue_employee_session(
    *,
    actor: object,
    tenant_id: UUID,
    request_id: UUID,
    revision_id: UUID,
    participant_id: UUID,
    document_sha256: str,
    capabilities_sha256: str,
    frozen_policy: SignaturePolicySnapshot,
    page_count: int,
    schema: str,
    using: str = "default",
) -> IssuedNativeSession:
    """An assigned employee may start only their own operator capture."""
    if not connections[using].in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    with transaction.atomic(using=using):
        reference = _locked_operator(
            actor=actor,
            tenant_id=tenant_id,
            request_id=request_id,
            revision_id=revision_id,
            participant_id=participant_id,
            document_sha256=document_sha256,
            schema=schema,
            using=using,
        )
        issued = issue_native_session(
            tenant_id=tenant_id,
            request_id=request_id,
            revision_id=revision_id,
            participant_id=participant_id,
            document_sha256=document_sha256,
            capabilities_sha256=capabilities_sha256,
            frozen_policy=frozen_policy,
            page_count=page_count,
            using=using,
        )
        require_employee_operator(
            actor=actor, tenant_id=tenant_id, role="operator", signer_ref=reference
        )
    return issued


def stage_employee_visual_record(
    *,
    actor: object,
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
    key_provider: EvidenceKeyProvider,
    schema: str,
    using: str = "default",
) -> EvidenceReference:
    """Stage visual proof only; no contract marker or legal acceptance."""
    if not isinstance(expected_scope, ChallengeScope) or not isinstance(
        acceptance, ConsentAcceptance
    ):
        raise SignatureLifecycleError(_ERROR)
    if not connections[using].in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    try:
        tenant_id, request_id, revision_id, participant_id = (
            UUID(value)
            for value in (
                expected_scope.tenant_id,
                expected_scope.request_id,
                expected_scope.revision_id,
                expected_scope.participant_id,
            )
        )
    except ValueError:
        raise SignatureLifecycleError(_ERROR) from None
    with transaction.atomic(using=using):
        employee = _locked_operator(
            actor=actor,
            tenant_id=tenant_id,
            request_id=request_id,
            revision_id=revision_id,
            participant_id=participant_id,
            document_sha256=expected_scope.document_sha256,
            schema=schema,
            using=using,
        )
        if acceptance.actor_ref != employee or acceptance.signer_ref != employee:
            raise SignatureLifecycleError(_ERROR)
        reference = stage_native_visual_record(
            body=body,
            expected_scope=expected_scope,
            expected_policy_sha256=expected_policy_sha256,
            token=token,
            idempotency_key=idempotency_key,
            frozen_policy=frozen_policy,
            page_count=page_count,
            acceptance=acceptance,
            consent_text_sha256=consent_text_sha256,
            consent_locale=consent_locale,
            evidence_id=uuid4(),
            key_provider=key_provider,
            using=using,
        )
        require_employee_operator(
            actor=actor, tenant_id=tenant_id, role="operator", signer_ref=employee
        )
    return reference
