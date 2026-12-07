"""Bounded, byte-level integrity primitives for future document revisions.

This module does not authorize access, parse PDFs, freeze storage or persist
revisions. Callers must obtain the artifact from authorized private storage and
bind the verified bytes to an immutable object before relying on the result.
"""

from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from typing import BinaryIO


class RevisionIntegrityError(ValueError):
    """The artifact cannot be accepted as matching the expected bytes."""


@dataclass(frozen=True, slots=True)
class ArtifactFingerprint:
    sha256_hex: str
    size_bytes: int


def fingerprint_artifact(stream: BinaryIO, *, max_bytes: int) -> ArtifactFingerprint:
    """Hash the stream from its current position to EOF with a mandatory size cap."""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise RevisionIntegrityError("Invalid artifact size limit.")

    digest = sha256()
    size = 0
    while True:
        # Read at most one byte beyond the remaining budget to detect oversize.
        read_size = min(64 * 1024, max_bytes - size + 1)
        chunk = stream.read(read_size)
        if not isinstance(chunk, bytes):
            raise RevisionIntegrityError("Expected a binary artifact stream.")
        if len(chunk) > read_size:
            raise RevisionIntegrityError("Artifact stream exceeded requested read size.")
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise RevisionIntegrityError("Artifact exceeds size limit.")
        digest.update(chunk)

    if not size:
        raise RevisionIntegrityError("Empty artifact.")

    return ArtifactFingerprint(sha256_hex=digest.hexdigest(), size_bytes=size)


def verify_artifact(
    stream: BinaryIO, *, expected: ArtifactFingerprint, max_bytes: int
) -> ArtifactFingerprint:
    """Reject a missing, malformed or mismatched server-owned fingerprint."""
    if (
        not isinstance(expected, ArtifactFingerprint)
        or not isinstance(expected.sha256_hex, str)
        or len(expected.sha256_hex) != 64
        or any(char not in "0123456789abcdef" for char in expected.sha256_hex)
        or type(expected.size_bytes) is not int
        or expected.size_bytes <= 0
    ):
        raise RevisionIntegrityError("Invalid expected fingerprint.")

    actual = fingerprint_artifact(stream, max_bytes=max_bytes)
    if actual.size_bytes != expected.size_bytes or not compare_digest(
        actual.sha256_hex, expected.sha256_hex
    ):
        raise RevisionIntegrityError("Artifact fingerprint mismatch.")
    return actual
