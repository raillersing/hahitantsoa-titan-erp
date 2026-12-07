"""Conservative draft retention decisions for trusted, resolved policy facts."""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID


class RetentionDecision(StrEnum):
    RETAIN = "retain"
    LEGAL_HOLD = "legal_hold"
    REVIEW_ELIGIBLE = "review_eligible"


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    tenant_id: UUID
    category: str
    version: str
    retain_until: datetime


def assess_retention(
    *,
    tenant_id: UUID,
    category: str,
    policy: RetentionPolicy | None,
    legal_hold_active: bool | None,
    now: datetime,
) -> RetentionDecision:
    """Return review eligibility only. Resolve holds and policy again before any action."""
    if legal_hold_active is True:
        return RetentionDecision.LEGAL_HOLD
    if (
        legal_hold_active is not False
        or not isinstance(policy, RetentionPolicy)
        or not isinstance(tenant_id, UUID)
        or not tenant_id.int
        or policy.tenant_id != tenant_id
        or not isinstance(category, str)
        or not category.strip()
        or policy.category != category
        or not isinstance(policy.version, str)
        or not policy.version.strip()
        or not isinstance(policy.retain_until, datetime)
        or not isinstance(now, datetime)
    ):
        return RetentionDecision.RETAIN
    try:
        if now.utcoffset() is None or policy.retain_until.utcoffset() is None:
            return RetentionDecision.RETAIN
        if now.astimezone(UTC) < policy.retain_until.astimezone(UTC):
            return RetentionDecision.RETAIN
    except (OverflowError, ValueError):
        return RetentionDecision.RETAIN
    return RetentionDecision.REVIEW_ELIGIBLE
