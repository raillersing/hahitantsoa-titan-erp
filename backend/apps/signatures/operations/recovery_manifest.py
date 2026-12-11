"""TS-029 isolated backup inventory verification. No restore or KMS operations.

The expected snapshot and pinned signing key must come from an independent,
trusted recovery inventory. Successful verification is not proof of a usable DB
restore, decryptability, or completeness of the backup creation process.
"""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

_DIGEST = re.compile(r"[a-f0-9]{64}")
_KINDS = frozenset({"database", "object", "key_inventory"})
MAX_ARTIFACTS = 10_000
CHUNK_BYTES = 64 * 1024


class RecoveryError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class BackupArtifact:
    artifact_id: UUID
    kind: str
    size_bytes: int
    sha256_hex: str


@dataclass(frozen=True, slots=True)
class BackupManifest:
    snapshot_id: UUID
    tenant_id: UUID
    artifacts: tuple[BackupArtifact, ...]


@dataclass(frozen=True, slots=True)
class RecoveryResult:
    checked_artifacts: int
    checked_bytes: int
    inventory_verified: bool


def _uuid(value):
    return type(value) is UUID and bool(value.int)


def canonical_manifest(manifest):
    if (
        type(manifest) is not BackupManifest
        or not _uuid(manifest.snapshot_id)
        or not _uuid(manifest.tenant_id)
        or type(manifest.artifacts) is not tuple
        or not 2 <= len(manifest.artifacts) <= MAX_ARTIFACTS
    ):
        raise RecoveryError("backup_manifest_invalid")
    seen = set()
    counts = dict.fromkeys(_KINDS, 0)
    for artifact in manifest.artifacts:
        if (
            type(artifact) is not BackupArtifact
            or not _uuid(artifact.artifact_id)
            or artifact.artifact_id in seen
            or type(artifact.kind) is not str
            or artifact.kind not in _KINDS
            or type(artifact.size_bytes) is not int
            or not 0 < artifact.size_bytes < 2**63
            or type(artifact.sha256_hex) is not str
            or not _DIGEST.fullmatch(artifact.sha256_hex)
        ):
            raise RecoveryError("backup_manifest_invalid")
        seen.add(artifact.artifact_id)
        counts[artifact.kind] += 1
    if counts["database"] != 1 or counts["key_inventory"] != 1:
        raise RecoveryError("backup_manifest_invalid")
    rows = sorted(manifest.artifacts, key=lambda a: a.artifact_id.hex)
    return json.dumps(
        [
            "titansign-recovery-manifest-v1",
            str(manifest.tenant_id),
            str(manifest.snapshot_id),
            [[str(a.artifact_id), a.kind, a.size_bytes, a.sha256_hex] for a in rows],
        ],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def verify_backup(
    *,
    manifest,
    signature,
    pinned_key,
    expected_tenant,
    expected_snapshot,
    expected_manifest_sha256,
    available_ids,
    open_artifact,
    max_total_bytes,
):
    """Check exact authenticated inventory and all bytes in bounded chunks.

    open_artifact must return a private immutable binary context manager for the
    given opaque UUID. available_ids must enumerate that exact snapshot's files.
    No paths, secret keys, customer metadata or file content enter the result.
    """
    data = canonical_manifest(manifest)
    if (
        not _uuid(expected_tenant)
        or not _uuid(expected_snapshot)
        or manifest.tenant_id != expected_tenant
        or manifest.snapshot_id != expected_snapshot
        or type(expected_manifest_sha256) is not str
        or not _DIGEST.fullmatch(expected_manifest_sha256)
        or not compare_digest(sha256(data).hexdigest(), expected_manifest_sha256)
        or not isinstance(pinned_key, Ed25519PublicKey)
        or type(signature) is not bytes
        or len(signature) != 64
        or type(available_ids) is not frozenset
        or len(available_ids) > MAX_ARTIFACTS
        or any(not _uuid(a) for a in available_ids)
        or available_ids != frozenset(a.artifact_id for a in manifest.artifacts)
        or not callable(open_artifact)
        or type(max_total_bytes) is not int
        or max_total_bytes <= 0
    ):
        raise RecoveryError("backup_inventory_invalid")
    total = sum(a.size_bytes for a in manifest.artifacts)
    if total > max_total_bytes:
        raise RecoveryError("backup_budget_exceeded")
    try:
        pinned_key.verify(signature, data)
    except InvalidSignature:
        raise RecoveryError("backup_manifest_signature_invalid") from None
    for artifact in manifest.artifacts:
        digest = sha256()
        remaining = artifact.size_bytes
        try:
            with open_artifact(artifact.artifact_id) as stream:
                while remaining:
                    size = min(CHUNK_BYTES, remaining)
                    chunk = stream.read(size)
                    if type(chunk) is not bytes or not 0 < len(chunk) <= size:
                        raise RecoveryError("backup_artifact_invalid")
                    digest.update(chunk)
                    remaining -= len(chunk)
                tail = stream.read(1)
                if type(tail) is not bytes or tail != b"":
                    raise RecoveryError("backup_artifact_invalid")
        except Exception:
            raise RecoveryError("backup_artifact_invalid") from None
        if not compare_digest(digest.hexdigest(), artifact.sha256_hex):
            raise RecoveryError("backup_artifact_invalid")
    return RecoveryResult(len(manifest.artifacts), total, True)
