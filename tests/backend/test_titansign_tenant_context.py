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


@pytest.mark.parametrize("requested_tenant", [None, TENANT_A])
def test_single_membership_yields_immutable_context(membership, requested_tenant):
    context = resolve_tenant_context(
        authenticated_user_id=1,
        user_active=True,
        requested_tenant_id=requested_tenant,
        memberships=(membership,),
    )

    assert context == TenantContext(tenant_id=TENANT_A, user_id=1)
    with pytest.raises(FrozenInstanceError):
        context.tenant_id = TENANT_B


@pytest.mark.parametrize(
    "user_id,user_active,requested_tenant",
    [
        (None, True, None),
        (1, False, None),
        (2, True, None),
        (1, True, TENANT_B),
    ],
)
def test_unauthenticated_inactive_or_mismatched_identity_is_denied(
    membership, user_id, user_active, requested_tenant
):
    with pytest.raises(TenantContextDenied, match="Tenant context unavailable"):
        resolve_tenant_context(
            authenticated_user_id=user_id,
            user_active=user_active,
            requested_tenant_id=requested_tenant,
            memberships=(membership,),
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
            memberships=(replace(membership, **changes),),
        )


def test_no_membership_never_defaults_to_a_tenant():
    with pytest.raises(TenantContextDenied, match="Tenant context unavailable"):
        resolve_tenant_context(
            authenticated_user_id=1,
            user_active=True,
            memberships=(),
        )


@pytest.mark.parametrize("second_tenant_active", [True, False])
def test_multiple_active_memberships_are_denied_even_with_requested_id(
    membership, second_tenant_active
):
    second = replace(membership, tenant_id=TENANT_B, tenant_active=second_tenant_active)
    with pytest.raises(TenantContextDenied, match="Tenant context unavailable"):
        resolve_tenant_context(
            authenticated_user_id=1,
            user_active=True,
            requested_tenant_id=TENANT_A,
            memberships=(membership, second),
        )


def test_duplicate_active_membership_is_denied(membership):
    with pytest.raises(TenantContextDenied, match="Tenant context unavailable"):
        resolve_tenant_context(
            authenticated_user_id=1,
            user_active=True,
            memberships=(membership, membership),
        )


def test_inactive_historical_membership_does_not_prevent_resolution(membership):
    historical = replace(membership, tenant_id=TENANT_B, membership_active=False)
    assert resolve_tenant_context(
        authenticated_user_id=1,
        user_active=True,
        memberships=(historical, membership),
    ) == TenantContext(tenant_id=TENANT_A, user_id=1)


def test_mixed_user_records_are_denied_even_if_other_record_is_inactive(membership):
    foreign = replace(membership, user_id=2, membership_active=False)
    with pytest.raises(TenantContextDenied, match="Tenant context unavailable"):
        resolve_tenant_context(
            authenticated_user_id=1,
            user_active=True,
            memberships=(membership, foreign),
        )
