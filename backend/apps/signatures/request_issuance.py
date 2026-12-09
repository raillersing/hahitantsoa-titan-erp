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
    SignatureLifecycleError,
    require_request_transition,
)
from apps.signatures.models import SignatureParticipant, SignatureRequest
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
