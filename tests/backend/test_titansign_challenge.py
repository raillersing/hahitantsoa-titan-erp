from dataclasses import replace
from uuid import UUID

import pytest

from apps.signatures.challenge import ChallengeScope, issue_challenge, verify_challenge

SCOPE = ChallengeScope(UUID(int=1), "ergon", "r1", "v1", "p1", "web", "a" * 64, "b" * 64)


def test_issue_and_verify():
    token, digest = issue_challenge(SCOPE)
    assert len(bytes.fromhex(token)) == 32
    assert len(bytes.fromhex(digest)) == 32
    assert token != digest
    assert verify_challenge(SCOPE, token, digest)


def test_tokens_from_two_issuances_are_not_interchangeable():
    first, first_digest = issue_challenge(SCOPE)
    second, second_digest = issue_challenge(SCOPE)
    assert first != second
    assert first_digest != second_digest
    assert not verify_challenge(SCOPE, second, first_digest)
    assert not verify_challenge(SCOPE, first, second_digest)


@pytest.mark.parametrize(
    "field,value",
    [
        ("session_id", UUID(int=2)),
        ("tenant_id", "other"),
        ("request_id", "r2"),
        ("revision_id", "v2"),
        ("participant_id", "p2"),
        ("provider", "native"),
        ("capabilities_sha256", "c" * 64),
        ("document_sha256", "d" * 64),
    ],
)
def test_scope_substitution_rejected(field, value):
    token, digest = issue_challenge(SCOPE)
    assert not verify_challenge(replace(SCOPE, **{field: value}), token, digest)


@pytest.mark.parametrize("bad", [None, 42, b"a" * 64, "", "a" * 63, "a" * 65, "A" * 64, "g" * 64])
def test_malformed_tokens_and_digests_rejected(bad):
    token, digest = issue_challenge(SCOPE)
    assert not verify_challenge(SCOPE, bad, digest)
    assert not verify_challenge(SCOPE, token, bad)


@pytest.mark.parametrize(
    "field,value",
    [
        ("session_id", UUID(int=0)),
        ("session_id", "not-uuid"),
        ("tenant_id", ""),
        ("request_id", "r\n1"),
        ("revision_id", "x" * 129),
        ("participant_id", 7),
        ("provider", "native/web"),
        ("capabilities_sha256", "A" * 64),
        ("document_sha256", "x" * 64),
    ],
)
def test_invalid_scope_rejected(field, value):
    with pytest.raises(ValueError, match="signature_challenge_scope_invalid"):
        replace(SCOPE, **{field: value})


def test_untyped_scope_rejected():
    with pytest.raises(ValueError, match="signature_challenge_scope_invalid"):
        issue_challenge({})
    token, digest = issue_challenge(SCOPE)
    assert not verify_challenge({}, token, digest)
