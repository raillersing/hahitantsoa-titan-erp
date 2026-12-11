"""Pure TS-024 state and simulated persistence contract tests."""

import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from apps.signatures.remote import invitation_store as store
from apps.signatures.remote.invitation import (
    CurrentAccess,
    InvitationError,
    InvitationScope,
    close_invitation,
    issue_invitation,
    redeem_invitation,
    require_redeemable,
)

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)
DEADLINE = NOW + timedelta(hours=2)


@pytest.fixture
def fixture():
    scope = InvitationScope(uuid4(), uuid4(), uuid4(), uuid4(), uuid4(),
                            "a" * 64, "b" * 64, "c" * 64, "customer-123")
    issued = issue_invitation(scope, now=NOW, request_expires_at=DEADLINE)
    access = CurrentAccess(scope, "customer-123", True, True, True, True,
                           scope.consent_sha256, DEADLINE)
    return issued, access


def redeem(issued, access, **options):
    args = dict(token=issued.token, access=access, now=NOW, session_id=uuid4())
    args.update(options)
    return redeem_invitation(issued.invitation, **args)


def test_issue_and_redeem(fixture):
    issued, access = fixture
    assert issued.invitation.expires_at == DEADLINE
    assert len(issued.token) == 64 and issued.token != issued.invitation.token_sha256
    assert issued.token not in repr(issued)
    assert issued.invitation.token_sha256 not in repr(issued)
    assert access.scope.recipient_ref not in repr(issued)
    session_id = uuid4()
    record = redeem(issued, access, session_id=session_id)
    assert record.state == "redeemed" and record.session_id == session_id
    assert record.closed_at == NOW and record.scope == issued.invitation.scope
    assert issued.invitation.state == "issued"
    with pytest.raises(InvitationError):
        redeem_invitation(record, token=issued.token, access=access, now=NOW, session_id=uuid4())


@pytest.mark.parametrize("field", ["invitation_id", "tenant_id", "request_id", "revision_id",
                                  "participant_id"])
def test_identity_substitution(fixture, field):
    issued, access = fixture
    with pytest.raises(InvitationError):
        redeem(issued, replace(access, scope=replace(access.scope, **{field: uuid4()})))


@pytest.mark.parametrize("field", ["document_sha256", "policy_sha256", "consent_sha256"])
def test_digest_substitution(fixture, field):
    issued, access = fixture
    with pytest.raises(InvitationError):
        redeem(issued, replace(access, scope=replace(access.scope, **{field: "d" * 64})))


@pytest.mark.parametrize("field", ["identity_verified", "remote_authorized", "participant_eligible",
                                  "consent_accepted"])
@pytest.mark.parametrize("value", [False, None, 1, "true"])
def test_requires_independent_access_checks(fixture, field, value):
    issued, access = fixture
    with pytest.raises(InvitationError):
        redeem(issued, replace(access, **{field: value}))


@pytest.mark.parametrize("field,value", [("authenticated_recipient_ref", "customer-456"),
                                         ("accepted_consent_sha256", "d" * 64),
                                         ("request_expires_at", NOW),
                                         ("request_expires_at", NOW.replace(tzinfo=None))])
def test_wrong_recipient_consent_or_request_expiry(fixture, field, value):
    issued, access = fixture
    with pytest.raises(InvitationError):
        redeem(issued, replace(access, **{field: value}))


@pytest.mark.parametrize("token", [None, "", "f" * 63, "f" * 65, "F" * 64, "g" * 64, "0" * 64,
                                   b"0" * 64])
def test_invalid_token(fixture, token):
    issued, access = fixture
    with pytest.raises(InvitationError, match="^remote_invitation_unavailable$"):
        redeem(issued, access, token=token)


@pytest.mark.parametrize("instant", [NOW - timedelta(microseconds=1), DEADLINE,
                                     DEADLINE + timedelta(seconds=1), NOW.replace(tzinfo=None)])
