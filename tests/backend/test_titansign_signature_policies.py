from dataclasses import FrozenInstanceError, replace

import pytest

from apps.signatures.fields import SignatureField, SignatureFieldError
from apps.signatures.policies import (
    SignaturePolicyError,
    SignaturePolicySnapshot,
    SignatureRoleRule,
    require_same_policy,
    require_signature_method,
    validate_policy_snapshot,
)


@pytest.fixture
def policy():
    return SignaturePolicySnapshot(
        policy_key="rental-contract",
        version=1,
        consent_version="fr-v1",
        ttl_seconds=600,
        ordered_roles=(
            SignatureRoleRule("customer", frozenset({"native", "connect"})),
            SignatureRoleRule("employee", frozenset({"native"})),
        ),
        fields=(
            SignatureField(1, 100_000, 100_000, 200_000, 100_000, "customer"),
            SignatureField(1, 100_000, 300_000, 200_000, 100_000, "employee"),
        ),
    )


def test_valid_snapshot_keeps_order_and_is_frozen(policy):
    assert validate_policy_snapshot(policy, page_count=1) is policy
    assert tuple(rule.role for rule in policy.ordered_roles) == ("customer", "employee")
    with pytest.raises(FrozenInstanceError):
        policy.version = 2


@pytest.mark.parametrize(
    "changes",
    [
        {"policy_key": ""},
        {"policy_key": " contract"},
        {"version": 0},
        {"version": True},
        {"consent_version": ""},
        {"ttl_seconds": 0},
        {"ttl_seconds": True},
        {"ordered_roles": ()},
        {"ordered_roles": []},
        {"fields": ()},
        {"fields": []},
    ],
)
def test_invalid_snapshot_metadata_is_rejected(policy, changes):
    candidate = replace(policy, **changes)
    with pytest.raises(SignaturePolicyError):
        validate_policy_snapshot(candidate, page_count=1)


def test_duplicate_role_is_rejected(policy):
    candidate = replace(policy, ordered_roles=(policy.ordered_roles[0],) * 2)
    with pytest.raises(SignaturePolicyError, match="Duplicate signature role"):
        validate_policy_snapshot(candidate, page_count=1)


@pytest.mark.parametrize("methods", [frozenset(), {"native"}, frozenset({""})])
def test_invalid_role_methods_are_rejected(policy, methods):
    rule = replace(policy.ordered_roles[0], allowed_methods=methods)
    candidate = replace(policy, ordered_roles=(rule, policy.ordered_roles[1]))
    with pytest.raises(SignaturePolicyError):
        validate_policy_snapshot(candidate, page_count=1)


def test_missing_role_field_is_rejected(policy):
    candidate = replace(policy, fields=policy.fields[:1])
    with pytest.raises(SignaturePolicyError, match="Every required role"):
        validate_policy_snapshot(candidate, page_count=1)


@pytest.mark.parametrize("changes", [{"role": "unknown"}, {"page_number": 2}])
def test_invalid_field_is_rejected(policy, changes):
    field = replace(policy.fields[0], **changes)
    candidate = replace(policy, fields=(field, policy.fields[1]))
    with pytest.raises(SignatureFieldError):
        validate_policy_snapshot(candidate, page_count=1)


def test_equal_snapshot_is_accepted(policy):
    require_same_policy(frozen=policy, candidate=replace(policy))


@pytest.mark.parametrize(
    "changes",
    [{"version": 2}, {"ttl_seconds": 601}, {"consent_version": "fr-v2"}],
)
def test_policy_substitution_is_rejected(policy, changes):
    candidate = replace(policy, **changes)
    with pytest.raises(SignaturePolicyError, match="policy changed"):
        require_same_policy(frozen=policy, candidate=candidate)


def test_role_order_substitution_is_rejected(policy):
    candidate = replace(policy, ordered_roles=policy.ordered_roles[::-1])
    with pytest.raises(SignaturePolicyError, match="policy changed"):
        require_same_policy(frozen=policy, candidate=candidate)


@pytest.mark.parametrize("method", ["native", "connect"])
def test_explicit_allowed_available_method_is_accepted(policy, method):
    rule = policy.ordered_roles[0]
    available = frozenset({"native", "connect"})
    actual = require_signature_method(rule, requested_method=method, available_methods=available)
    assert actual == method


def test_unavailable_method_does_not_fallback(policy):
    rule = policy.ordered_roles[0]
    with pytest.raises(SignaturePolicyError, match="not available or permitted"):
        require_signature_method(
            rule,
            requested_method="connect",
            available_methods=frozenset({"native"}),
        )


def test_available_but_unallowed_method_is_rejected(policy):
    rule = policy.ordered_roles[1]
    with pytest.raises(SignaturePolicyError, match="not available or permitted"):
        require_signature_method(
            rule,
            requested_method="connect",
            available_methods=frozenset({"native", "connect"}),
        )
