from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from apps.signatures.challenge import ChallengeScope, issue_challenge
from apps.signatures.completion import require_completion_preconditions
from apps.signatures.lifecycle import RequestState, SessionState, SignatureLifecycleError

SCOPE = ChallengeScope(UUID(int=1), "ergon", "r1", "v1", "p1", "web", "a" * 64, "b" * 64)
NOW = datetime(2026, 12, 5, 8, tzinfo=UTC)


@pytest.fixture
def facts():
    token, digest = issue_challenge(SCOPE)
    return {
        "scope": SCOPE,
        "token": token,
        "stored_digest": digest,
        "request_state": RequestState.IN_PROGRESS,
        "session_state": SessionState.ACTIVE,
        "participant_already_signed": False,
        "now": NOW,
        "expires_at": NOW + timedelta(minutes=1),
    }


@pytest.mark.parametrize("state", list(RequestState))
def test_request_states(facts, state):
    facts["request_state"] = state
    if state in (RequestState.IN_PROGRESS, RequestState.PARTIALLY_SIGNED):
        assert require_completion_preconditions(**facts) is None
    else:
        with pytest.raises(SignatureLifecycleError, match="signature_request_transition_invalid"):
            require_completion_preconditions(**facts)


@pytest.mark.parametrize("state", list(SessionState))
def test_session_states(facts, state):
    facts["session_state"] = state
    if state is SessionState.ACTIVE:
        assert require_completion_preconditions(**facts) is None
    else:
        with pytest.raises(SignatureLifecycleError):
            require_completion_preconditions(**facts)


@pytest.mark.parametrize("value", [True, None, 0, "false"])
def test_participant_must_be_known_unsigned(facts, value):
    facts["participant_already_signed"] = value
    with pytest.raises(SignatureLifecycleError, match="signature_participant_already_signed"):
        require_completion_preconditions(**facts)


@pytest.mark.parametrize("offset", [timedelta(0), timedelta(microseconds=-1)])
def test_expired_session(facts, offset):
    facts["expires_at"] = NOW + offset
    with pytest.raises(SignatureLifecycleError, match="signature_session_expired"):
        require_completion_preconditions(**facts)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", "other"),
        ("request_id", "r2"),
        ("revision_id", "v2"),
        ("participant_id", "p2"),
        ("document_sha256", "c" * 64),
        ("session_id", UUID(int=2)),
        ("provider", "native"),
        ("capabilities_sha256", "d" * 64),
    ],
)
def test_changed_scope_rejected(facts, field, value):
    facts["scope"] = replace(SCOPE, **{field: value})
    with pytest.raises(SignatureLifecycleError, match="signature_challenge_invalid"):
        require_completion_preconditions(**facts)


@pytest.mark.parametrize("field", ["request_state", "session_state"])
def test_raw_states_rejected(facts, field):
    facts[field] = facts[field].value
    with pytest.raises(SignatureLifecycleError, match="transition_invalid"):
        require_completion_preconditions(**facts)


def test_wrong_token_rejected(facts):
    facts["token"] = "invalid"
    with pytest.raises(SignatureLifecycleError, match="signature_challenge_invalid"):
        require_completion_preconditions(**facts)
