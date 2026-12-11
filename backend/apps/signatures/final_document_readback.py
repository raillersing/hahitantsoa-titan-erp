"""Candidate TS-005/009 finalization readback boundary.

Storage must be private, immutable, authorized and bound to the trusted revision.
The canonical key is not authorization and does not itself prevent overwrites.
This module verifies bytes, not PDF structure, page semantics or legal signatures.
No rendering, filesystem access, network calls or storage writes are performed.
"""

import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from io import BytesIO
from typing import BinaryIO, Literal
from uuid import UUID

from apps.documents.revision_integrity import (
    ArtifactFingerprint,
    verify_artifact,
)
from apps.signatures.lifecycle import SignatureLifecycleError

MAX_PDF_BYTES = 16 * 1024 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")
_HEADER = re.compile(rb"%PDF-(?:1\.[0-7]|2\.0)(?:\r|\n)")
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


def _valid_uuid(value: object) -> bool:
    return isinstance(value, UUID) and bool(value.int)


def _valid_digest(value: object) -> bool:
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


def pdf_artifact_key(reference: PDFArtifactRef) -> str:
    """Only derive keys from scoped typed metadata, never a supplied path."""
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
        or not 0 < fingerprint.size_bytes <= MAX_PDF_BYTES
    ):
        raise SignatureLifecycleError(_ERROR)
    return (
        f"titansign/{reference.tenant_id}/{reference.revision_id}/{reference.request_id}/"
        f"{reference.kind}/{fingerprint.sha256_hex}.pdf"
    )


def _read(reference: PDFArtifactRef, source: PDFReadbackSource) -> bytes:
    key = pdf_artifact_key(reference)
    # Read at most the expected size plus one byte. No unbounded storage read.
    budget = reference.fingerprint.size_bytes
    data = bytearray()
    try:
        with source.open_immutable(key) as stream:
            while True:
                size = min(64 * 1024, budget - len(data) + 1)
                chunk = stream.read(size)
                if type(chunk) is not bytes or len(chunk) > size:
                    raise SignatureLifecycleError(_ERROR)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > budget:
                    raise SignatureLifecycleError(_ERROR)
        content = bytes(data)
        verify_artifact(BytesIO(content), expected=reference.fingerprint, max_bytes=MAX_PDF_BYTES)
    except Exception:
        raise SignatureLifecycleError(_ERROR) from None
    # These are format sanity checks only; a real PDF verifier is still required.
    if not _HEADER.match(content) or not content.rstrip(b"\x00\t\n\f\r ").endswith(b"%%EOF"):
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
    for kind, digest, ref in (
        ("original", scope.original_sha256, source.original),
        ("final", scope.final_sha256, source.final),
    ):
        pdf_artifact_key(ref)
        if (
            ref.kind != kind
            or ref.tenant_id != scope.tenant_id
            or ref.request_id != scope.request_id
            or ref.revision_id != scope.revision_id
            or ref.fingerprint.sha256_hex != digest
        ):
            raise SignatureLifecycleError(_ERROR)
    return _read(source.original, source), _read(source.final, source)


@dataclass(frozen=True, slots=True)
class PDFIntegrityReport:
    """Internal byte integrity evidence for the exact original and final artifacts."""

    original: ArtifactFingerprint
    final: ArtifactFingerprint
    pades: Literal["not_assessed"] = field(init=False, default="not_assessed")
    certificate_trust: Literal["not_assessed"] = field(init=False, default="not_assessed")
    trusted_timestamp: Literal["not_assessed"] = field(init=False, default="not_assessed")


def verify_pdf_integrity(scope: PDFReadbackScope, source: PDFReadbackSource) -> PDFIntegrityReport:
    """Return a report only after both scoped, authorized storage reads verify."""
    read_verified_pdf_pair(scope, source)
    return PDFIntegrityReport(original=source.original.fingerprint, final=source.final.fingerprint)
