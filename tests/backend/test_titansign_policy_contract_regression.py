from dataclasses import replace

import pytest

from apps.signatures.policies import (
    SignaturePolicyError,
    SignatureRoleRule,
    require_same_policy,
    require_signature_method,
    validate_policy_snapshot,
)

RULE = SignatureRoleRule("customer", frozenset({"native"}))


@pytest.mark.parametrize(
    "available", ["native", ["native"], {"native"}, None, frozenset({"native", ""})]
)
def test_malformed_capabilities_fail_closed(available):
    with pytest.raises(SignaturePolicyError):
        require_signature_method(RULE, requested_method="native", available_methods=available)


@pytest.mark.parametrize(
    "rule",
    [
        None,
        replace(RULE, allowed_methods="native"),
        replace(RULE, allowed_methods=frozenset({"native", ""})),
        replace(RULE, role=""),
    ],
)
def test_malformed_role_fails_closed(rule):
    with pytest.raises(SignaturePolicyError):
        require_signature_method(
            rule, requested_method="native", available_methods=frozenset({"native"})
        )


@pytest.mark.parametrize("value", [None, {}, "invalid"])
def test_invalid_snapshot_type_rejected(value):
    with pytest.raises(SignaturePolicyError):
        validate_policy_snapshot(value, page_count=1)
    with pytest.raises(SignaturePolicyError):
        require_same_policy(frozen=value, candidate=value)


def test_valid_explicit_method_still_works():
    assert (
        require_signature_method(
            RULE, requested_method="native", available_methods=frozenset({"native"})
        )
        == "native"
    )
