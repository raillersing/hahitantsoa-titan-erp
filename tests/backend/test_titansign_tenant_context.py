from dataclasses import FrozenInstanceError, replace
from uuid import UUID

import pytest

from apps.identity.tenant_context import (
    TenantContext,
    TenantContextDenied,
    TenantMembershipFacts,
    resolve_tenant_context,
)

TENANT_A = UUID("00000000-0000-4000-8000-000000000001")
TENANT_B = UUID("00000000-0000-4000-8000-000000000002")


@pytest.fixture
def membership():
    return TenantMembershipFacts(
        tenant_id=TENANT_A,
        user_id=1,
        tenant_active=True,
        membership_active=True,
    )


def test_matching_active_membership_yields_immutable_context(membership):
    context = resolve_tenant_context(
        authenticated_user_id=1,
        user_active=True,
        requested_tenant_id=TENANT_A,
        membership=membership,
    )

    assert context == TenantContext(tenant_id=TENANT_A, user_id=1)
    with pytest.raises(FrozenInstanceError):
        context.tenant_id = TENANT_B


@pytest.mark.parametrize(
    "user_id,user_active,requested_tenant",
    [
        (None, True, TENANT_A),
        (1, False, TENANT_A),
        (1, True, None),
        (2, True, TENANT_A),
        (1, True, TENANT_B),
    ],
)
def test_missing_or_mismatched_identity_or_tenant_is_denied(
    membership, user_id, user_active, requested_tenant
):
    with pytest.raises(TenantContextDenied, match="Tenant context unavailable"):
        resolve_tenant_context(
            authenticated_user_id=user_id,
            user_active=user_active,
            requested_tenant_id=requested_tenant,
            membership=membership,
        )


@pytest.mark.parametrize(
    "changes",
    [{"tenant_active": False}, {"membership_active": False}],
)
def test_inactive_tenant_or_membership_is_denied(membership, changes):
    with pytest.raises(TenantContextDenied, match="Tenant context unavailable"):
        resolve_tenant_context(
            authenticated_user_id=1,
            user_active=True,
            requested_tenant_id=TENANT_A,
            membership=replace(membership, **changes),
        )


def test_no_membership_never_defaults_to_a_tenant():
    with pytest.raises(TenantContextDenied, match="Tenant context unavailable"):
        resolve_tenant_context(
            authenticated_user_id=1,
            user_active=True,
            requested_tenant_id=TENANT_A,
            membership=None,
        )


def test_same_identity_can_resolve_two_distinct_memberships(membership):
    first = resolve_tenant_context(
        authenticated_user_id=1,
        user_active=True,
        requested_tenant_id=TENANT_A,
        membership=membership,
    )
    second = resolve_tenant_context(
        authenticated_user_id=1,
        user_active=True,
        requested_tenant_id=TENANT_B,
        membership=replace(membership, tenant_id=TENANT_B),
    )

    assert first.user_id == second.user_id
    assert first.tenant_id != second.tenant_id
