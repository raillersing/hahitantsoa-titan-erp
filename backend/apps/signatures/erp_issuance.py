"""Server-side issuance composition. No commercial policy is enabled here."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from django.db import transaction

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.policies import (
    SignaturePolicySnapshot,
    validate_policy_snapshot,
)

if TYPE_CHECKING:
    from apps.signatures.models import SignatureRequest
    from apps.signatures.request_issuance import ParticipantIdentity


@dataclass(frozen=True, slots=True)
class ERPDocumentRevision:
    tenant_id: UUID
    activity: str
    document_id: UUID
    revision_id: UUID


@dataclass(frozen=True, slots=True)
class AuthorizedRevision:
    revision: ERPDocumentRevision
    policy_key: str
    document_sha256: str
    page_count: int
    participants: tuple[ParticipantIdentity, ...]
    available_methods: frozenset[str]


def issue_erp_request(
    *,
    actor_id: UUID,
    target: ERPDocumentRevision,
    resolve_authorized_revision: Callable[[UUID, ERPDocumentRevision, str], AuthorizedRevision],
    policies: Mapping[tuple[UUID, str, str], SignaturePolicySnapshot],
    using: str = "default",
) -> SignatureRequest:
    """Resolve an exact, current revision and its server policy inside one transaction.

    The resolver must authorize the actor and lock the current document revision
    before returning. The registry is supplied by the server. Policy storage
    is mandatory and uses the same transaction and database alias.
    """
    from apps.signatures.policy_repository import store_request_policy
    from apps.signatures.request_issuance import issue_signature_request

    with transaction.atomic(using=using):
        resolved = resolve_authorized_revision(actor_id, target, using)
        if not isinstance(resolved, AuthorizedRevision) or resolved.revision != target:
            raise SignatureLifecycleError("signature_revision_scope_mismatch")
        snapshot = policies.get((target.tenant_id, target.activity, resolved.policy_key))
        if snapshot is None or snapshot.policy_key != resolved.policy_key:
            raise SignatureLifecycleError("signature_policy_unavailable")
        validate_policy_snapshot(snapshot, page_count=resolved.page_count)
        if any(
            rule.allowed_methods.isdisjoint(resolved.available_methods)
            for rule in snapshot.ordered_roles
        ):
            raise SignatureLifecycleError("signature_role_has_no_available_method")
        request = issue_signature_request(
            tenant_id=target.tenant_id,
            revision_id=target.revision_id,
            document_sha256=resolved.document_sha256,
            frozen_policy=snapshot,
            page_count=resolved.page_count,
            identities=resolved.participants,
            using=using,
        )
        store_request_policy(request, snapshot, page_count=resolved.page_count, using=using)
        return request
