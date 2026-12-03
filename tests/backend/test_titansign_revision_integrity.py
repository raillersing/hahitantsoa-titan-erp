from dataclasses import replace
from hashlib import sha256
from io import BytesIO, StringIO

import pytest

from apps.documents.revision_integrity import (
    ArtifactFingerprint,
    RevisionIntegrityError,
    fingerprint_artifact,
    verify_artifact,
)

PAYLOAD = b"%PDF-1.7\nSynthetic byte sequence\n%%EOF\n"


def test_fingerprint_matches_exact_bytes_and_size():
    expected = ArtifactFingerprint(sha256(PAYLOAD).hexdigest(), len(PAYLOAD))
    assert fingerprint_artifact(BytesIO(PAYLOAD), max_bytes=len(PAYLOAD)) == expected
    assert verify_artifact(
        BytesIO(PAYLOAD), expected=expected, max_bytes=len(PAYLOAD)
    ) == expected


@pytest.mark.parametrize("changed", [PAYLOAD.replace(b"Synthetic", b"Different"), PAYLOAD + b"x"])
def test_changed_bytes_are_rejected(changed):
    expected = fingerprint_artifact(BytesIO(PAYLOAD), max_bytes=1024)
    with pytest.raises(RevisionIntegrityError, match="fingerprint mismatch"):
        verify_artifact(BytesIO(changed), expected=expected, max_bytes=1024)


@pytest.mark.parametrize("limit", [0, -1, True])
def test_invalid_size_limit_is_rejected(limit):
    with pytest.raises(RevisionIntegrityError, match="Invalid artifact size limit"):
        fingerprint_artifact(BytesIO(PAYLOAD), max_bytes=limit)


def test_oversized_artifact_is_rejected():
    with pytest.raises(RevisionIntegrityError, match="exceeds size limit"):
        fingerprint_artifact(BytesIO(PAYLOAD), max_bytes=len(PAYLOAD) - 1)


def test_empty_artifact_is_rejected():
    with pytest.raises(RevisionIntegrityError, match="Empty artifact"):
        fingerprint_artifact(BytesIO(), max_bytes=1024)


def test_text_stream_is_rejected():
    with pytest.raises(RevisionIntegrityError, match="binary artifact stream"):
        fingerprint_artifact(StringIO("not binary"), max_bytes=1024)


@pytest.mark.parametrize(
    "changes",
    [
        {"sha256_hex": "0" * 63},
        {"sha256_hex": "z" * 64},
        {"size_bytes": 0},
        {"size_bytes": True},
    ],
)
def test_malformed_expected_fingerprint_is_rejected(changes):
    expected = fingerprint_artifact(BytesIO(PAYLOAD), max_bytes=1024)
    with pytest.raises(RevisionIntegrityError, match="Invalid expected fingerprint"):
        verify_artifact(
            BytesIO(PAYLOAD), expected=replace(expected, **changes), max_bytes=1024
        )


def test_large_artifact_is_read_in_bounded_chunks():
    class BoundedStream(BytesIO):
        def read(self, size=-1):
            assert 0 < size <= 64 * 1024
            return super().read(size)

    payload = PAYLOAD * 5000
    actual = fingerprint_artifact(BoundedStream(payload), max_bytes=len(payload))
    assert actual == ArtifactFingerprint(sha256(payload).hexdigest(), len(payload))


def test_storage_read_error_is_not_treated_as_success():
    class FailedStream(BytesIO):
        def read(self, size=-1):
            raise OSError("Synthetic storage failure")

    with pytest.raises(OSError, match="Synthetic storage failure"):
        fingerprint_artifact(FailedStream(PAYLOAD), max_bytes=1024)
