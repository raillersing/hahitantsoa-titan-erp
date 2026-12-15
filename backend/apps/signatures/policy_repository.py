"""Persist and read the canonical policy of an ERP signature request."""

from uuid import UUID

from django.db import connections

from apps.signatures.frozen_policy_binding import (
    canonical_frozen_policy,
    decode_frozen_policy,
    require_frozen_policy,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import SignatureRequest, SignatureRequestPolicy
from apps.signatures.policies import SignaturePolicySnapshot


def store_request_policy(
    request: SignatureRequest,
    policy: SignaturePolicySnapshot,
    *,
    page_count: int,
    using: str,
) -> None:
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block or request._state.db != using:
        raise SignatureLifecycleError("signature_transaction_required")
    require_frozen_policy(policy, page_count=page_count, expected_sha256=request.policy_sha256)
    SignatureRequestPolicy.objects.using(using).create(
        request=request,
        payload=canonical_frozen_policy(policy, page_count=page_count),
    )


def load_request_policy(
    *, tenant_id: UUID, request_id: UUID, using: str = "default"
) -> tuple[SignaturePolicySnapshot, int]:
    try:
        persisted = (
            SignatureRequestPolicy.objects.using(using)
            .select_related("request")
            .get(request_id=request_id, request__tenant_id=tenant_id)
        )
    except SignatureRequestPolicy.DoesNotExist:
        raise SignatureLifecycleError("signature_policy_unavailable") from None
    policy, page_count = decode_frozen_policy(persisted.payload)
    require_frozen_policy(
        policy, page_count=page_count, expected_sha256=persisted.request.policy_sha256
    )
    return policy, page_count
