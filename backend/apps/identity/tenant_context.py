"""Provisional employee tenant-context decision contract (TS-004B).

Not an authentication backend or an ERP route. The future server-side selector
must supply ALL current active membership records for the authenticated identity,
including records whose tenant is suspended. Never use client claims as facts.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID


class TenantContextDenied(ValueError):
    """The supplied server-side records do not authorize a tenant context."""


@dataclass(frozen=True, slots=True)
class TenantMembershipFacts:
    tenant_id: UUID
    user_id: int
    tenant_active: bool
    membership_active: bool


@dataclass(frozen=True, slots=True)
class TenantContext:
    tenant_id: UUID
    user_id: int


def resolve_tenant_context(
    *,
    authenticated_user_id: int | None,
    user_active: bool,
    memberships: Sequence[TenantMembershipFacts],
    requested_tenant_id: UUID | None = None,
) -> TenantContext:
    """Resolve a single active employee membership without a company picker.

    The optional requested ID is only a consistency assertion, never authority.
    Ambiguous active memberships fail closed under the proposed first-release
    employee policy. Titan and Hahitantsoa are business scopes, not tenants.
    No default tenant, staff bypass, role grant or resource access is inferred.
    """
    if authenticated_user_id is None or user_active is not True:
        raise TenantContextDenied("Tenant context unavailable.")

    if any(record.user_id != authenticated_user_id for record in memberships):
        raise TenantContextDenied("Tenant context unavailable.")

    active = [record for record in memberships if record.membership_active is True]
    if len(active) != 1:
        raise TenantContextDenied("Tenant context unavailable.")

    membership = active[0]
    if membership.tenant_active is not True or (
        requested_tenant_id is not None and requested_tenant_id != membership.tenant_id
    ):
        raise TenantContextDenied("Tenant context unavailable.")

    return TenantContext(tenant_id=membership.tenant_id, user_id=authenticated_user_id)
