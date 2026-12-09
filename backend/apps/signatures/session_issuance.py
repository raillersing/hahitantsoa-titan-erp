"""TS-007 native session issuance candidate, not an exposed endpoint.

Caller must authenticate the actor, verify signer authority, frozen document
and provider entitlement/capabilities, and hold any required revision lock.
Return the transient challenge only after the outer transaction commits.
Never log the challenge or silently replace a live session.
"""

import re
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from django.db import connections, transaction
from django.utils import timezone

from apps.signatures.challenge import ChallengeScope, issue_challenge
from apps.signatures.frozen_policy_binding import require_frozen_policy, require_native_role
from apps.signatures.lifecycle import (
    RequestState,
    SessionState,
    SignatureLifecycleError,
    require_request_transition,
    require_session_transition,
)
from apps.signatures.models import (
    SignatureEvidenceEnvelope,
    SignatureParticipant,
    SignatureRequest,
    SignatureSession,
)
from apps.signatures.participants import (
    ParticipantOrderError,
    ParticipantStatus,
    require_participant_turn,
)
from apps.signatures.policies import SignaturePolicySnapshot

_DIGEST = re.compile(r"[0-9a-f]{64}")
_ERROR = "signature_session_issuance_invalid"


@dataclass(frozen=True, slots=True)
class IssuedNativeSession:
    scope: ChallengeScope
    token: str = field(repr=False)


def issue_native_session(
    *,
    tenant_id: UUID,
    request_id: UUID,
    revision_id: UUID,
    participant_id: UUID,
    document_sha256: str,
    capabilities_sha256: str,
    frozen_policy: SignaturePolicySnapshot,
    page_count: int,
    using: str = "default",
) -> IssuedNativeSession:
    """Issue a single active native_web session for the next ordered role."""
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    if any(
        not isinstance(value, UUID) or not value.int
        for value in (tenant_id, request_id, revision_id, participant_id)
    ) or any(
        not isinstance(value, str) or not _DIGEST.fullmatch(value)
        for value in (document_sha256, capabilities_sha256)
    ):
        raise SignatureLifecycleError(_ERROR)
    with transaction.atomic(using=using):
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
        except SignatureRequest.DoesNotExist:
            raise SignatureLifecycleError(_ERROR) from None
        current = RequestState(request.state)
        if current not in (
            RequestState.READY,
            RequestState.IN_PROGRESS,
            RequestState.PARTIALLY_SIGNED,
        ):
            raise SignatureLifecycleError(_ERROR)
        roles = require_frozen_policy(
            frozen_policy, page_count=page_count, expected_sha256=request.policy_sha256
        )
        participants = list(
            SignatureParticipant.objects.using(using)
            .select_for_update()
            .filter(request=request)
            .order_by("position")
        )
        if any(row.position != index for index, row in enumerate(participants, start=1)):
            raise SignatureLifecycleError(_ERROR)
        selected = next((row for row in participants if row.pk == participant_id), None)
        if selected is None:
            raise SignatureLifecycleError(_ERROR)
        require_native_role(frozen_policy, role=selected.role)
        sessions = SignatureSession.objects.using(using)
        consumed = dict(
            sessions.filter(
                participant__request=request, state=SessionState.CONSUMED.value
            ).values_list("pk", "participant_id")
        )
        # A receipt alone is not a staged proof. Require the full envelope chain.
        complete = set(
            SignatureEvidenceEnvelope.objects.using(using)
            .filter(pk__in=consumed)
            .values_list("pk", flat=True)
        )
        if complete != set(consumed):
            raise SignatureLifecycleError("signature_policy_not_satisfied")
        prior_ids = set(consumed.values())
        try:
            require_participant_turn(
                ordered_roles=roles,
                participants=tuple(
                    ParticipantStatus(str(row.pk), row.role, row.pk in prior_ids)
                    for row in participants
                ),
                participant_id=str(participant_id),
            )
        except ParticipantOrderError as exc:
            raise SignatureLifecycleError(str(exc)) from None
        if sessions.filter(
            participant=selected,
            state__in=(SessionState.CREATED.value, SessionState.ACTIVE.value),
        ).exists():
            raise SignatureLifecycleError("signature_session_already_active")
        now = timezone.now()
        if not request.created_at <= now < request.expires_at:
            raise SignatureLifecycleError("signature_request_expired")
        scope = ChallengeScope(
            uuid4(),
            str(tenant_id),
            str(request_id),
            str(revision_id),
            str(participant_id),
            "native_web",
            capabilities_sha256,
            document_sha256,
        )
        token, digest = issue_challenge(scope)
        target = require_session_transition(
            SessionState.CREATED, SessionState.ACTIVE, now=now, expires_at=request.expires_at
        )
        sessions.create(
            id=scope.session_id,
            participant=selected,
            provider=scope.provider,
            capabilities_sha256=scope.capabilities_sha256,
            challenge_digest=digest,
            created_at=now,
            expires_at=request.expires_at,
            state=target.value,
        )
        if current == RequestState.READY:
            target_request = require_request_transition(current, RequestState.IN_PROGRESS)
            if (
                SignatureRequest.objects.using(using)
                .filter(pk=request_id, state=current.value)
                .update(state=target_request.value)
                != 1
            ):
                raise SignatureLifecycleError(_ERROR)
    return IssuedNativeSession(scope, token)


def cancel_native_session(
    *,
    expected_scope: ChallengeScope,
    using: str = "default",
) -> SessionState:
    """Cancel a live session or mark it expired; never rewrite consumed proof.

    Caller independently authorizes cancellation against the exact scope.
    Reissuance requires a fresh challenge, unchanged frozen policy and normal
    participant ordering. Cancelling a session is not cancelling the request.
    """
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    if not isinstance(expected_scope, ChallengeScope) or expected_scope.provider != "native_web":
        raise SignatureLifecycleError(_ERROR)
    with transaction.atomic(using=using):
        try:
            request = (
                SignatureRequest.objects.using(using)
                .select_for_update()
                .get(
                    pk=expected_scope.request_id,
                    tenant_id=expected_scope.tenant_id,
                    revision_id=expected_scope.revision_id,
                    document_sha256=expected_scope.document_sha256,
                )
            )
            participant = (
                SignatureParticipant.objects.using(using)
                .select_for_update()
                .get(pk=expected_scope.participant_id, request=request)
            )
            sessions = SignatureSession.objects.using(using)
            session = sessions.select_for_update().get(
                pk=expected_scope.session_id,
                participant=participant,
                provider=expected_scope.provider,
                capabilities_sha256=expected_scope.capabilities_sha256,
            )
        except (
            SignatureRequest.DoesNotExist,
            SignatureParticipant.DoesNotExist,
            SignatureSession.DoesNotExist,
        ):
            raise SignatureLifecycleError(_ERROR) from None
        current = SessionState(session.state)
        now = timezone.now()
        if now < session.created_at:
            raise SignatureLifecycleError("signature_session_clock_invalid")
        target = SessionState.EXPIRED if now >= session.expires_at else SessionState.CANCELLED
        require_session_transition(current, target, now=now, expires_at=session.expires_at)
        if sessions.filter(pk=session.pk, state=current.value).update(state=target.value) != 1:
            raise SignatureLifecycleError(_ERROR)
    return target
