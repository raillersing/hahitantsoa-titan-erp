"""Candidate TS-007 request provisioning; not an API or authorization service.

Caller must authorize issuance, hold the trusted revision lock, verify immutable
PDF/policy/participants and install the reviewed uniqueness constraint.
These provisional models are not registered in the production ERP.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from django.db import IntegrityError, connections, transaction
from django.utils import timezone

from apps.signatures.frozen_policy_binding import frozen_policy_digest
from apps.signatures.lifecycle import (
    RequestState,
    SessionState,
    SignatureLifecycleError,
    require_request_transition,
    require_session_transition,
)
from apps.signatures.models import SignatureParticipant, SignatureRequest, SignatureSession
from apps.signatures.policies import SignaturePolicySnapshot

_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ERROR = "signature_request_issuance_invalid"
_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_LIVE_STATES = (
    RequestState.DRAFT.value,
    RequestState.READY.value,
    RequestState.IN_PROGRESS.value,
    RequestState.PARTIALLY_SIGNED.value,
    RequestState.FINALIZING.value,
)
_UNIQUE_INDEX = "ts_one_live_request_per_revision"


def request_uniqueness_statement(schema: str) -> str:
    """Candidate DDL for reviewed migration or isolated qualification only."""
    if not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise SignatureLifecycleError(_ERROR)
    states = ", ".join(f"'{state}'" for state in _LIVE_STATES)
    return (
        f'CREATE UNIQUE INDEX "{_UNIQUE_INDEX}" '
        f'ON "{schema}"."signatures_signaturerequest" (tenant_id, revision_id) '
        f"WHERE state IN ({states})"
    )


def _lock_revision_scope(db, tenant_id: UUID, revision_id: UUID) -> None:
    # Hash collisions serialize unrelated requests, never permit duplicates.
    key = hashlib.sha256(
        b"titansign-request-issuance-v1:" + tenant_id.bytes + revision_id.bytes
    ).digest()
    lock_id = int.from_bytes(key[:8], "big", signed=True)
    with db.cursor() as cursor:
        cursor.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", [lock_id])


@dataclass(frozen=True, slots=True)
class ParticipantIdentity:
    role: str
    signer_ref: str


def issue_signature_request(
    *,
    tenant_id: UUID,
    revision_id: UUID,
    document_sha256: str,
    frozen_policy: SignaturePolicySnapshot,
    page_count: int,
    identities: tuple[ParticipantIdentity, ...],
    using: str = "default",
) -> SignatureRequest:
    """Persist the exact policy binding and ordered identities in one savepoint."""
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    if (
        any(not isinstance(value, UUID) or not value.int for value in (tenant_id, revision_id))
        or not isinstance(document_sha256, str)
        or not _DIGEST.fullmatch(document_sha256)
    ):
        raise SignatureLifecycleError(_ERROR)
    digest = frozen_policy_digest(frozen_policy, page_count=page_count)
    roles = tuple(rule.role for rule in frozen_policy.ordered_roles)
    if (
        type(identities) is not tuple
        or len(identities) != len(roles)
        or any(
            not isinstance(identity, ParticipantIdentity)
            or not isinstance(identity.signer_ref, str)
            or not _IDENTIFIER.fullmatch(identity.signer_ref)
            for identity in identities
        )
        or tuple(identity.role for identity in identities) != roles
    ):
        raise SignatureLifecycleError(_ERROR)
    with transaction.atomic(using=using):
        _lock_revision_scope(db, tenant_id, revision_id)
        requests = SignatureRequest.objects.using(using)
        if requests.filter(
            tenant_id=tenant_id, revision_id=revision_id, state__in=_LIVE_STATES
        ).exists():
            raise SignatureLifecycleError("signature_request_already_active")
        # Take the clock after waiting for the revision-scope lock.
        now = timezone.now()
        try:
            expiry = now + timedelta(seconds=frozen_policy.ttl_seconds)
        except OverflowError:
            raise SignatureLifecycleError(_ERROR) from None
        try:
            with transaction.atomic(using=using):
                request = requests.create(
                    tenant_id=tenant_id,
                    revision_id=revision_id,
                    document_sha256=document_sha256,
                    policy_sha256=digest,
                    created_at=now,
                    expires_at=expiry,
                    state=RequestState.DRAFT.value,
                )
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
            if constraint != _UNIQUE_INDEX:
                raise
            raise SignatureLifecycleError("signature_request_already_active") from None
        SignatureParticipant.objects.using(using).bulk_create(
            [
                SignatureParticipant(
                    request=request,
                    role=identity.role,
                    position=position,
                    signer_ref=identity.signer_ref,
                )
                for position, identity in enumerate(identities, start=1)
            ]
        )
        target = require_request_transition(RequestState.DRAFT, RequestState.READY)
        request.state = target.value
        request.save(using=using, update_fields=["state"])
    return request


def close_signature_request(
    *,
    tenant_id: UUID,
    request_id: UUID,
    revision_id: UUID,
    document_sha256: str,
    policy_sha256: str,
    target: RequestState,
    using: str = "default",
) -> None:
    """Close a non-finalized candidate and invalidate every live session.

    Authorization, audit and business revision locking are the trusted caller's
    duties. Acquire any business revision lock before this service, never after
    the request row lock. Consumed sessions and all evidence remain unchanged. This is not a
    business cancellation, legal revocation or deletion of a signed contract.
    """
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    if (
        any(
            not isinstance(value, UUID) or not value.int
            for value in (tenant_id, request_id, revision_id)
        )
        or any(
            not isinstance(value, str) or not _DIGEST.fullmatch(value)
            for value in (document_sha256, policy_sha256)
        )
        or not isinstance(target, RequestState)
        or target not in (RequestState.CANCELLED, RequestState.DECLINED, RequestState.EXPIRED)
    ):
        raise SignatureLifecycleError(_ERROR)
    with transaction.atomic(using=using):
        _lock_revision_scope(db, tenant_id, revision_id)
        requests = SignatureRequest.objects.using(using)
        try:
            request = requests.select_for_update().get(
                pk=request_id,
                tenant_id=tenant_id,
                revision_id=revision_id,
                document_sha256=document_sha256,
                policy_sha256=policy_sha256,
            )
        except SignatureRequest.DoesNotExist:
            raise SignatureLifecycleError(_ERROR) from None
        current = RequestState(request.state)
        require_request_transition(current, target)
        participants = list(
            SignatureParticipant.objects.using(using)
            .select_for_update()
            .filter(request=request)
            .order_by("position")
        )
        sessions = SignatureSession.objects.using(using)
        live = list(
            sessions.select_for_update()
            .filter(
                participant_id__in=[row.pk for row in participants],
                state__in=(SessionState.CREATED.value, SessionState.ACTIVE.value),
            )
            .order_by("pk")
        )
        now = timezone.now()
        if now < request.created_at or any(now < session.created_at for session in live):
            raise SignatureLifecycleError("signature_session_clock_invalid")
        if (now >= request.expires_at) != (target == RequestState.EXPIRED):
            raise SignatureLifecycleError("signature_request_expiry_invalid")
        for session in live:
            state = SessionState(session.state)
            next_state = (
                SessionState.EXPIRED if now >= session.expires_at else SessionState.CANCELLED
            )
            require_session_transition(state, next_state, now=now, expires_at=session.expires_at)
            updated = sessions.filter(pk=session.pk, state=state.value).update(
                state=next_state.value
            )
            if updated != 1:
                raise SignatureLifecycleError(_ERROR)
        if requests.filter(pk=request.pk, state=current.value).update(state=target.value) != 1:
            raise SignatureLifecycleError(_ERROR)