def test_reject_clock_and_expiry(fixture, instant):
    issued, access = fixture
    with pytest.raises(InvitationError):
        redeem(issued, access, now=instant)


def test_timezones_and_last_microsecond(fixture):
    issued, access = fixture
    instant = (DEADLINE - timedelta(microseconds=1)).astimezone(timezone(timedelta(hours=3)))
    assert redeem(issued, access, now=instant).closed_at == DEADLINE - timedelta(microseconds=1)


@pytest.mark.parametrize("ttl", [0, -1, True, 1.5, "60", 86401, None])
def test_invalid_ttl(fixture, ttl):
    _, access = fixture
    with pytest.raises(InvitationError):
        issue_invitation(access.scope, now=NOW, request_expires_at=DEADLINE, lifetime_seconds=ttl)


@pytest.mark.parametrize("ttl", [1, 60, 3600, 86400])
def test_ttl_capped_by_request(fixture, ttl):
    _, access = fixture
    issued = issue_invitation(access.scope, now=NOW, request_expires_at=DEADLINE, lifetime_seconds=ttl)
    assert issued.invitation.expires_at == min(NOW + timedelta(seconds=ttl), DEADLINE)


@pytest.mark.parametrize("when,state", [(NOW, "revoked"), (DEADLINE, "expired"),
                                       (DEADLINE + timedelta(seconds=1), "expired")])
def test_close_and_never_reopen(fixture, when, state):
    issued, access = fixture
    closed = close_invitation(issued.invitation, now=when)
    assert closed.state == state and closed.closed_at == when
    with pytest.raises(InvitationError):
        close_invitation(closed, now=when)
    with pytest.raises(InvitationError):
        redeem_invitation(closed, token=issued.token, access=access, now=NOW, session_id=uuid4())


@pytest.mark.parametrize("session_id", [None, UUID(int=0), "session", 123])
def test_session_must_have_real_uuid(fixture, session_id):
    issued, access = fixture
    with pytest.raises(InvitationError):
        redeem(issued, access, session_id=session_id)


@pytest.mark.parametrize("field,value", [("token_sha256", "f" * 64),
                                         ("expires_at", DEADLINE + timedelta(minutes=1)),
                                         ("issued_at", NOW - timedelta(minutes=1))])
def test_stored_token_bound_to_lifetime(fixture, field, value):
    issued, access = fixture
    changed = replace(issued.invitation, **{field: value})
    with pytest.raises(InvitationError):
        require_redeemable(changed, token=issued.token, access=access, now=NOW)


@pytest.mark.parametrize("schema", [None, "", "public;drop table x", "a.b", "A", "a" * 64])
def test_schema_identifier_validation(schema):
    with pytest.raises(InvitationError):
        store.invitation_schema_statements(schema)


@pytest.fixture
def exchange(fixture, monkeypatch):
    issued, access = fixture
    events = []
    db = SimpleNamespace()
    monkeypatch.setattr(store, "_db", lambda using: db)
    record = issued.invitation
    state = {"record": record, "session": None, "rollback": False}

    @contextmanager
    def atomic(using):
        original = dict(state)
        events.append("begin")
        try:
            yield
        except BaseException:
            state.update(original)
            events.append("rollback")
            raise
        else:
            events.append("commit")

    def load(db, table, tenant_id, invitation_id, *, lock):
        events.append("lock_invitation" if lock else "read_invitation")
        assert tenant_id == record.scope.tenant_id and invitation_id == record.scope.invitation_id
        return state["record"]

    def update(db, table, previous, closed):
        events.append("consume")
        assert state["record"] == previous
        state["record"] = closed

    def resolve(scope, using):
        events.append("lock_core_and_authorize")
        assert scope == access.scope
        return access

    def create(scope, using):
        events.append("create_session")
        assert scope == access.scope
        state["session"] = uuid4()
        return state["session"]

    clock = Mock(return_value=NOW)
    transaction = SimpleNamespace(atomic=atomic, get_rollback=lambda using: state["rollback"])
    monkeypatch.setitem(sys.modules, "django", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "django.db", SimpleNamespace(transaction=transaction))
    monkeypatch.setitem(sys.modules, "django.utils", SimpleNamespace(timezone=SimpleNamespace(now=clock)))
    monkeypatch.setattr(store, "_load", load)
    monkeypatch.setattr(store, "_update", update)
    args = dict(tenant_id=record.scope.tenant_id, invitation_id=record.scope.invitation_id,
                token=issued.token, schema="ts_test", resolve_current_access=resolve,
                create_capture_session=create)
    return args, state, events, clock, access


