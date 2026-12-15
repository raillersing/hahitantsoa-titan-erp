"""Provisional TS-007 completion preconditions, not a write or an authorization.

A future service must obtain all facts from trusted, locked database rows,
verify access, consent, policy and evidence, then consume and persist in one
transaction. Only the presented token comes from an untrusted caller.
"""

from datetime import datetime

from apps.signatures.challenge import ChallengeScope, verify_challenge
from apps.signatures.lifecycle import (
    RequestState,
    SessionState,
    SignatureLifecycleError,
    require_session_transition,
)


def require_completion_preconditions(
    *,
    scope: ChallengeScope,
    token: str,
    stored_digest: str,
    request_state: RequestState,
    session_state: SessionState,
    participant_already_signed: bool,
    now: datetime,
    expires_at: datetime,
) -> None:
    """Reject invalid completion attempts without changing any state."""
    if not verify_challenge(scope, token, stored_digest):
        raise SignatureLifecycleError("signature_challenge_invalid")
    if not isinstance(request_state, RequestState) or request_state not in (
        RequestState.IN_PROGRESS,
        RequestState.PARTIALLY_SIGNED,
    ):
        raise SignatureLifecycleError("signature_request_transition_invalid")
    require_session_transition(session_state, SessionState.CONSUMED, now=now, expires_at=expires_at)
    if participant_already_signed is not False:
        raise SignatureLifecycleError("signature_participant_already_signed")
