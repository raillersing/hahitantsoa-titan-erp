from dataclasses import replace
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from apps.signatures.remote.invitation import (
    InvitationError,
    InvitationScope,
    close_invitation,
    issue_invitation,
)
from apps.signatures.remote.notification import NotificationRecipient, prepare_invitation_message

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)


@pytest.fixture
def args():
    scope = InvitationScope(
        *(uuid4() for _ in range(5)), "a" * 64, "b" * 64, "c" * 64, "recipient-1"
    )
    issued = issue_invitation(scope, now=NOW, request_expires_at=NOW + timedelta(hours=1))
    return dict(
        issued=issued,
        current=issued.invitation,
        recipient=NotificationRecipient(scope, "customer+erp@example.test", True, True),
        public_origin="https://erp.example.test",
        now=NOW,
    )


def test_secret_fragment_and_private_representation(args):
    message = prepare_invitation_message(**args)
    url = next(
        line.split(": ", 1)[1] for line in message.body.splitlines() if line.startswith("Ouvrir")
    )
    parsed = urlsplit(url)
    assert parsed.scheme == "https" and parsed.hostname == "erp.example.test"
    assert parsed.query == "" and parsed.fragment == "token=" + args["issued"].token
    assert args["issued"].token not in parsed.path
    assert str(args["current"].scope.invitation_id) in parsed.path
    assert args["issued"].token not in repr(message)
    assert message.recipient not in repr(message)
    assert args["current"].scope.recipient_ref not in message.body
    assert args["current"].scope.document_sha256 not in message.body


@pytest.mark.parametrize(
    "origin",
    [
        "http://erp.example.test",
        "https://erp.example.test/",
        "https://erp.example.test:443",
        "https://erp.example.test@evil.test",
        "https://erp.example.test?x=1",
        "https://erp.example.test#x",
        "https://localhost",
        "https://127.0.0.1",
        "https://erp..test",
        "https://erp.example.test\r\n",
        "https://erp.example.test\\evil.test",
        "https://Érp.example.test",
        None,
    ],
)
def test_reject_noncanonical_origin(args, origin):
    with pytest.raises(InvitationError):
        prepare_invitation_message(**(args | {"public_origin": origin}))


@pytest.mark.parametrize(
    "mailbox",
    [
        "a@example.test\r\nBcc: attacker@example.test",
        "a@example.test,b@example.test",
        "Name <a@example.test>",
        "a..b@example.test",
        "a@localhost",
        "a@127.0.0.1",
        "a@evil.test ",
        "a@evil.test\n",
        "é@evil.test",
        None,
    ],
)
def test_invalid_destination(args, mailbox):
    args["recipient"] = replace(args["recipient"], mailbox=mailbox)
    with pytest.raises(InvitationError):
        prepare_invitation_message(**args)


@pytest.mark.parametrize(
    "field,value",
    [
        ("delivery_authorized", False),
        ("mailbox_verified", False),
        ("mailbox_verified", 1),
        ("delivery_authorized", "true"),
    ],
)
def test_require_authorized_destination(args, field, value):
    args["recipient"] = replace(args["recipient"], **{field: value})
    with pytest.raises(InvitationError):
        prepare_invitation_message(**args)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", uuid4()),
        ("request_id", uuid4()),
        ("invitation_id", uuid4()),
        ("recipient_ref", "recipient-2"),
        ("document_sha256", "d" * 64),
    ],
)
def test_recipient_scope_substitution(args, field, value):
    args["recipient"] = replace(
        args["recipient"], scope=replace(args["recipient"].scope, **{field: value})
    )
    with pytest.raises(InvitationError):
        prepare_invitation_message(**args)


@pytest.mark.parametrize("state", ["expired", "revoked", "wrong_token", "clock_before_issue"])
def test_cannot_notify_inactive_or_wrong_invitation(args, state):
    if state == "expired":
        args["now"] = args["current"].expires_at
    elif state == "revoked":
        args["current"] = close_invitation(args["current"], now=NOW)
    elif state == "wrong_token":
        args["issued"] = replace(args["issued"], token="f" * 64)
    else:
        args["now"] = NOW - timedelta(seconds=1)
    with pytest.raises(InvitationError):
        prepare_invitation_message(**args)
