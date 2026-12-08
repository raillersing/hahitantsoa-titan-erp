from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from apps.signatures.policies import SignatureRoleRule
from apps.signatures.provider_registry import (
    PROVIDERS,
    ProviderFacts,
    ProviderSelectionError,
    require_provider_selection,
)

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)


def fixture(provider="native_web"):
    tenant = uuid4()
    return {
        "tenant_id": tenant,
        "role_rule": SignatureRoleRule("customer", frozenset({"native", "connect", "paper_scan"})),
        "requested_provider": provider,
        "facts": ProviderFacts(
            tenant_id=tenant,
            provider=provider,
            configuration_version=1,
            enabled=True,
            adapter_qualified=True,
            entitlement_active=True,
            license_verified=True,
            healthy=True,
            valid_from=NOW - timedelta(days=1),
            valid_until=NOW + timedelta(days=1),
            remaining_uses=1,
        ),
        "now": NOW,
    }


@pytest.mark.parametrize("provider", list(PROVIDERS))
def test_explicit_selection_of_synthetic_qualified_provider(provider):
    args = fixture(provider)
    result = require_provider_selection(**args)
    assert result.tenant_id == args["tenant_id"]
    assert result.provider == provider
    assert result.method == PROVIDERS[provider].method
    assert len(result.capabilities_sha256) == 64


@pytest.mark.parametrize(
    "changes",
    [
        {"enabled": False},
        {"enabled": 1},
        {"adapter_qualified": False},
        {"entitlement_active": False},
        {"healthy": False},
        {"remaining_uses": 0},
        {"remaining_uses": True},
        {"remaining_uses": -1},
        {"configuration_version": 0},
        {"configuration_version": True},
        {"valid_from": NOW + timedelta(seconds=1)},
        {"valid_until": NOW},
        {"valid_until": NOW.replace(tzinfo=None)},
        {"provider": "native_wacom_stu"},
        {"tenant_id": uuid4()},
    ],
)
def test_fails_closed_on_invalid_configuration(changes):
    args = fixture()
    args["facts"] = replace(args["facts"], **changes)
    with pytest.raises(ProviderSelectionError):
        require_provider_selection(**args)


@pytest.mark.parametrize("provider", ["native_wacom_stu", "wacom_commercial", "signotec", "docusign"])
def test_external_provider_requires_license_evidence(provider):
    args = fixture(provider)
    args["facts"] = replace(args["facts"], license_verified=False)
    with pytest.raises(ProviderSelectionError):
        require_provider_selection(**args)


def test_no_fallback_to_available_native_method():
    args = fixture("wacom_commercial")
    args["role_rule"] = SignatureRoleRule("customer", frozenset({"native"}))
    with pytest.raises(ProviderSelectionError):
        require_provider_selection(**args)


def test_paper_scan_requires_explicit_policy():
    args = fixture("paper_scan")
    args["role_rule"] = SignatureRoleRule("customer", frozenset({"native", "connect"}))
    with pytest.raises(ProviderSelectionError):
        require_provider_selection(**args)


def test_unknown_provider_never_loads_code():
    args = fixture("arbitrary.module")
    with pytest.raises(ProviderSelectionError):
        require_provider_selection(**args)


def test_selection_binding_changes_with_configuration_version_and_tenant():
    args = fixture()
    first = require_provider_selection(**args)
    args["facts"] = replace(args["facts"], configuration_version=2)
    second = require_provider_selection(**args)
    assert second.capabilities_sha256 != first.capabilities_sha256
    other = uuid4()
    args["tenant_id"] = other
    args["facts"] = replace(args["facts"], tenant_id=other)
    assert require_provider_selection(**args).capabilities_sha256 != second.capabilities_sha256


def test_canonical_utc_binding_for_equivalent_times():
    args = fixture()
    first = require_provider_selection(**args)
    zone = timezone(timedelta(hours=3))
    facts = args["facts"]
    args["facts"] = replace(
        facts,
        valid_from=facts.valid_from.astimezone(zone),
        valid_until=facts.valid_until.astimezone(zone),
    )
    args["now"] = NOW.astimezone(zone)
    assert require_provider_selection(**args) == first
