"""Draft scoped key resolver for the software envelope codec.

No real secret backend is configured. A production KMS adapter should perform
key wrapping inside its security boundary instead of exporting raw KEKs.
The caller must establish authorization and trusted evidence metadata first.
"""

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence_crypto import (
    EncryptedEvidence,
    EvidenceBinding,
    decrypt_evidence,
    encrypt_evidence,
)
from apps.signatures.lifecycle import SignatureLifecycleError

_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ERROR = "signature_evidence_key_unavailable"


class KeyState(StrEnum):
    ACTIVE = "active"
    DECRYPT_ONLY = "decrypt_only"
    REVOKED = "revoked"


@dataclass(frozen=True, slots=True)
class ScopedWrappingKey:
    tenant_id: str
    key_ref: str
    state: KeyState
    material: bytes = field(repr=False)


class EvidenceKeyProvider(Protocol):
    def active_key(self, tenant_id: str) -> ScopedWrappingKey:
        """Resolve the current encryption key for a trusted tenant."""
        ...

    def historical_key(self, tenant_id: str, key_ref: str) -> ScopedWrappingKey:
        """Resolve the exact trusted historical key version."""
        ...


def _valid_identifier(value: object) -> bool:
    return isinstance(value, str) and bool(_IDENTIFIER.fullmatch(value))


def _tenant(binding: EvidenceBinding) -> str:
    if not isinstance(binding, EvidenceBinding):
        raise SignatureLifecycleError(_ERROR)
    if not isinstance(binding.scope, ChallengeScope):
        raise SignatureLifecycleError(_ERROR)
    tenant = binding.scope.tenant_id
    if not _valid_identifier(tenant):
        raise SignatureLifecycleError(_ERROR)
    return tenant


def _validate_key(
    key: ScopedWrappingKey,
    *,
    tenant_id: str,
    expected_ref: str | None,
    for_encryption: bool,
) -> None:
    if (
        not isinstance(key, ScopedWrappingKey)
        or key.tenant_id != tenant_id
        or not _valid_identifier(key.key_ref)
        or (expected_ref is not None and key.key_ref != expected_ref)
        or not isinstance(key.state, KeyState)
        or key.state is KeyState.REVOKED
        or (for_encryption and key.state is not KeyState.ACTIVE)
        or type(key.material) is not bytes
        or len(key.material) != 32
    ):
        raise SignatureLifecycleError(_ERROR)


def encrypt_with_provider(
    *,
    provider: EvidenceKeyProvider,
    binding: EvidenceBinding,
    artifact: bytes,
) -> EncryptedEvidence:
    tenant = _tenant(binding)
    try:
        key = provider.active_key(tenant)
    except Exception:
        raise SignatureLifecycleError(_ERROR) from None
    _validate_key(key, tenant_id=tenant, expected_ref=None, for_encryption=True)
    return encrypt_evidence(
        binding=binding,
        artifact=artifact,
        key_ref=key.key_ref,
        wrapping_key=key.material,
    )


def decrypt_with_provider(
    *,
    provider: EvidenceKeyProvider,
    binding: EvidenceBinding,
    envelope: EncryptedEvidence,
    expected_key_ref: str,
) -> bytes:
    tenant = _tenant(binding)
    # The reference must come from authorized storage metadata, never the envelope.
    if not _valid_identifier(expected_key_ref):
        raise SignatureLifecycleError(_ERROR)
    if not isinstance(envelope, EncryptedEvidence) or envelope.key_ref != expected_key_ref:
        raise SignatureLifecycleError(_ERROR)
    try:
        key = provider.historical_key(tenant, expected_key_ref)
    except Exception:
        raise SignatureLifecycleError(_ERROR) from None
    _validate_key(key, tenant_id=tenant, expected_ref=expected_key_ref, for_encryption=False)
    return decrypt_evidence(
        binding=binding,
        envelope=envelope,
        expected_key_ref=expected_key_ref,
        wrapping_key=key.material,
    )
