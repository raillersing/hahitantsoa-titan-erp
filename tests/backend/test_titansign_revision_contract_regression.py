from io import BytesIO

import pytest

from apps.documents.revision_integrity import (
    RevisionIntegrityError,
    fingerprint_artifact,
    verify_artifact,
)


@pytest.mark.parametrize("expected", [None, {}, "invalid", 1])
def test_invalid_reference_rejected(expected):
    with pytest.raises(RevisionIntegrityError, match="Invalid expected fingerprint"):
        verify_artifact(BytesIO(b"synthetic"), expected=expected, max_bytes=100)


def test_stream_must_honor_chunk_size_even_within_total_budget():
    class NonconformingStream(BytesIO):
        def read(self, size=-1):
            return super().read(size + 1)

    with pytest.raises(RevisionIntegrityError, match="requested read size"):
        fingerprint_artifact(NonconformingStream(b"x" * 100_000), max_bytes=200_000)


def test_normal_stream_still_valid():
    stream = BytesIO(b"synthetic")
    reference = fingerprint_artifact(stream, max_bytes=100)
    assert verify_artifact(BytesIO(b"synthetic"), expected=reference, max_bytes=100) == reference
