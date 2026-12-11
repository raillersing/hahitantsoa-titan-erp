"""Candidate TS-005/009 finalization readback boundary.

Storage must be private, immutable, authorized and bound to the trusted revision.
The canonical key is not authorization and does not itself prevent overwrites.
This module verifies bytes, not PDF structure, page semantics or legal signatures.
No rendering, filesystem access, network calls or storage writes are performed.
"""

import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from typing import BinaryIO
from uuid import UUID

from apps.documents.revision_integrity import ArtifactFingerprint
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.pdf_limits import (
    DEFAULT_MAX_PDF_BYTES,
    PDF_READ_CHUNK_BYTES,
    PDFLimitError,
    has_basic_pdf_envelope,
    resolve_pdf_limit,
)

# Compatibility export: the default, not the configured effective budget.
MAX_PDF_BYTES = DEFAULT_MAX_PDF_BYTES
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ERROR = "signature_pdf_readback_invalid"


@dataclass(frozen=True, slots=True)
class PDFReadbackScope:
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    original_sha256: str
    final_sha256: str


@dataclass(frozen=True, slots=True)
class PDFArtifactRef:
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    kind: str
    fingerprint: ArtifactFingerprint


@dataclass(frozen=True, slots=True)
class PDFReadbackSource:
    original: PDFArtifactRef
    final: PDFArtifactRef
    open_immutable: Callable[[str], AbstractContextManager[BinaryIO]]
    tenant_max_pdf_bytes: int | None = None


def _valid_uuid(value: object) -> bool:
    return isinstance(value, UUID) and bool(value.int)


def _valid_digest(value: object) -> bool:
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


def _effective_limit(tenant_max_pdf_bytes: int | None) -> int:
    try:
        return resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
    except PDFLimitError:
        raise SignatureLifecycleError("signature_pdf_limit_invalid") from None


def pdf_artifact_key(
    reference: PDFArtifactRef, *, tenant_max_pdf_bytes: int | None = None
) -> str:
    """Derive keys from server-owned scoped metadata and the effective budget."""
    return _pdf_artifact_key(reference, _effective_limit(tenant_max_pdf_bytes))


def _pdf_artifact_key(reference: PDFArtifactRef, limit: int) -> str:
    if not isinstance(reference, PDFArtifactRef):
        raise SignatureLifecycleError(_ERROR)
    if any(
        not _valid_uuid(value)
        for value in (reference.tenant_id, reference.request_id, reference.revision_id)
    ):
        raise SignatureLifecycleError(_ERROR)
    fingerprint = reference.fingerprint
    if (
        reference.kind not in ("original", "final")
        or not isinstance(fingerprint, ArtifactFingerprint)
        or not _valid_digest(fingerprint.sha256_hex)
        or type(fingerprint.size_bytes) is not int
        or not 0 < fingerprint.size_bytes <= limit
    ):
        raise SignatureLifecycleError(_ERROR)
    return (
        f"titansign/{reference.tenant_id}/{reference.revision_id}/{reference.request_id}/"
        f"{reference.kind}/{fingerprint.sha256_hex}.pdf"
    )


def _read(reference: PDFArtifactRef, source: PDFReadbackSource, limit: int) -> bytes:
    key = _pdf_artifact_key(reference, limit)
    # Read at most the expected size plus one byte. No unbounded storage read.
    budget = reference.fingerprint.size_bytes
    data = bytearray()
    digest = sha256()
    try:
        with source.open_immutable(key) as stream:
            while True:
                size = min(PDF_READ_CHUNK_BYTES, budget - len(data) + 1)
                chunk = stream.read(size)
                if type(chunk) is not bytes or len(chunk) > size:
                    raise SignatureLifecycleError(_ERROR)
                if not chunk:
                    break
                if len(data) + len(chunk) > budget:
                    raise SignatureLifecycleError(_ERROR)
                digest.update(chunk)
                data.extend(chunk)
        if len(data) != budget or not compare_digest(
            digest.hexdigest(), reference.fingerprint.sha256_hex
        ):
            raise SignatureLifecycleError(_ERROR)
        content = bytes(data)
    except Exception:
        raise SignatureLifecycleError(_ERROR) from None
    # These are format sanity checks only; a real PDF verifier is still required.
    if not has_basic_pdf_envelope(content):
        raise SignatureLifecycleError(_ERROR)
    return content


def read_verified_pdf_pair(
    scope: PDFReadbackScope, source: PDFReadbackSource
) -> tuple[bytes, bytes]:
    """Read both exact artifacts after validating all references, before any I/O."""
    if (
        not isinstance(scope, PDFReadbackScope)
        or not isinstance(source, PDFReadbackSource)
        or not callable(source.open_immutable)
        or not _valid_digest(scope.original_sha256)
        or not _valid_digest(scope.final_sha256)
        or scope.original_sha256 == scope.final_sha256
    ):
        raise SignatureLifecycleError(_ERROR)
    limit = _effective_limit(source.tenant_max_pdf_bytes)
    for kind, digest, ref in (
        ("original", scope.original_sha256, source.original),
        ("final", scope.final_sha256, source.final),
    ):
        _pdf_artifact_key(ref, limit)
        if (
            ref.kind != kind
            or ref.tenant_id != scope.tenant_id
            or ref.request_id != scope.request_id
            or ref.revision_id != scope.revision_id
            or ref.fingerprint.sha256_hex != digest
        ):
            raise SignatureLifecycleError(_ERROR)
    return _read(source.original, source, limit), _read(source.final, source, limit)
