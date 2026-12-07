import hashlib
from dataclasses import replace
from uuid import UUID

import pytest

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence import (
    MAX_ARTIFACT_BYTES,
    EvidenceReference,
    evidence_manifest_fingerprint,
    require_artifact_integrity,
    require_manifest_integrity,
)
from apps.signatures.lifecycle import SignatureLifecycleError

SCOPE = ChallengeScope(UUID(int=1), "ergon", "r1", "v1", "p1", "web", "a" * 64, "b" * 64)
REFERENCE = EvidenceReference(UUID(int=2), "c" * 64, 128)


def check(reference=REFERENCE, scope=SCOPE, receipt="d" * 64, consent="e" * 64):
    return evidence_manifest_fingerprint(
        scope=scope,
        reference=reference,
        receipt_fingerprint=receipt,
        consent_sha256=consent,
    )


def test_manifest_is_deterministic():
    digest = check()
    assert len(bytes.fromhex(digest)) == 32
    assert check(replace(REFERENCE)) == digest


@pytest.mark.parametrize(
    "change",
    [
        {"evidence_id": UUID(int=3)},
        {"artifact_sha256": "f" * 64},
        {"artifact_size": 129},
    ],
)
def test_manifest_changes_with_evidence(change):
    assert check(replace(REFERENCE, **change)) != check()


def test_manifest_binds_context_and_receipt():
    assert check(scope=replace(SCOPE, tenant_id="other")) != check()
    assert check(receipt="f" * 64) != check()
    assert check(consent="f" * 64) != check()


@pytest.mark.parametrize(
    "change",
    [
        {"evidence_id": UUID(int=0)},
        {"evidence_id": "wrong"},
        {"artifact_sha256": "X" * 64},
        {"artifact_size": 0},
        {"artifact_size": -1},
        {"artifact_size": True},
        {"artifact_size": 2**63},
    ],
)
def test_invalid_evidence_rejected(change):
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        check(replace(REFERENCE, **change))


@pytest.mark.parametrize("override", [{"receipt": "invalid"}, {"consent": None}])
def test_invalid_receipt_binding_rejected(override):
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        check(**override)


ARTIFACT = b"synthetic evidence"
ACTUAL_REFERENCE = EvidenceReference(
    UUID(int=2), hashlib.sha256(ARTIFACT).hexdigest(), len(ARTIFACT)
)


def test_artifact_integrity_accepts_exact_bytes():
    require_artifact_integrity(ACTUAL_REFERENCE, ARTIFACT)


@pytest.mark.parametrize(
    "artifact",
    [b"", b"short", b"X" + ARTIFACT[1:], ARTIFACT + b"x", bytearray(ARTIFACT), None],
)
def test_artifact_integrity_rejects_changed_or_invalid_content(artifact):
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        require_artifact_integrity(ACTUAL_REFERENCE, artifact)


@pytest.mark.parametrize(
    "change",
    [
        {"artifact_size": True},
        {"artifact_size": 0},
        {"artifact_size": MAX_ARTIFACT_BYTES + 1},
        {"artifact_sha256": "X" * 64},
        {"evidence_id": UUID(int=0)},
    ],
)
def test_artifact_integrity_rejects_invalid_metadata(change):
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        require_artifact_integrity(replace(ACTUAL_REFERENCE, **change), ARTIFACT)


def verify_manifest(**overrides):
    facts = {
        "scope": SCOPE,
        "reference": REFERENCE,
        "receipt_fingerprint": "d" * 64,
        "consent_sha256": "e" * 64,
        "expected_manifest_sha256": check(),
    }
    require_manifest_integrity(**(facts | overrides))


def test_manifest_verification_accepts_exact_metadata():
    verify_manifest()


@pytest.mark.parametrize(
    "override",
    [
        {"scope": replace(SCOPE, tenant_id="other")},
        {"reference": replace(REFERENCE, artifact_size=129)},
        {"receipt_fingerprint": "f" * 64},
        {"consent_sha256": "f" * 64},
        {"expected_manifest_sha256": "0" * 64},
        {"expected_manifest_sha256": "invalid"},
    ],
)
def test_manifest_verification_rejects_substitution(override):
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        verify_manifest(**override)
