"""Provisional tenant-context decision contract (TS-004B).

This module is not an authentication backend and is not connected to ERP routes.
Only a future server-side selector may construct its inputs from authenticated
identity and database records. Never construct them from client claims.
"""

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
    requested_tenant_id: UUID | None,
    membership: TenantMembershipFacts | None,
) -> TenantContext:
    """Return a context only for an active identity and matching active membership.

    No implicit default tenant, staff bypass, role grant or resource permission
    is provided. The future ORM selector must re-read facts for every request;
    the returned context is not a session token or proof of current membership.
    """
    if (
        authenticated_user_id is None
        or user_active is not True
        or requested_tenant_id is None
        or membership is None
        or membership.user_id != authenticated_user_id
        or membership.tenant_id != requested_tenant_id
        or membership.tenant_active is not True
        or membership.membership_active is not True
    ):
        raise TenantContextDenied("Tenant context unavailable.")

    return TenantContext(tenant_id=requested_tenant_id, user_id=authenticated_user_id)
