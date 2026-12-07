from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from apps.signatures.evidence_retention import RetentionDecision, RetentionPolicy, assess_retention


@pytest.mark.parametrize(
    "now_fold,now_minute,deadline_fold,deadline_minute,expected",
    [
        (0, 45, 1, 15, RetentionDecision.RETAIN),
        (1, 15, 0, 45, RetentionDecision.REVIEW_ELIGIBLE),
        (0, 15, 1, 15, RetentionDecision.RETAIN),
        (1, 15, 1, 15, RetentionDecision.REVIEW_ELIGIBLE),
    ],
)
def test_repeated_local_hour(now_fold, now_minute, deadline_fold, deadline_minute, expected):
    zone = ZoneInfo("Europe/Paris")
    now = datetime(2026, 10, 25, 2, now_minute, tzinfo=zone, fold=now_fold)
    deadline = datetime(2026, 10, 25, 2, deadline_minute, tzinfo=zone, fold=deadline_fold)
    tenant = UUID(int=1)
    assert (
        assess_retention(
            tenant_id=tenant,
            category="synthetic",
            policy=RetentionPolicy(tenant, "synthetic", "v1", deadline),
            legal_hold_active=False,
            now=now,
        )
        == expected
    )


def test_unrepresentable_utc_date_retains_evidence():
    tenant = UUID(int=1)
    deadline = datetime.min.replace(tzinfo=timezone(timedelta(hours=1)))
    assert (
        assess_retention(
            tenant_id=tenant,
            category="synthetic",
            policy=RetentionPolicy(tenant, "synthetic", "v1", deadline),
            legal_hold_active=False,
            now=datetime(2026, 1, 1, tzinfo=UTC),
        )
        == RetentionDecision.RETAIN
    )