def test_exchange_order_and_replay(exchange):
    args, state, events, _, _ = exchange
    session = store.exchange_invitation(**args)
    assert state["record"].session_id == session == state["session"]
    assert events == ["begin", "read_invitation", "lock_core_and_authorize", "lock_invitation",
                      "create_session", "consume", "commit"]
    events.clear()
    with pytest.raises(InvitationError):
        store.exchange_invitation(**args)
    assert "create_session" not in events and state["record"].session_id == session


def test_expiry_during_creation_rolls_back(exchange):
    args, state, events, clock, _ = exchange
    clock.side_effect = [NOW, NOW, DEADLINE]
    with pytest.raises(InvitationError):
        store.exchange_invitation(**args)
    assert state["record"].state == "issued" and state["session"] is None
    assert events[-1] == "rollback"


def test_failed_session_creation_rolls_back(exchange):
    args, state, events, _, _ = exchange
    factory = args["create_capture_session"]

    def fail(*a):
        factory(*a)
        raise RuntimeError("synthetic failure")

    args["create_capture_session"] = fail
    with pytest.raises(RuntimeError):
        store.exchange_invitation(**args)
    assert state["record"].state == "issued" and state["session"] is None
    assert "consume" not in events


def test_wrong_recipient_never_creates_session(exchange):
    args, state, events, _, access = exchange
    args["resolve_current_access"] = lambda *a: replace(access, authenticated_recipient_ref="wrong")
    with pytest.raises(InvitationError):
        store.exchange_invitation(**args)
    assert "create_session" not in events and state["session"] is None


def test_concurrent_revocation_rejected_before_session(exchange):
    args, state, events, _, access = exchange

    def resolve(*a):
        state["record"] = close_invitation(state["record"], now=NOW)
        return access

    args["resolve_current_access"] = resolve
    with pytest.raises(InvitationError):
        store.exchange_invitation(**args)
    assert "create_session" not in events


def test_rollback_marker_refuses_consumption(exchange):
    args, state, events, _, _ = exchange
    factory = args["create_capture_session"]

    def mark(*a):
        session = factory(*a)
        state["rollback"] = True
        return session

    args["create_capture_session"] = mark
    with pytest.raises(InvitationError):
        store.exchange_invitation(**args)
    assert state["session"] is None and "consume" not in events


@pytest.mark.parametrize("token", [None, "f" * 64, "invalid"])
def test_wrong_link_rejected_before_resolver(exchange, token):
    args, state, events, _, _ = exchange
    args["token"] = token
    with pytest.raises(InvitationError):
        store.exchange_invitation(**args)
    assert "lock_core_and_authorize" not in events
    assert state["session"] is None


def test_expiry_before_lock_prevents_identity_resolution(exchange):
    args, state, events, clock, _ = exchange
    clock.return_value = DEADLINE
    with pytest.raises(InvitationError):
        store.exchange_invitation(**args)
    assert "lock_core_and_authorize" not in events and state["session"] is None


def test_clock_moves_during_resolver(exchange):
    args, state, events, clock, _ = exchange
    clock.side_effect = [NOW, DEADLINE]
    with pytest.raises(InvitationError):
        store.exchange_invitation(**args)
    assert "create_session" not in events and state["session"] is None
