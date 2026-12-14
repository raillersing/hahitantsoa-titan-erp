from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

from apps.signatures.challenge import ChallengeScope
from apps.signatures.consent import ConsentAcceptance, consent_fingerprint
from apps.signatures.lifecycle import SignatureLifecycleError

NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)
SCOPE = ChallengeScope(UUID(int=1), "ergon", "r1", "v1", "p1", "web", "a" * 64, "b" * 64)
ACCEPTANCE = ConsentAcceptance(
    SCOPE, "c" * 64, "v1", "d" * 64, "fr", "actor-1", "person-1", NOW, True
)


def check(acceptance=ACCEPTANCE):
    return consent_fingerprint(
        acceptance,
        scope=SCOPE,
        policy_sha256="c" * 64,
        version="v1",
        text_sha256="d" * 64,
        locale="fr",
        signer_ref="person-1",
        starts_at=NOW - timedelta(seconds=1),
        ends_at=NOW + timedelta(seconds=1),
    )


def test_consent_fingerprint_is_deterministic():
    digest = check()
    assert len(bytes.fromhex(digest)) == 32
    assert check(replace(ACCEPTANCE)) == digest
    assert check(replace(ACCEPTANCE, actor_ref="actor-2")) != digest
    equivalent = NOW.astimezone(timezone(timedelta(hours=3)))
    assert check(replace(ACCEPTANCE, accepted_at=equivalent)) == digest


@pytest.mark.parametrize(
    "change",
    [
        {"accepted": False},
        {"accepted": 1},
        {"scope": replace(SCOPE, document_sha256="e" * 64)},
        {"policy_sha256": "e" * 64},
        {"version": "v2"},
        {"text_sha256": "e" * 64},
        {"locale": "mg"},
        {"signer_ref": "other"},
        {"actor_ref": ""},
        {"accepted_at": NOW.replace(tzinfo=None)},
        {"accepted_at": NOW - timedelta(seconds=2)},
        {"accepted_at": NOW + timedelta(seconds=2)},
    ],
)
def test_consent_substitution_or_invalid_acceptance_rejected(change):
    with pytest.raises(SignatureLifecycleError, match="signature_consent_required"):
        check(replace(ACCEPTANCE, **change))
