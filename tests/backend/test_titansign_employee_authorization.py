from dataclasses import dataclass
from uuid import uuid4

import pytest

from apps.signatures.employee_authorization import require_employee_operator
from apps.signatures.lifecycle import SignatureLifecycleError

pytestmark = pytest.mark.django_db


@pytest.fixture
def context(django_user_model, settings):
    tenant = uuid4()
    settings.TITANSIGN_SINGLE_TENANT_ID = str(tenant)
    actor = django_user_model.objects.create_user(
        username="ts-operator", password=None, is_staff=True
    )
    return actor, tenant


def check(actor, tenant, **overrides):
    return require_employee_operator(
        **(
            dict(actor=actor, tenant_id=tenant, role="operator", signer_ref=f"employee-{actor.pk}")
            | overrides
        )
    )


def test_exact_assigned_employee_with_persisted_capability(context):
    actor, tenant = context
    assert check(actor, tenant) == f"employee-{actor.pk}"


@pytest.mark.parametrize("role", ["client", "customer", "unknown"])
def test_no_customer_or_other_role_impersonation(context, role):
    actor, tenant = context
    with pytest.raises(SignatureLifecycleError, match="signature_employee_access_denied"):
        check(actor, tenant, role=role)


def test_cross_tenant_and_other_employee_denied(context):
    actor, tenant = context
    with pytest.raises(SignatureLifecycleError, match="signature_employee_access_denied"):
        check(actor, tenant, tenant_id=uuid4())
    with pytest.raises(SignatureLifecycleError, match="signature_employee_access_denied"):
        check(actor, tenant, signer_ref=f"employee-{actor.pk + 1}")


def test_unconfigured_tenant_denied(context, settings):
    actor, tenant = context
    for invalid in (None, "invalid"):
        settings.TITANSIGN_SINGLE_TENANT_ID = invalid
        with pytest.raises(SignatureLifecycleError, match="signature_employee_access_denied"):
            check(actor, tenant)


@pytest.mark.parametrize("change", [{"is_active": False}, {"is_staff": False}])
def test_stale_actor_capability_or_status_denied(context, django_user_model, change):
    actor, tenant = context
    django_user_model.objects.filter(pk=actor.pk).update(**change)
    with pytest.raises(SignatureLifecycleError, match="signature_employee_access_denied"):
        check(actor, tenant)


def test_unsaved_or_fabricated_actor_denied(context, django_user_model):
    actor, tenant = context
    forged = django_user_model(pk=actor.pk, is_staff=True, is_active=True)
    with pytest.raises(SignatureLifecycleError, match="signature_employee_access_denied"):
        check(forged, tenant)

    @dataclass
    class Stub:
        pk: int
        is_active: bool = True
        is_authenticated: bool = True

    with pytest.raises(SignatureLifecycleError, match="signature_employee_access_denied"):
        check(Stub(actor.pk), tenant)
