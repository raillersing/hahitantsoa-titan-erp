from dataclasses import replace
from uuid import UUID

import pytest

from apps.identity.tenant_context import (
    TenantContextDenied,
    TenantMembershipFacts,
    resolve_tenant_context,
)

MEMBER = TenantMembershipFacts(UUID(int=1), 1, True, True)


@pytest.mark.parametrize(
    "change",
    [
        {"authenticated_user_id": True},
        {"authenticated_user_id": 1.0},
        {"authenticated_user_id": 0},
        {"authenticated_user_id": -1},
        {"memberships": None},
        {"memberships": "invalid"},
        {"requested_tenant_id": UUID(int=0)},
        {"memberships": (replace(MEMBER, user_id=True),)},
        {"memberships": (replace(MEMBER, tenant_id=UUID(int=0)),)},
        {"memberships": (replace(MEMBER, tenant_id="invalid"),)},
        {"memberships": (MEMBER, replace(MEMBER, membership_active=0))},
        {"memberships": (MEMBER, replace(MEMBER, membership_active=False, tenant_active=1))},
        {"memberships": (MEMBER, None)},
    ],
)
def test_malformed_identity_facts_are_denied(change):
    facts = {"authenticated_user_id": 1, "user_active": True, "memberships": (MEMBER,)}
    with pytest.raises(TenantContextDenied):
        resolve_tenant_context(**(facts | change))


def test_valid_facts_still_resolve():
    assert (
        resolve_tenant_context(
            authenticated_user_id=1, user_active=True, memberships=(MEMBER,)
        ).tenant_id
        == MEMBER.tenant_id
    )
