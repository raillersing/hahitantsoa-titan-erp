"""Draft evidence manifest binding; no artifact storage, sealing or verification."""

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from uuid import UUID

from apps.signatures.challenge import ChallengeScope
from apps.signatures.idempotency import completion_fingerprint
from apps.signatures.lifecycle import SignatureLifecycleError

_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_SIZE = 2**63 - 1
# Provisional in-memory limit; ingestion must separately cap request bodies.
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class EvidenceReference:
    evidence_id: UUID
    artifact_sha256: str
    artifact_size: int


def evidence_manifest_fingerprint(
    *,
    scope: ChallengeScope,
    reference: EvidenceReference,
    receipt_fingerprint: str,
    consent_sha256: str,
) -> str:
    """Bind a server-computed artifact reference to the receipt and exact scope.

    The digest does not prove that the artifact exists, is authentic, or has
    been verified. The future vault must supply these facts and seal the manifest.
    """
    error = "signature_evidence_integrity_failed"
    if not isinstance(scope, ChallengeScope) or not isinstance(reference, EvidenceReference):
        raise SignatureLifecycleError(error)
    if not isinstance(reference.evidence_id, UUID) or not reference.evidence_id.int:
        raise SignatureLifecycleError(error)
    if type(reference.artifact_size) is not int or not 0 < reference.artifact_size <= _MAX_SIZE:
        raise SignatureLifecycleError(error)
    digests = (reference.artifact_sha256, receipt_fingerprint, consent_sha256)
    if any(not isinstance(x, str) or not _DIGEST.fullmatch(x) for x in digests):
        raise SignatureLifecycleError(error)
    payload = json.dumps(
        [
            "titansign-evidence-manifest-v1",
            str(reference.evidence_id),
            "sha256",
            reference.artifact_sha256,
            reference.artifact_size,
            receipt_fingerprint,
            consent_sha256,
        ],
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("ascii")).hexdigest()
    return completion_fingerprint(scope, digest)


def require_artifact_integrity(reference: EvidenceReference, artifact: bytes) -> None:
    """Check actual immutable bytes against a trusted reference, not authenticity."""
    error = "signature_evidence_integrity_failed"
    if not isinstance(reference, EvidenceReference) or type(artifact) is not bytes:
        raise SignatureLifecycleError(error)
    if not isinstance(reference.evidence_id, UUID) or not reference.evidence_id.int:
        raise SignatureLifecycleError(error)
    if (
        type(reference.artifact_size) is not int
        or not 0 < reference.artifact_size <= MAX_ARTIFACT_BYTES
        or len(artifact) != reference.artifact_size
        or not isinstance(reference.artifact_sha256, str)
        or not _DIGEST.fullmatch(reference.artifact_sha256)
    ):
        raise SignatureLifecycleError(error)
    actual_digest = hashlib.sha256(artifact).hexdigest()
    if not secrets.compare_digest(actual_digest, reference.artifact_sha256):
        raise SignatureLifecycleError(error)


def require_manifest_integrity(
    *,
    scope: ChallengeScope,
    reference: EvidenceReference,
    receipt_fingerprint: str,
    consent_sha256: str,
    expected_manifest_sha256: str,
) -> None:
    """Compare against trusted metadata; a digest alone is not a cryptographic seal."""
    if not isinstance(expected_manifest_sha256, str) or not _DIGEST.fullmatch(
        expected_manifest_sha256
    ):
        raise SignatureLifecycleError("signature_evidence_integrity_failed")
    actual = evidence_manifest_fingerprint(
        scope=scope,
        reference=reference,
        receipt_fingerprint=receipt_fingerprint,
        consent_sha256=consent_sha256,
    )
    if not secrets.compare_digest(actual, expected_manifest_sha256):
        raise SignatureLifecycleError("signature_evidence_integrity_failed")
