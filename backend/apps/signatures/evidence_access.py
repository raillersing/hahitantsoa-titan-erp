"""Draft server-side evidence access policy; no authentication or grant issuance.

Facts must be resolved afresh from trusted identity, authorization and MFA state.
Never deserialize these facts from a client or treat them as bearer credentials.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from apps.signatures.challenge import ChallengeScope
from apps.signatures.lifecycle import SignatureLifecycleError

_ERROR = "signature_evidence_access_denied"
MAX_AUTH_AGE = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class EvidenceReadGrant:
    user_id: int
    tenant_id: UUID
    scope: ChallengeScope
    evidence_id: UUID
    user_active: bool
    membership_active: bool
    tenant_active: bool
    read_allowed: bool
    object_allowed: bool
    step_up_verified: bool
    step_up_at: datetime


def require_evidence_read(
    *,
    grant: EvidenceReadGrant,
    scope: ChallengeScope,
    evidence_id: UUID,
    now: datetime,
) -> None:
    """Deny by default; enforce explicit permission, exact object and fresh MFA.

    Five minutes is a proposed test profile, not an approved production policy.
    Export, break-glass, external signers and audit are separate future controls.
    """
    if not isinstance(grant, EvidenceReadGrant) or not isinstance(scope, ChallengeScope):
        raise SignatureLifecycleError(_ERROR)
    if (
        type(grant.user_id) is not int
        or grant.user_id <= 0
        or not isinstance(grant.tenant_id, UUID)
        or not grant.tenant_id.int
        or str(grant.tenant_id) != scope.tenant_id
        or grant.scope != scope
        or not isinstance(evidence_id, UUID)
        or not evidence_id.int
        or grant.evidence_id != evidence_id
    ):
        raise SignatureLifecycleError(_ERROR)
    checks = (
        grant.user_active,
        grant.membership_active,
        grant.tenant_active,
        grant.read_allowed,
        grant.object_allowed,
        grant.step_up_verified,
    )
    if any(value is not True for value in checks):
        raise SignatureLifecycleError(_ERROR)
    if not isinstance(now, datetime) or not isinstance(grant.step_up_at, datetime):
        raise SignatureLifecycleError(_ERROR)
    if now.utcoffset() is None or grant.step_up_at.utcoffset() is None:
        raise SignatureLifecycleError(_ERROR)
    age = now - grant.step_up_at
    if not timedelta(0) <= age < MAX_AUTH_AGE:
        raise SignatureLifecycleError(_ERROR)
