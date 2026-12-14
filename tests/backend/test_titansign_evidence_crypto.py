import hashlib
from dataclasses import replace
from uuid import UUID

import pytest

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence import EvidenceReference, evidence_manifest_fingerprint
from apps.signatures.evidence_crypto import (
    EvidenceBinding,
    decrypt_evidence,
    encrypt_evidence,
)
from apps.signatures.lifecycle import SignatureLifecycleError

ARTIFACT = b"synthetic evidence only"
KEY = b"k" * 32
KEY_REF = "test-key-v1"
SCOPE = ChallengeScope(UUID(int=1), "ergon", "r1", "v1", "p1", "web", "a" * 64, "b" * 64)
REFERENCE = EvidenceReference(UUID(int=2), hashlib.sha256(ARTIFACT).hexdigest(), len(ARTIFACT))


def binding_for(scope=SCOPE, reference=REFERENCE, receipt="c" * 64, consent="d" * 64):
    manifest = evidence_manifest_fingerprint(
        scope=scope,
        reference=reference,
        receipt_fingerprint=receipt,
        consent_sha256=consent,
    )
    return EvidenceBinding(scope, reference, receipt, consent, manifest)


def encrypt(**overrides):
    facts = dict(binding=binding_for(), artifact=ARTIFACT, key_ref=KEY_REF, wrapping_key=KEY)
    return encrypt_evidence(**(facts | overrides))


def decrypt(envelope, **overrides):
    facts = dict(binding=binding_for(), expected_key_ref=KEY_REF, wrapping_key=KEY)
    return decrypt_evidence(envelope=envelope, **(facts | overrides))


def flip(data):
    return bytes([data[0] ^ 1]) + data[1:]


def test_roundtrip_and_fresh_envelopes():
    first = encrypt()
    second = encrypt()
    assert decrypt(first) == decrypt(second) == ARTIFACT
    assert first.nonce != second.nonce
    assert first.wrapped_key != second.wrapped_key
    assert first.ciphertext != second.ciphertext
    assert len(first.wrapped_key) == 40
    assert len(first.ciphertext) == len(ARTIFACT) + 16
    assert "ciphertext=" not in repr(first)


@pytest.mark.parametrize(
    "field",
    ["nonce", "wrapped_key", "ciphertext"],
)
def test_tampered_envelope_rejected(field):
    envelope = encrypt()
    tampered = replace(envelope, **{field: flip(getattr(envelope, field))})
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        decrypt(tampered)


@pytest.mark.parametrize(
    "change",
    [
        {"version": "unknown"},
        {"key_ref": "other"},
        {"nonce": b""},
        {"wrapped_key": b""},
        {"ciphertext": b""},
        {"ciphertext": None},
    ],
)
def test_malformed_envelope_rejected(change):
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        decrypt(replace(encrypt(), **change))


@pytest.mark.parametrize(
    "overrides",
    [
        {"wrapping_key": b"x" * 32},
        {"expected_key_ref": "other"},
        {"binding": binding_for(scope=replace(SCOPE, tenant_id="other"))},
        {"binding": binding_for(scope=replace(SCOPE, document_sha256="f" * 64))},
        {"binding": binding_for(reference=replace(REFERENCE, evidence_id=UUID(int=3)))},
        {"binding": binding_for(receipt="e" * 64)},
        {"binding": binding_for(consent="e" * 64)},
        {"binding": replace(binding_for(), manifest_sha256="0" * 64)},
    ],
)
def test_wrong_key_or_context_rejected(overrides):
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        decrypt(encrypt(), **overrides)


def test_key_reference_substitution_even_with_same_key_rejected():
    envelope = replace(encrypt(), key_ref="other")
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        decrypt(envelope, expected_key_ref="other")


@pytest.mark.parametrize(
    "overrides",
    [
        {"artifact": b"tampered"},
        {"wrapping_key": b"k" * 16},
        {"key_ref": ""},
        {"key_ref": "invalid/path"},
    ],
)
def test_invalid_encrypt_input_rejected(overrides):
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        encrypt(**overrides)
