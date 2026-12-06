import hashlib
from dataclasses import replace
from uuid import UUID

import pytest

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence import EvidenceReference, evidence_manifest_fingerprint
from apps.signatures.evidence_crypto import EvidenceBinding
from apps.signatures.evidence_keys import (
    KeyState,
    ScopedWrappingKey,
    decrypt_with_provider,
    encrypt_with_provider,
)
from apps.signatures.lifecycle import SignatureLifecycleError

ARTIFACT = b"synthetic evidence"
SCOPE = ChallengeScope(UUID(int=1), "ergon", "r1", "v1", "p1", "web", "a" * 64, "b" * 64)
REFERENCE = EvidenceReference(UUID(int=2), hashlib.sha256(ARTIFACT).hexdigest(), len(ARTIFACT))
MANIFEST = evidence_manifest_fingerprint(
    scope=SCOPE,
    reference=REFERENCE,
    receipt_fingerprint="c" * 64,
    consent_sha256="d" * 64,
)
BINDING = EvidenceBinding(SCOPE, REFERENCE, "c" * 64, "d" * 64, MANIFEST)
KEY = ScopedWrappingKey("ergon", "v1", KeyState.ACTIVE, b"k" * 32)
ERROR = "signature_evidence_key_unavailable"


class FakeProvider:
    def __init__(self):
        self.active = KEY
        self.history = KEY
        self.calls = []

    def active_key(self, tenant_id):
        self.calls.append(("active", tenant_id))
        return self.active

    def historical_key(self, tenant_id, key_ref):
        self.calls.append(("historical", tenant_id, key_ref))
        return self.history


def encrypt(provider):
    return encrypt_with_provider(provider=provider, binding=BINDING, artifact=ARTIFACT)


def decrypt(provider, envelope, expected_ref="v1"):
    return decrypt_with_provider(
        provider=provider,
        binding=BINDING,
        envelope=envelope,
        expected_key_ref=expected_ref,
    )


def test_rotation_preserves_historical_decryption():
    provider = FakeProvider()
    old = encrypt(provider)
    provider.active = replace(KEY, key_ref="v2", material=b"n" * 32)
    provider.history = replace(KEY, state=KeyState.DECRYPT_ONLY)
    new = encrypt(provider)
    assert old.key_ref == "v1" and new.key_ref == "v2"
    assert decrypt(provider, old) == ARTIFACT
    provider.history = provider.active
    assert decrypt(provider, new, "v2") == ARTIFACT
    assert provider.calls == [
        ("active", "ergon"),
        ("active", "ergon"),
        ("historical", "ergon", "v1"),
        ("historical", "ergon", "v2"),
    ]
    assert "material=" not in repr(KEY)


@pytest.mark.parametrize(
    "change",
    [
        {"tenant_id": "other"},
        {"key_ref": ""},
        {"key_ref": "../key"},
        {"state": KeyState.DECRYPT_ONLY},
        {"state": KeyState.REVOKED},
        {"state": "active"},
        {"material": b"short"},
        {"material": bytearray(32)},
    ],
)
def test_invalid_active_key_rejected(change):
    provider = FakeProvider()
    provider.active = replace(KEY, **change)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        encrypt(provider)


@pytest.mark.parametrize(
    "change",
    [
        {"tenant_id": "other"},
        {"key_ref": "v2"},
        {"state": KeyState.REVOKED},
        {"state": "decrypt_only"},
        {"material": b"short"},
    ],
)
def test_invalid_historical_key_rejected(change):
    provider = FakeProvider()
    envelope = encrypt(provider)
    provider.history = replace(KEY, **change)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        decrypt(provider, envelope)


def test_untrusted_envelope_cannot_select_key():
    provider = FakeProvider()
    envelope = replace(encrypt(provider), key_ref="other")
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        decrypt(provider, envelope)
    assert provider.calls == [("active", "ergon")]


@pytest.mark.parametrize("ref", ["", "../key", None])
def test_invalid_expected_reference_rejected_without_lookup(ref):
    provider = FakeProvider()
    envelope = encrypt(provider)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        decrypt(provider, envelope, ref)
    assert provider.calls == [("active", "ergon")]


def test_missing_keys_fail_closed():
    provider = FakeProvider()
    envelope = encrypt(provider)
    provider.active = None
    provider.history = None
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        encrypt(provider)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        decrypt(provider, envelope)


def test_provider_failure_does_not_expose_exception():
    class BrokenProvider:
        def active_key(self, tenant_id):
            raise RuntimeError("synthetic secret backend error")

        def historical_key(self, tenant_id, key_ref):
            raise RuntimeError("synthetic secret backend error")

    envelope = encrypt(FakeProvider())
    provider = BrokenProvider()
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        encrypt(provider)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        decrypt(provider, envelope)
