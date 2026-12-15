"""Versioned local software wrapping keyring for TitanSign Evidence Vault.

Implements `EvidenceKeyProvider` without any external KMS call while supporting
forward-only multi-version key transitions:
- Exactly one key version is `ACTIVE` for encrypting new evidence envelopes.
- Older key versions remain `DECRYPT_ONLY` so immutable append-only historical
  proofs remain readable without ever altering stored rows or disabling triggers.
- `REVOKED` keys and unknown key references always fail closed.
- Explicit single-seed configuration (`TITANSIGN_EVIDENCE_WRAPPING_KEY`) stays
  backward-compatible (`ergon_local_v1`) when no versioned keyring is configured.

Security note: keeping a key in `DECRYPT_ONLY` preserves historical readability;
it is NOT a cryptographic revocation of a compromised key.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from django.conf import settings

from apps.signatures.evidence_keys import KeyState, ScopedWrappingKey
from apps.signatures.lifecycle import SignatureLifecycleError

_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_MIN_SEED_LENGTH = 32
_DEFAULT_LEGACY_KEY_REF = "ergon_local_v1"
_ERROR = "signature_evidence_key_unavailable"


@dataclass(frozen=True, slots=True)
class LocalKeyringEntry:
    key_ref: str
    state: KeyState
    seed: str = field(repr=False)


def _validate_identifier(value: object) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise SignatureLifecycleError(_ERROR)
    return value


def _validate_seed(value: object) -> str:
    if not isinstance(value, str) or len(value.strip()) < _MIN_SEED_LENGTH:
        raise SignatureLifecycleError(_ERROR)
    return value


def _parse_state(value: object) -> KeyState:
    if isinstance(value, KeyState):
        return value
    if not isinstance(value, str):
        raise SignatureLifecycleError(_ERROR)
    try:
        return KeyState(value)
    except ValueError:
        raise SignatureLifecycleError(_ERROR) from None


def _derive_tenant_kek(seed: str, tenant_id: str, key_ref: str) -> bytes:
    """Deterministic HMAC-SHA256 KEK derivation compatible with `ergon_local_v1`."""
    return hmac.new(
        seed.encode(),
        f"titansign-local-kek-v1:{tenant_id}:{key_ref}".encode(),
        hashlib.sha256,
    ).digest()


def _unique_json_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


class VersionedLocalEvidenceKeyProvider:
    """Fail-closed local multi-version `EvidenceKeyProvider` (zero external KMS call)."""

    def __init__(
        self,
        entries: Mapping[str, LocalKeyringEntry] | tuple[LocalKeyringEntry, ...],
        *,
        expected_active_key_ref: str | None = None,
    ) -> None:
        normalized: dict[str, LocalKeyringEntry] = {}
        seen_seeds: dict[str, str] = {}
        active_refs: list[str] = []

        if isinstance(entries, Mapping):
            raw_items = list(entries.items())
        elif isinstance(entries, (tuple, list)):
            raw_items = []
            for entry in entries:
                if not isinstance(entry, LocalKeyringEntry):
                    raise SignatureLifecycleError(_ERROR)
                raw_items.append((entry.key_ref, entry))
        else:
            raise SignatureLifecycleError(_ERROR)

        if not raw_items:
            raise SignatureLifecycleError(_ERROR)

        for map_key, entry in raw_items:
            if not isinstance(entry, LocalKeyringEntry):
                raise SignatureLifecycleError(_ERROR)
            key_ref = _validate_identifier(entry.key_ref)
            if map_key != key_ref or key_ref in normalized:
                raise SignatureLifecycleError(_ERROR)
            state = _parse_state(entry.state)
            seed = _validate_seed(entry.seed)
            normalized_seed = seed.strip()
            # Refuse identical seed reuse across distinct key versions (ignoring outer whitespace).
            if normalized_seed in seen_seeds:
                raise SignatureLifecycleError(_ERROR)
            seen_seeds[normalized_seed] = key_ref
            normalized[key_ref] = LocalKeyringEntry(key_ref=key_ref, state=state, seed=seed)
            if state is KeyState.ACTIVE:
                active_refs.append(key_ref)

        # Exactly one ACTIVE key version is mandatory for server-side key selection.
        if len(active_refs) != 1:
            raise SignatureLifecycleError(_ERROR)
        active_ref = active_refs[0]

        if expected_active_key_ref not in (None, ""):
            expected = _validate_identifier(expected_active_key_ref)
            if expected != active_ref:
                raise SignatureLifecycleError(_ERROR)

        self._entries: MappingProxyType[str, LocalKeyringEntry] = MappingProxyType(normalized)
        self._active_key_ref = active_ref

    @property
    def active_key_ref(self) -> str:
        return self._active_key_ref

    @property
    def configured_key_refs(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries.keys()))

    def __repr__(self) -> str:
        states = {ref: entry.state.value for ref, entry in sorted(self._entries.items())}
        return (
            f"VersionedLocalEvidenceKeyProvider("
            f"active_key_ref={self._active_key_ref!r}, keys={states!r})"
        )

    @classmethod
    def from_single_seed(
        cls, *, secret_seed: str, key_ref: str = _DEFAULT_LEGACY_KEY_REF
    ) -> VersionedLocalEvidenceKeyProvider:
        validated_ref = _validate_identifier(key_ref)
        validated_seed = _validate_seed(secret_seed)
        return cls(
            (
                LocalKeyringEntry(
                    key_ref=validated_ref,
                    state=KeyState.ACTIVE,
                    seed=validated_seed,
                ),
            )
        )

    @classmethod
    def from_raw_mapping(
        cls,
        raw_keyring: Mapping[str, object],
        *,
        expected_active_key_ref: str | None = None,
    ) -> VersionedLocalEvidenceKeyProvider:
        if not isinstance(raw_keyring, Mapping) or not raw_keyring:
            raise SignatureLifecycleError(_ERROR)
        parsed: dict[str, LocalKeyringEntry] = {}
        for key_ref, spec in raw_keyring.items():
            ref = _validate_identifier(key_ref)
            if not isinstance(spec, Mapping):
                raise SignatureLifecycleError(_ERROR)
            # Refuse unknown/ambiguous extra keys in key specifications.
            if set(spec.keys()) != {"state", "seed"}:
                raise SignatureLifecycleError(_ERROR)
            entry = LocalKeyringEntry(
                key_ref=ref,
                state=_parse_state(spec.get("state")),
                seed=_validate_seed(spec.get("seed")),
            )
            parsed[ref] = entry
        return cls(parsed, expected_active_key_ref=expected_active_key_ref)

    @classmethod
    def from_json(
        cls,
        raw_json: str,
        *,
        expected_active_key_ref: str | None = None,
    ) -> VersionedLocalEvidenceKeyProvider:
        if not isinstance(raw_json, str) or not raw_json.strip():
            raise SignatureLifecycleError(_ERROR)
        try:
            decoded = json.loads(raw_json, object_pairs_hook=_unique_json_object_pairs)
        except ValueError, RecursionError:
            raise SignatureLifecycleError(_ERROR) from None
        if not isinstance(decoded, Mapping):
            raise SignatureLifecycleError(_ERROR)
        return cls.from_raw_mapping(decoded, expected_active_key_ref=expected_active_key_ref)

    def active_key(self, tenant_id: str) -> ScopedWrappingKey:
        tenant = _validate_identifier(tenant_id)
        entry = self._entries[self._active_key_ref]
        if entry.state is not KeyState.ACTIVE:
            raise SignatureLifecycleError(_ERROR)
        return ScopedWrappingKey(
            tenant_id=tenant,
            key_ref=entry.key_ref,
            state=KeyState.ACTIVE,
            material=_derive_tenant_kek(entry.seed, tenant, entry.key_ref),
        )

    def historical_key(self, tenant_id: str, key_ref: str) -> ScopedWrappingKey:
        tenant = _validate_identifier(tenant_id)
        ref = _validate_identifier(key_ref)
        entry = self._entries.get(ref)
        if entry is None or entry.state is KeyState.REVOKED:
            raise SignatureLifecycleError(_ERROR)
        return ScopedWrappingKey(
            tenant_id=tenant,
            key_ref=entry.key_ref,
            state=entry.state,
            material=_derive_tenant_kek(entry.seed, tenant, entry.key_ref),
        )


def build_runtime_evidence_key_provider() -> VersionedLocalEvidenceKeyProvider:
    """Resolve the authoritative server-side local keyring from Django settings.

    Fail-closed rules:
    - Refuses ambiguous dual configuration where both `TITANSIGN_EVIDENCE_KEYRING_JSON`
      and `TITANSIGN_EVIDENCE_WRAPPING_KEY` are set simultaneously.
    - When `TITANSIGN_EVIDENCE_KEYRING_JSON` is configured, parses and validates the
      multi-version keyring (strictly 1 ACTIVE key, optional DECRYPT_ONLY/REVOKED keys).
    - When only `TITANSIGN_EVIDENCE_WRAPPING_KEY` is configured, preserves exact
      backward compatibility with `ergon_local_v1`.
    - When neither is configured, fails closed with `signature_evidence_key_unavailable`.
    """
    raw_keyring = getattr(settings, "TITANSIGN_EVIDENCE_KEYRING_JSON", "")
    raw_single = getattr(settings, "TITANSIGN_EVIDENCE_WRAPPING_KEY", "")
    raw_expected_active = getattr(settings, "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF", "")

    if raw_expected_active in (None, ""):
        expected_active: str | None = None
    elif isinstance(raw_expected_active, str):
        expected_active = _validate_identifier(raw_expected_active)
    else:
        raise SignatureLifecycleError(_ERROR)

    if raw_keyring in (None, ""):
        has_keyring = False
    elif isinstance(raw_keyring, str):
        has_keyring = bool(raw_keyring.strip())
    elif isinstance(raw_keyring, Mapping):
        if not raw_keyring:
            raise SignatureLifecycleError(_ERROR)
        has_keyring = True
    else:
        raise SignatureLifecycleError(_ERROR)

    if raw_single in (None, ""):
        has_single = False
    elif isinstance(raw_single, str):
        has_single = bool(raw_single.strip())
    else:
        raise SignatureLifecycleError(_ERROR)

    # Reject ambiguous dual configuration instead of silently picking one.
    if has_keyring and has_single:
        raise SignatureLifecycleError(_ERROR)

    if has_keyring:
        if isinstance(raw_keyring, Mapping):
            return VersionedLocalEvidenceKeyProvider.from_raw_mapping(
                raw_keyring, expected_active_key_ref=expected_active
            )
        return VersionedLocalEvidenceKeyProvider.from_json(
            raw_keyring, expected_active_key_ref=expected_active
        )

    if has_single:
        # Single-seed legacy mode is strictly bound to `ergon_local_v1`; refuse mismatch.
        if expected_active is not None and expected_active != _DEFAULT_LEGACY_KEY_REF:
            raise SignatureLifecycleError(_ERROR)
        return VersionedLocalEvidenceKeyProvider.from_single_seed(
            secret_seed=raw_single,
            key_ref=_DEFAULT_LEGACY_KEY_REF,
        )

    raise SignatureLifecycleError(_ERROR)
