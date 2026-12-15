from datetime import UTC, datetime, timedelta, timezone
from itertools import product
from zoneinfo import ZoneInfo

import pytest

from apps.signatures.lifecycle import (
    RequestState,
    SessionState,
    SignatureLifecycleError,
    require_request_transition,
    require_session_transition,
)

NOW = datetime(2026, 12, 4, 6, 0, tzinfo=UTC)
DEADLINE = NOW + timedelta(minutes=5)

REQUEST_EDGES = {
    "draft": {"ready", "cancelled"},
    "ready": {"in_progress", "cancelled", "expired"},
    "in_progress": {
        "partially_signed",
        "finalizing",
        "declined",
        "cancelled",
        "expired",
        "failed",
    },
    "partially_signed": {"finalizing", "declined", "cancelled", "expired", "failed"},
    "finalizing": {"completed"},
}
LIVE_SESSION_EDGES = {
    "created": {"active", "cancelled", "failed"},
    "active": {"consumed", "cancelled", "failed"},
}


@pytest.mark.parametrize("current,target", tuple(product(RequestState, repeat=2)))
def test_request_transition_matrix(current, target):
    if target.value in REQUEST_EDGES.get(current.value, set()):
        assert require_request_transition(current, target) is target
    else:
        with pytest.raises(SignatureLifecycleError, match="signature_request_transition_invalid"):
            require_request_transition(current, target)


@pytest.mark.parametrize("current,target", tuple(product(SessionState, repeat=2)))
def test_live_session_transition_matrix(current, target):
    if target.value in LIVE_SESSION_EDGES.get(current.value, set()):
        actual = require_session_transition(current, target, now=NOW, expires_at=DEADLINE)
        assert actual is target
    else:
        with pytest.raises(SignatureLifecycleError):
            require_session_transition(current, target, now=NOW, expires_at=DEADLINE)


@pytest.mark.parametrize("current", [SessionState.CREATED, SessionState.ACTIVE])
@pytest.mark.parametrize("offset", [timedelta(0), timedelta(microseconds=1)])
def test_expired_session_can_only_transition_to_expired(current, offset):
    now = DEADLINE + offset
    for target in SessionState:
        if target is SessionState.EXPIRED:
            actual = require_session_transition(current, target, now=now, expires_at=DEADLINE)
            assert actual is target
        else:
            with pytest.raises(SignatureLifecycleError):
                require_session_transition(current, target, now=now, expires_at=DEADLINE)


def test_consume_just_before_deadline():
    actual = require_session_transition(
        SessionState.ACTIVE,
        SessionState.CONSUMED,
        now=DEADLINE - timedelta(microseconds=1),
        expires_at=DEADLINE,
    )
    assert actual is SessionState.CONSUMED


def test_consume_at_deadline_is_rejected():
    with pytest.raises(SignatureLifecycleError, match="signature_session_expired"):
        require_session_transition(
            SessionState.ACTIVE, SessionState.CONSUMED, now=DEADLINE, expires_at=DEADLINE
        )


def test_consumed_session_cannot_be_replayed():
    with pytest.raises(SignatureLifecycleError, match="signature_session_already_consumed"):
        require_session_transition(
            SessionState.CONSUMED, SessionState.CONSUMED, now=NOW, expires_at=DEADLINE
        )


@pytest.mark.parametrize("naive_now", [True, False])
def test_naive_clock_is_rejected(naive_now):
    now = NOW.replace(tzinfo=None) if naive_now else NOW
    deadline = DEADLINE if naive_now else DEADLINE.replace(tzinfo=None)
    with pytest.raises(SignatureLifecycleError, match="signature_session_clock_invalid"):
        require_session_transition(
            SessionState.CREATED, SessionState.ACTIVE, now=now, expires_at=deadline
        )


def test_raw_request_state_is_rejected():
    with pytest.raises(SignatureLifecycleError, match="signature_request_transition_invalid"):
        require_request_transition("draft", RequestState.READY)


def test_raw_session_state_is_rejected():
    with pytest.raises(SignatureLifecycleError, match="signature_session_transition_invalid"):
        require_session_transition("active", SessionState.CONSUMED, now=NOW, expires_at=DEADLINE)


def test_later_instant_during_fall_back_cannot_consume():
    zone = ZoneInfo("Europe/Paris")
    now = datetime(2026, 10, 25, 2, 15, tzinfo=zone, fold=1)
    deadline = datetime(2026, 10, 25, 2, 45, tzinfo=zone, fold=0)
    with pytest.raises(SignatureLifecycleError, match="signature_session_expired"):
        require_session_transition(
            SessionState.ACTIVE, SessionState.CONSUMED, now=now, expires_at=deadline
        )


def test_earlier_instant_during_fall_back_can_consume():
    zone = ZoneInfo("Europe/Paris")
    now = datetime(2026, 10, 25, 2, 45, tzinfo=zone, fold=0)
    deadline = datetime(2026, 10, 25, 2, 15, tzinfo=zone, fold=1)
    assert (
        require_session_transition(
            SessionState.ACTIVE, SessionState.CONSUMED, now=now, expires_at=deadline
        )
        is SessionState.CONSUMED
    )


def test_same_wall_clock_first_fold_is_before_second_fold():
    zone = ZoneInfo("Europe/Paris")
    now = datetime(2026, 10, 25, 2, 30, tzinfo=zone, fold=0)
    deadline = now.replace(fold=1)
    assert (
        require_session_transition(
            SessionState.ACTIVE, SessionState.CONSUMED, now=now, expires_at=deadline
        )
        is SessionState.CONSUMED
    )


def test_same_instant_in_different_zones_is_expired():
    now = datetime(2026, 12, 4, 6, tzinfo=UTC)
    deadline = now.astimezone(timezone(timedelta(hours=3)))
    with pytest.raises(SignatureLifecycleError, match="signature_session_expired"):
        require_session_transition(
            SessionState.ACTIVE, SessionState.CONSUMED, now=now, expires_at=deadline
        )
