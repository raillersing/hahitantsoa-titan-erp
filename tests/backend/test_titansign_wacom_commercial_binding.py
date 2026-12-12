"""Synthetic TS-015 contract tests; no licensed SDK or real signature data."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence import MAX_ARTIFACT_BYTES
from apps.signatures.fields import SignatureField
from apps.signatures.frozen_policy_binding import frozen_policy_digest
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule
from apps.signatures.provider_registry import (
    ProviderFacts,
    ProviderSelectionError,
    require_provider_selection,
)
from apps.signatures.wacom_commercial_binding import (
    CommercialProofClaims,
    prepare_wacom_commercial_evidence,
)


@pytest.fixture
def candidate():
    tenant = uuid4()
    now = datetime(2026, 12, 9, tzinfo=UTC)
    policy = SignaturePolicySnapshot(
        "contract",
        1,
        "v1",
        120,
        (SignatureRoleRule("client", frozenset({"connect"})),),
        (SignatureField(1, 0, 0, 100, 100, "client"),),
    )
    scope = ChallengeScope(
        uuid4(),
        str(tenant),
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        "wacom_commercial",
        "a" * 64,
        "b" * 64,
    )
    facts = ProviderFacts(
        tenant,
        "wacom_commercial",
        1,
        True,
        True,
        True,
        True,
        True,
        now - timedelta(seconds=1),
        now + timedelta(minutes=1),
        1,
    )
    artifact = b"synthetic-original-provider-proof\x00\xff"
    selection = require_provider_selection(
        tenant_id=tenant,
        role_rule=policy.ordered_roles[0],
        requested_provider=scope.provider,
        facts=facts,
        now=now,
    )
    policy_digest = frozen_policy_digest(policy, page_count=1)
    claims = CommercialProofClaims(
        scope,
        selection.selection_sha256,
        policy_digest,
        "opaque-proof-1",
        sha256(artifact).hexdigest(),
        len(artifact),
    )
    return dict(
        scope=scope,
        issued_selection_sha256=selection.selection_sha256,
        expected_policy_sha256=policy_digest,
        frozen_policy=policy,
        page_count=1,
        role="client",
        facts=facts,
        now=now,
        evidence_id=uuid4(),
        artifact=artifact,
        verify_original_proof=Mock(return_value=claims),
    )


def test_original_bytes_and_trusted_claims_are_bound(candidate):
    result = prepare_wacom_commercial_evidence(**candidate)
    candidate["verify_original_proof"].assert_called_once_with(candidate["artifact"])
    assert result.reference.evidence_id == candidate["evidence_id"]
    assert result.reference.artifact_sha256 == sha256(candidate["artifact"]).hexdigest()
    assert result.reference.artifact_size == len(candidate["artifact"])
    assert result.claims == candidate["verify_original_proof"].return_value
    assert "opaque-proof-1" not in repr(result)
    assert "opaque-proof-1" not in repr(result.claims)


@pytest.mark.parametrize(
    "field", ["enabled", "adapter_qualified", "entitlement_active", "license_verified", "healthy"]
)
@pytest.mark.parametrize("value", [False, 1, None])
def test_untrusted_or_inactive_provider_facts_refused_before_verification(candidate, field, value):
    candidate["facts"] = replace(candidate["facts"], **{field: value})
    with pytest.raises(ProviderSelectionError):
        prepare_wacom_commercial_evidence(**candidate)
    candidate["verify_original_proof"].assert_not_called()


@pytest.mark.parametrize(
    "provider", ["native_web", "native_wacom_stu", "paper_scan", "signotec", "docusign"]
)
def test_wrong_provider_scope_refused(candidate, provider):
    candidate["scope"] = replace(candidate["scope"], provider=provider)
    with pytest.raises(SignatureLifecycleError):
        prepare_wacom_commercial_evidence(**candidate)
    candidate["verify_original_proof"].assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("configuration_version", 2),
        ("remaining_uses", 0),
        ("provider", "native_web"),
        ("tenant_id", UUID(int=1)),
    ],
)
def test_changed_selection_or_quota_refused(candidate, field, value):
    candidate["facts"] = replace(candidate["facts"], **{field: value})
    with pytest.raises((ProviderSelectionError, SignatureLifecycleError)):
        prepare_wacom_commercial_evidence(**candidate)
    candidate["verify_original_proof"].assert_not_called()


@pytest.mark.parametrize("boundary", ["valid_until", "before_valid_from", "naive"])
def test_invalid_license_time(candidate, boundary):
    facts = candidate["facts"]
    candidate["now"] = {
        "valid_until": facts.valid_until,
        "before_valid_from": facts.valid_from - timedelta(microseconds=1),
        "naive": candidate["now"].replace(tzinfo=None),
    }[boundary]
    with pytest.raises(ProviderSelectionError):
        prepare_wacom_commercial_evidence(**candidate)
    candidate["verify_original_proof"].assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("session_id", UUID(int=1)),
        ("tenant_id", str(UUID(int=1))),
        ("request_id", "other"),
        ("revision_id", "other"),
        ("participant_id", "other"),
        ("provider", "native_web"),
        ("capabilities_sha256", "c" * 64),
        ("document_sha256", "c" * 64),
    ],
)
def test_each_proof_scope_component_is_checked(candidate, field, value):
    verifier = candidate["verify_original_proof"]
    verifier.return_value = replace(
        verifier.return_value, scope=replace(candidate["scope"], **{field: value})
    )
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        prepare_wacom_commercial_evidence(**candidate)


@pytest.mark.parametrize(
    "field,value",
    [
        ("selection_sha256", "0" * 64),
        ("policy_sha256", "0" * 64),
        ("proof_id", ""),
        ("proof_id", "a" * 129),
        ("proof_id", "name@example.invalid"),
        ("proof_id", None),
        ("artifact_sha256", "0" * 64),
        ("artifact_sha256", "invalid"),
        ("artifact_size", 0),
        ("artifact_size", True),
        ("artifact_size", 1),
    ],
)
def test_claims_mismatch_or_invalid_metadata(candidate, field, value):
    verifier = candidate["verify_original_proof"]
    verifier.return_value = replace(verifier.return_value, **{field: value})
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        prepare_wacom_commercial_evidence(**candidate)


@pytest.mark.parametrize(
    "artifact", [b"", bytearray(b"a"), "not bytes", b"x" * (MAX_ARTIFACT_BYTES + 1)]
)
def test_invalid_artifact_never_sent_to_verifier(candidate, artifact):
    candidate["artifact"] = artifact
    with pytest.raises(SignatureLifecycleError):
        prepare_wacom_commercial_evidence(**candidate)
    candidate["verify_original_proof"].assert_not_called()


def test_byte_substitution_same_size(candidate):
    candidate["artifact"] = b"x" * len(candidate["artifact"])
    with pytest.raises(SignatureLifecycleError):
        prepare_wacom_commercial_evidence(**candidate)


@pytest.mark.parametrize("result", [None, True, {}, {"verified": True}])
def test_untyped_verifier_result_refused(candidate, result):
    candidate["verify_original_proof"].return_value = result
    with pytest.raises(SignatureLifecycleError):
        prepare_wacom_commercial_evidence(**candidate)


def test_provider_failure_does_not_expose_payload(candidate):
    candidate["verify_original_proof"].side_effect = RuntimeError("synthetic secret payload")
    with pytest.raises(SignatureLifecycleError) as exc:
        prepare_wacom_commercial_evidence(**candidate)
    assert str(exc.value) == "signature_evidence_integrity_failed"
    assert exc.value.__suppress_context__


@pytest.mark.parametrize(
    "field,value",
    [
        ("issued_selection_sha256", "0" * 64),
        ("expected_policy_sha256", "0" * 64),
        ("page_count", 2),
        ("role", "unassigned"),
        ("evidence_id", UUID(int=0)),
        ("verify_original_proof", None),
    ],
)
def test_invalid_issued_context_refused(candidate, field, value):
    verifier = candidate["verify_original_proof"]
    candidate[field] = value
    with pytest.raises(SignatureLifecycleError):
        prepare_wacom_commercial_evidence(**candidate)
    verifier.assert_not_called()


def test_policy_cannot_fallback_to_native(candidate):
    policy = replace(
        candidate["frozen_policy"],
        ordered_roles=(SignatureRoleRule("client", frozenset({"native"})),),
    )
    candidate.update(
        frozen_policy=policy, expected_policy_sha256=frozen_policy_digest(policy, page_count=1)
    )
    with pytest.raises(ProviderSelectionError):
        prepare_wacom_commercial_evidence(**candidate)
    candidate["verify_original_proof"].assert_not_called()


def test_valid_from_inclusive(candidate):
    candidate["now"] = candidate["facts"].valid_from
    result = prepare_wacom_commercial_evidence(**candidate)
    assert result.reference.evidence_id == candidate["evidence_id"]


def test_changed_license_window_invalidates_selection(candidate):
    candidate["facts"] = replace(
        candidate["facts"], valid_until=candidate["now"] + timedelta(days=1)
    )
    with pytest.raises(SignatureLifecycleError, match="signature_provider_not_entitled"):
        prepare_wacom_commercial_evidence(**candidate)
    candidate["verify_original_proof"].assert_not_called()


def test_policy_content_cannot_change_under_same_version(candidate):
    candidate["frozen_policy"] = replace(candidate["frozen_policy"], consent_version="different")
    with pytest.raises(SignatureLifecycleError, match="signature_policy_not_satisfied"):
        prepare_wacom_commercial_evidence(**candidate)
    candidate["verify_original_proof"].assert_not_called()


@pytest.mark.parametrize("tenant_id", ["not-a-uuid", "00000000-0000-0000-0000-000000000000"])
def test_invalid_tenant(candidate, tenant_id):
    candidate["scope"] = replace(candidate["scope"], tenant_id=tenant_id)
    with pytest.raises((SignatureLifecycleError, ProviderSelectionError)):
        prepare_wacom_commercial_evidence(**candidate)
    candidate["verify_original_proof"].assert_not_called()


def test_artifact_size_limit_inclusive(candidate):
    artifact = b"x" * MAX_ARTIFACT_BYTES
    verifier = candidate["verify_original_proof"]
    verifier.return_value = replace(
        verifier.return_value,
        artifact_size=len(artifact),
        artifact_sha256=sha256(artifact).hexdigest(),
    )
    candidate["artifact"] = artifact
    result = prepare_wacom_commercial_evidence(**candidate)
    assert result.reference.artifact_size == MAX_ARTIFACT_BYTES
