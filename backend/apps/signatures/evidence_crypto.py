"""Draft evidence envelope codec; no key management, storage or access decisions."""

import json
import re
import secrets
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap, aes_key_unwrap, aes_key_wrap

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence import (
    MAX_ARTIFACT_BYTES,
    EvidenceReference,
    require_artifact_integrity,
    require_manifest_integrity,
)
from apps.signatures.lifecycle import SignatureLifecycleError

_KEY_REF = re.compile(r"[A-Za-z0-9_-]{1,128}")
_VERSION = "titansign-envelope-v1"
_ERROR = "signature_evidence_integrity_failed"


@dataclass(frozen=True, slots=True)
class EvidenceBinding:
    scope: ChallengeScope
    reference: EvidenceReference
    receipt_fingerprint: str
    consent_sha256: str
    manifest_sha256: str


@dataclass(frozen=True, slots=True)
class EncryptedEvidence:
    version: str
    key_ref: str
    nonce: bytes = field(repr=False)
    wrapped_key: bytes = field(repr=False)
    ciphertext: bytes = field(repr=False)


def _associated_data(binding: EvidenceBinding, key_ref: str, wrapping_key: bytes) -> bytes:
    if not isinstance(binding, EvidenceBinding):
        raise SignatureLifecycleError(_ERROR)
    if not isinstance(key_ref, str) or not _KEY_REF.fullmatch(key_ref):
        raise SignatureLifecycleError(_ERROR)
    if type(wrapping_key) is not bytes or len(wrapping_key) != 32:
        raise SignatureLifecycleError(_ERROR)
    require_manifest_integrity(
        scope=binding.scope,
        reference=binding.reference,
        receipt_fingerprint=binding.receipt_fingerprint,
        consent_sha256=binding.consent_sha256,
        expected_manifest_sha256=binding.manifest_sha256,
    )
    size = binding.reference.artifact_size
    if not 0 < size <= MAX_ARTIFACT_BYTES:
        raise SignatureLifecycleError(_ERROR)
    payload = json.dumps(
        [_VERSION, "AES-256-GCM", "AES-256-KW", key_ref, binding.manifest_sha256],
        separators=(",", ":"),
    )
    return payload.encode("ascii")


def encrypt_evidence(
    *,
    binding: EvidenceBinding,
    artifact: bytes,
    key_ref: str,
    wrapping_key: bytes,
) -> EncryptedEvidence:
    """Create a fresh data key and nonce; wrap the key with a trusted external KEK."""
    aad = _associated_data(binding, key_ref, wrapping_key)
    require_artifact_integrity(binding.reference, artifact)
    data_key = AESGCM.generate_key(bit_length=256)
    nonce = secrets.token_bytes(12)
    return EncryptedEvidence(
        version=_VERSION,
        key_ref=key_ref,
        nonce=nonce,
        wrapped_key=aes_key_wrap(wrapping_key, data_key),
        ciphertext=AESGCM(data_key).encrypt(nonce, artifact, aad),
    )


def decrypt_evidence(
    *,
    binding: EvidenceBinding,
    envelope: EncryptedEvidence,
    expected_key_ref: str,
    wrapping_key: bytes,
) -> bytes:
    """Release bytes only after authentication and digest validation.

    All binding fields and the key reference must come from trusted metadata.
    Never resolve a key solely from an untrusted envelope or call without access checks.
    """
    aad = _associated_data(binding, expected_key_ref, wrapping_key)
    if not isinstance(envelope, EncryptedEvidence):
        raise SignatureLifecycleError(_ERROR)
    if (
        envelope.version != _VERSION
        or envelope.key_ref != expected_key_ref
        or type(envelope.nonce) is not bytes
        or len(envelope.nonce) != 12
        or type(envelope.wrapped_key) is not bytes
        or len(envelope.wrapped_key) != 40
        or type(envelope.ciphertext) is not bytes
        or len(envelope.ciphertext) != binding.reference.artifact_size + 16
    ):
        raise SignatureLifecycleError(_ERROR)
    try:
        data_key = aes_key_unwrap(wrapping_key, envelope.wrapped_key)
        artifact = AESGCM(data_key).decrypt(envelope.nonce, envelope.ciphertext, aad)
    except (InvalidTag, InvalidUnwrap, ValueError):
        raise SignatureLifecycleError(_ERROR) from None
    require_artifact_integrity(binding.reference, artifact)
    return artifact
