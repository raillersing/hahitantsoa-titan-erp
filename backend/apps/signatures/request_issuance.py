"""Candidate TS-007 request provisioning; not an API or authorization service.

Caller must authorize issuance, hold the trusted revision lock, verify immutable
PDF/policy/participants and prevent duplicate live requests for a revision.
These provisional models are not registered in the production ERP.
"""

import re
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from django.db import connections, transaction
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
    now = timezone.now()
    try:
        expiry = now + timedelta(seconds=frozen_policy.ttl_seconds)
    except OverflowError:
        raise SignatureLifecycleError(_ERROR) from None
    with transaction.atomic(using=using):
        request = SignatureRequest.objects.using(using).create(
            tenant_id=tenant_id,
            revision_id=revision_id,
            document_sha256=document_sha256,
            policy_sha256=digest,
            created_at=now,
            expires_at=expiry,
            state=RequestState.DRAFT.value,
        )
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
