from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence_access import EvidenceReadGrant, require_evidence_read
from apps.signatures.lifecycle import SignatureLifecycleError

NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)
TENANT = UUID(int=1)
EVIDENCE = UUID(int=2)
SCOPE = ChallengeScope(
    UUID(int=3), str(TENANT), "r1", "v1", "p1", "web", "a" * 64, "b" * 64
)
GRANT = EvidenceReadGrant(
    1, TENANT, SCOPE, EVIDENCE, True, True, True, True, True, True, NOW
)


def check(grant=GRANT, scope=SCOPE, evidence=EVIDENCE, now=NOW):
    require_evidence_read(grant=grant, scope=scope, evidence_id=evidence, now=now)


def test_explicit_fresh_grant_allowed():
    check()
    check(now=NOW + timedelta(seconds=299))


@pytest.mark.parametrize(
    "change",
    [
        {"user_id": 0},
        {"user_id": True},
        {"tenant_id": UUID(int=4)},
        {"scope": replace(SCOPE, revision_id="other")},
        {"evidence_id": UUID(int=4)},
        {"user_active": False},
        {"membership_active": False},
        {"tenant_active": False},
        {"read_allowed": False},
        {"object_allowed": False},
        {"step_up_verified": False},
        {"read_allowed": 1},
        {"step_up_at": NOW.replace(tzinfo=None)},
        {"step_up_at": NOW + timedelta(seconds=1)},
        {"step_up_at": NOW - timedelta(minutes=5)},
    ],
)
def test_invalid_grant_rejected(change):
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_access_denied"):
        check(replace(GRANT, **change))


@pytest.mark.parametrize(
    "change",
    [
        {"grant": None},
        {"scope": replace(SCOPE, participant_id="other")},
        {"evidence": UUID(int=4)},
        {"now": NOW.replace(tzinfo=None)},
    ],
)
def test_invalid_read_request_rejected(change):
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_access_denied"):
        check(**change)
