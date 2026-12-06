from dataclasses import replace
from uuid import UUID

import pytest

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence import EvidenceReference, evidence_manifest_fingerprint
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
