"""Canonical finalization binding types and manifest digest (import-safe).

Shared single source of truth between Core `finalization_transaction.py` and
operational `operational_finalization.py`. Keeps zero Django ORM/model imports
so modules remain import-safe while `apps.signatures` is unregistered.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from uuid import UUID

from apps.signatures.lifecycle import SignatureLifecycleError

_DIGEST = re.compile(r"[0-9a-f]{64}")
_ERROR = "signature_finalization_invalid"


@dataclass(frozen=True, slots=True)
class ExpectedRoleEvidence:
    participant_id: UUID
    role: str
    evidence_id: UUID
    manifest_sha256: str
    key_ref: str


@dataclass(frozen=True, slots=True)
class FinalizationBinding:
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    original_sha256: str
    policy_sha256: str
    final_sha256: str
    roles: tuple[ExpectedRoleEvidence, ...]


def validate_finalization_binding(binding: FinalizationBinding) -> None:
    if not isinstance(binding, FinalizationBinding):
        raise SignatureLifecycleError(_ERROR)
    if any(
        not isinstance(value, UUID) or not value.int
        for value in (binding.tenant_id, binding.request_id, binding.revision_id)
    ):
        raise SignatureLifecycleError(_ERROR)
    if any(
        not isinstance(value, str) or not _DIGEST.fullmatch(value)
        for value in (binding.original_sha256, binding.policy_sha256, binding.final_sha256)
    ):
        raise SignatureLifecycleError(_ERROR)
    if (
        binding.original_sha256 == binding.final_sha256
        or type(binding.roles) is not tuple
        or not binding.roles
        or len(binding.roles) > 32
    ):
        raise SignatureLifecycleError(_ERROR)
    for role in binding.roles:
        if (
            not isinstance(role, ExpectedRoleEvidence)
            or any(
                not isinstance(value, UUID) or not value.int
                for value in (role.participant_id, role.evidence_id)
            )
            or not isinstance(role.role, str)
            or not role.role
            or not isinstance(role.key_ref, str)
            or not role.key_ref
            or not isinstance(role.manifest_sha256, str)
            or not _DIGEST.fullmatch(role.manifest_sha256)
        ):
            raise SignatureLifecycleError(_ERROR)
    if any(
        len({getattr(role, field) for role in binding.roles}) != len(binding.roles)
        for field in ("participant_id", "role", "evidence_id")
    ):
        raise SignatureLifecycleError(_ERROR)


def finalization_manifest(binding: FinalizationBinding) -> str:
    """Canonical aggregate binding digest shared by Core finalization and outbox verification."""
    validate_finalization_binding(binding)
    payload = [
        "titansign-finalization-binding-v1",
        str(binding.tenant_id),
        str(binding.request_id),
        str(binding.revision_id),
        binding.original_sha256,
        binding.policy_sha256,
        binding.final_sha256,
        [
            [str(role.participant_id), role.role, str(role.evidence_id), role.manifest_sha256]
            for role in binding.roles
        ],
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    ).hexdigest()


def roles_evidence_fingerprint(roles: tuple[ExpectedRoleEvidence, ...]) -> str:
    """Canonical SHA-256 fingerprint of the exact ordered role evidence set (including key_ref)."""
    payload = [
        [
            str(role.participant_id),
            role.role,
            str(role.evidence_id),
            role.manifest_sha256,
            role.key_ref,
        ]
        for role in roles
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    ).hexdigest()
