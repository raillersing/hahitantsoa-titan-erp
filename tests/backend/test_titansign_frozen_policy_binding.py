from dataclasses import replace

import pytest

from apps.signatures.fields import SignatureField
from apps.signatures.frozen_policy_binding import (
    canonical_frozen_policy,
    decode_frozen_policy,
    frozen_policy_digest,
    require_frozen_policy,
    require_native_role,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule


@pytest.fixture
def policy():
    return SignaturePolicySnapshot(
        "contract",
        1,
        "consent-v1",
        300,
        (
            SignatureRoleRule("client", frozenset({"native", "paper_scan"})),
            SignatureRoleRule("operator", frozenset({"native"})),
        ),
        (
            SignatureField(1, 100, 100, 200, 200, "client"),
            SignatureField(1, 400, 100, 200, 200, "operator"),
        ),
    )


def test_canonical_methods_and_role_order(policy):
    digest = frozen_policy_digest(policy, page_count=2)
    assert len(digest) == 64
    assert require_frozen_policy(policy, page_count=2, expected_sha256=digest) == (
        "client",
        "operator",
    )
    equivalent = replace(
        policy,
        ordered_roles=(
            replace(policy.ordered_roles[0], allowed_methods=frozenset(["paper_scan", "native"])),
            policy.ordered_roles[1],
        ),
    )
    assert frozen_policy_digest(equivalent, page_count=2) == digest
    require_native_role(policy, role="client")


def test_canonical_snapshot_round_trip_and_corruption(policy):
    payload = canonical_frozen_policy(policy, page_count=2)
    assert decode_frozen_policy(payload) == (policy, 2)
    for malformed in ("", payload + " ", payload.replace("-v1", "-v2", 1), "[0]"):
        with pytest.raises(SignatureLifecycleError, match="signature_policy_not_satisfied"):
            decode_frozen_policy(malformed)
    changed, pages = decode_frozen_policy(payload.replace('"contract"', '"different"', 1))
    with pytest.raises(SignatureLifecycleError, match="signature_policy_not_satisfied"):
        require_frozen_policy(
            changed, page_count=pages, expected_sha256=frozen_policy_digest(policy, page_count=2)
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("policy_key", "different"),
        ("version", 2),
        ("consent_version", "consent-v2"),
        ("ttl_seconds", 301),
    ],
)
def test_changes_under_frozen_digest_rejected(policy, field, value):
    digest = frozen_policy_digest(policy, page_count=2)
    with pytest.raises(SignatureLifecycleError, match="signature_policy_not_satisfied"):
        require_frozen_policy(
            replace(policy, **{field: value}), page_count=2, expected_sha256=digest
        )


def test_order_methods_fields_and_page_count_are_bound(policy):
    digest = frozen_policy_digest(policy, page_count=2)
    for changed in (
        replace(policy, ordered_roles=tuple(reversed(policy.ordered_roles))),
        replace(policy, fields=tuple(reversed(policy.fields))),
        replace(policy, fields=(replace(policy.fields[0], x=101), policy.fields[1])),
        replace(
            policy,
            ordered_roles=(
                replace(policy.ordered_roles[0], allowed_methods=frozenset({"paper_scan"})),
                policy.ordered_roles[1],
            ),
        ),
    ):
        with pytest.raises(SignatureLifecycleError, match="signature_policy_not_satisfied"):
            require_frozen_policy(changed, page_count=2, expected_sha256=digest)
    with pytest.raises(SignatureLifecycleError, match="signature_policy_not_satisfied"):
        require_frozen_policy(policy, page_count=1, expected_sha256=digest)


def test_policy_rejects_missing_native_method(policy):
    changed = replace(
        policy,
        ordered_roles=(
            replace(policy.ordered_roles[0], allowed_methods=frozenset({"paper_scan"})),
            policy.ordered_roles[1],
        ),
    )
    with pytest.raises(SignatureLifecycleError, match="signature_provider_not_entitled"):
        require_native_role(changed, role="client")
    with pytest.raises(SignatureLifecycleError, match="signature_policy_not_satisfied"):
        require_native_role(policy, role="unknown")


@pytest.mark.parametrize("page_count", [0, True, 2**31])
def test_invalid_page_count_rejected(policy, page_count):
    with pytest.raises(SignatureLifecycleError, match="signature_policy_not_satisfied"):
        frozen_policy_digest(policy, page_count=page_count)


def test_required_pades_is_bound_to_snapshot_without_changing_legacy_encoding(policy):
    required = replace(policy, pades_seal_required=True)
    legacy_payload = canonical_frozen_policy(policy, page_count=2)
    required_payload = canonical_frozen_policy(required, page_count=2)
    assert legacy_payload.startswith('["titansign-frozen-policy-v1",')
    assert required_payload.startswith('["titansign-frozen-policy-v2",')
    assert decode_frozen_policy(required_payload) == (required, 2)
    assert decode_frozen_policy(legacy_payload) == (policy, 2)
    digest = frozen_policy_digest(required, page_count=2)
    with pytest.raises(SignatureLifecycleError, match="signature_policy_not_satisfied"):
        require_frozen_policy(policy, page_count=2, expected_sha256=digest)
    with pytest.raises(SignatureLifecycleError, match="signature_policy_not_satisfied"):
        decode_frozen_policy(required_payload.removesuffix("true]") + "false]")
