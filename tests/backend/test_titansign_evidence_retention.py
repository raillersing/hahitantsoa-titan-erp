from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from apps.signatures.evidence_retention import RetentionDecision, RetentionPolicy, assess_retention


def test_retention_is_fail_closed_and_expiry_only_opens_review():
    now = datetime(2030, 1, 1, tzinfo=UTC)
    tenant = uuid4()
    policy = RetentionPolicy(tenant, "synthetic", "test-v1", now)
    facts = {"tenant_id": tenant, "category": "synthetic", "now": now}

    assert (
        assess_retention(**facts, policy=policy, legal_hold_active=False)
        == RetentionDecision.REVIEW_ELIGIBLE
    )
    assert (
        assess_retention(**facts, policy=policy, legal_hold_active=True)
        == RetentionDecision.LEGAL_HOLD
    )
    assert (
        assess_retention(**facts, policy=policy, legal_hold_active=None) == RetentionDecision.RETAIN
    )
    for candidate in (
        None,
        replace(policy, tenant_id=uuid4()),
        replace(policy, version=""),
        replace(policy, category="different"),
        replace(policy, retain_until=now + timedelta(seconds=1)),
        replace(policy, retain_until=now.replace(tzinfo=None)),
    ):
        assert (
            assess_retention(**facts, policy=candidate, legal_hold_active=False)
            == RetentionDecision.RETAIN
        )
