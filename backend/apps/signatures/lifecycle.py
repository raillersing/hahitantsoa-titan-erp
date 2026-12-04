"""Provisional lifecycle rules for TitanSign Core (TS-007).

Pure domain transitions only. State, clock and prerequisites must come from
trusted server services. Persistence, authorization, evidence verification and
atomic compare-and-set are mandatory before exposing these rules to callers.
"""

from datetime import UTC, datetime
from enum import StrEnum


class SignatureLifecycleError(ValueError):
    """A proposed lifecycle transition is not admissible."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class RequestState(StrEnum):
    DRAFT = "draft"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    PARTIALLY_SIGNED = "partially_signed"
    FINALIZING = "finalizing"
    COMPLETED = "completed"
    DECLINED = "declined"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    FAILED = "failed"


class SessionState(StrEnum):
    CREATED = "created"
    ACTIVE = "active"
    CONSUMED = "consumed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    FAILED = "failed"


_REQUEST_TRANSITIONS = {
    RequestState.DRAFT: frozenset({RequestState.READY, RequestState.CANCELLED}),
    RequestState.READY: frozenset(
        {RequestState.IN_PROGRESS, RequestState.CANCELLED, RequestState.EXPIRED}
    ),
    RequestState.IN_PROGRESS: frozenset(
        {
            RequestState.PARTIALLY_SIGNED,
            RequestState.FINALIZING,
            RequestState.DECLINED,
            RequestState.CANCELLED,
            RequestState.EXPIRED,
            RequestState.FAILED,
        }
    ),
    RequestState.PARTIALLY_SIGNED: frozenset(
        {
            RequestState.FINALIZING,
            RequestState.DECLINED,
            RequestState.CANCELLED,
            RequestState.EXPIRED,
            RequestState.FAILED,
        }
    ),
    RequestState.FINALIZING: frozenset({RequestState.COMPLETED}),
}
_SESSION_TRANSITIONS = {
    SessionState.CREATED: frozenset(
        {SessionState.ACTIVE, SessionState.CANCELLED, SessionState.EXPIRED, SessionState.FAILED}
    ),
    SessionState.ACTIVE: frozenset(
        {SessionState.CONSUMED, SessionState.CANCELLED, SessionState.EXPIRED, SessionState.FAILED}
    ),
}


def require_request_transition(current: RequestState, target: RequestState) -> RequestState:
    """Validate structural edges only; never infer satisfaction of a policy."""
    if not isinstance(current, RequestState) or not isinstance(target, RequestState):
        raise SignatureLifecycleError("signature_request_transition_invalid")
    if target not in _REQUEST_TRANSITIONS.get(current, frozenset()):
        raise SignatureLifecycleError("signature_request_transition_invalid")
    return target


def require_session_transition(
    current: SessionState, target: SessionState, *, now: datetime, expires_at: datetime
) -> SessionState:
    """Validate a session edge and its exclusive server-side expiry boundary."""
    if not isinstance(current, SessionState) or not isinstance(target, SessionState):
        raise SignatureLifecycleError("signature_session_transition_invalid")
    if (
        not isinstance(now, datetime)
        or not isinstance(expires_at, datetime)
        or now.utcoffset() is None
        or expires_at.utcoffset() is None
    ):
        raise SignatureLifecycleError("signature_session_clock_invalid")

    if current == SessionState.CONSUMED:
        raise SignatureLifecycleError("signature_session_already_consumed")
    if current == SessionState.EXPIRED:
        raise SignatureLifecycleError("signature_session_expired")
    if target not in _SESSION_TRANSITIONS.get(current, frozenset()):
        raise SignatureLifecycleError("signature_session_transition_invalid")

    # Compare absolute instants, including repeated local times during DST changes.
    try:
        expired = now.astimezone(UTC) >= expires_at.astimezone(UTC)
    except (OverflowError, ValueError) as exc:
        raise SignatureLifecycleError("signature_session_clock_invalid") from exc

    if expired and target != SessionState.EXPIRED:
        raise SignatureLifecycleError("signature_session_expired")
    if not expired and target == SessionState.EXPIRED:
        raise SignatureLifecycleError("signature_session_not_expired")
    return target
