from dataclasses import replace
from uuid import UUID

import pytest

from apps.signatures.challenge import ChallengeScope
from apps.signatures.idempotency import completion_fingerprint, require_matching_completion

SCOPE = ChallengeScope(UUID(int=1), "ergon", "r1", "v1", "p1", "web", "a" * 64, "b" * 64)
SUBMISSION = "c" * 64


def test_identical_submission_matches():
    first = completion_fingerprint(SCOPE, SUBMISSION)
    second = completion_fingerprint(replace(SCOPE), SUBMISSION)
    assert len(bytes.fromhex(first)) == 32
    assert require_matching_completion(first, second) is None


def test_changed_submission_conflicts():
    first = completion_fingerprint(SCOPE, SUBMISSION)
    second = completion_fingerprint(SCOPE, "d" * 64)
    with pytest.raises(ValueError, match="signature_idempotency_conflict"):
        require_matching_completion(first, second)


@pytest.mark.parametrize(
    "field,value",
    [
        ("session_id", UUID(int=2)),
        ("tenant_id", "other"),
        ("request_id", "r2"),
        ("revision_id", "v2"),
        ("participant_id", "p2"),
        ("provider", "native"),
        ("capabilities_sha256", "e" * 64),
        ("document_sha256", "f" * 64),
    ],
)
def test_changed_scope_conflicts(field, value):
    first = completion_fingerprint(SCOPE, SUBMISSION)
    second = completion_fingerprint(replace(SCOPE, **{field: value}), SUBMISSION)
    with pytest.raises(ValueError, match="signature_idempotency_conflict"):
        require_matching_completion(first, second)


@pytest.mark.parametrize("bad", [None, 42, b"a" * 64, "", "a" * 63, "A" * 64, "g" * 64])
def test_malformed_digests_fail_closed(bad):
    with pytest.raises(ValueError, match="signature_idempotency_submission_invalid"):
        completion_fingerprint(SCOPE, bad)
    valid = completion_fingerprint(SCOPE, SUBMISSION)
    with pytest.raises(ValueError, match="signature_idempotency_fingerprint_invalid"):
        require_matching_completion(bad, valid)
    with pytest.raises(ValueError, match="signature_idempotency_fingerprint_invalid"):
        require_matching_completion(valid, bad)


def test_invalid_scope_rejected():
    with pytest.raises(ValueError, match="signature_idempotency_scope_invalid"):
        completion_fingerprint({}, SUBMISSION)
