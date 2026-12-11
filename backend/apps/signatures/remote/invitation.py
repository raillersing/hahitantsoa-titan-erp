"""TS-024 invitation binding. No link alone grants access or signs a document.

CurrentAccess must be produced by an independently authenticated server-side
identity/consent/authorization resolver, not decoded from an HTTP request.
The caller must serialize redemption, revalidate request state and create the
capture session in the same transaction as recording consumption.
"""

import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

MAX_LIFETIME_SECONDS = 24 * 60 * 60
_HEX = re.compile(r"[0-9a-f]{64}")
_REF = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ERROR = "remote_invitation_unavailable"


class InvitationError(ValueError):
    pass


def _uuid(value):
    return isinstance(value, UUID) and bool(value.int)


def _digest(value):
    return isinstance(value, str) and bool(_HEX.fullmatch(value))


def _utc(value):
    try:
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise ValueError
        return value.astimezone(UTC)
    except OverflowError, TypeError, ValueError:
        raise InvitationError(_ERROR) from None


@dataclass(frozen=True, slots=True)
class InvitationScope:
    invitation_id: UUID
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    participant_id: UUID
    document_sha256: str
    policy_sha256: str
    consent_sha256: str
    recipient_ref: str = field(repr=False)

    def __post_init__(self):
        if (
            not all(
                _uuid(v)
                for v in (
                    self.invitation_id,
                    self.tenant_id,
                    self.request_id,
                    self.revision_id,
                    self.participant_id,
                )
            )
            or not all(
                _digest(v) for v in (self.document_sha256, self.policy_sha256, self.consent_sha256)
            )
            or not isinstance(self.recipient_ref, str)
            or not _REF.fullmatch(self.recipient_ref)
        ):
            raise InvitationError(_ERROR)


@dataclass(frozen=True, slots=True)
class Invitation:
    scope: InvitationScope
    token_sha256: str = field(repr=False)
    issued_at: datetime
    expires_at: datetime
    state: str = "issued"
    closed_at: datetime | None = None
    session_id: UUID | None = None

    def __post_init__(self):
        if type(self.scope) is not InvitationScope or not _digest(self.token_sha256):
            raise InvitationError(_ERROR)
        issued, expires = _utc(self.issued_at), _utc(self.expires_at)
        object.__setattr__(self, "issued_at", issued)
        object.__setattr__(self, "expires_at", expires)
        if not timedelta(0) < expires - issued <= timedelta(seconds=MAX_LIFETIME_SECONDS):
            raise InvitationError(_ERROR)
        if self.state == "issued":
            if self.closed_at is not None or self.session_id is not None:
                raise InvitationError(_ERROR)
        elif self.state in ("redeemed", "revoked", "expired"):
            closed = _utc(self.closed_at)
            object.__setattr__(self, "closed_at", closed)
            if closed < issued:
                raise InvitationError(_ERROR)
            if self.state == "redeemed":
                if closed >= expires or not _uuid(self.session_id):
                    raise InvitationError(_ERROR)
            elif self.session_id is not None or ((self.state == "expired") != (closed >= expires)):
                raise InvitationError(_ERROR)
        else:
            raise InvitationError(_ERROR)


@dataclass(frozen=True, slots=True)
class IssuedInvitation:
    invitation: Invitation
    token: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class CurrentAccess:
    """Trusted current resolution under Core locks; not a client assertion."""

    scope: InvitationScope
    authenticated_recipient_ref: str = field(repr=False)
    identity_verified: bool
    remote_authorized: bool
    participant_eligible: bool
    consent_accepted: bool
    accepted_consent_sha256: str
    request_expires_at: datetime


def _token_digest(scope, issued_at, expires_at, token):
    return hashlib.sha256(
        json.dumps(
            [
                "titansign-remote-invitation-v1",
                str(scope.invitation_id),
                str(scope.tenant_id),
                str(scope.request_id),
                str(scope.revision_id),
                str(scope.participant_id),
                scope.document_sha256,
                scope.policy_sha256,
                scope.consent_sha256,
                scope.recipient_ref,
                _utc(issued_at).isoformat(timespec="microseconds"),
                _utc(expires_at).isoformat(timespec="microseconds"),
                token,
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("ascii")
    ).hexdigest()


def issue_invitation(scope, *, now, request_expires_at, lifetime_seconds=MAX_LIFETIME_SECONDS):
    """Caller authorizes the recipient and locks the current request before issuance."""
    if (
        type(scope) is not InvitationScope
        or type(lifetime_seconds) is not int
        or not 0 < lifetime_seconds <= MAX_LIFETIME_SECONDS
    ):
        raise InvitationError(_ERROR)
    issued, deadline = _utc(now), _utc(request_expires_at)
    if deadline <= issued:
        raise InvitationError(_ERROR)
    # Avoid overflow when the current request expires sooner than the desired TTL.
    expires = issued + min(deadline - issued, timedelta(seconds=lifetime_seconds))
    token = secrets.token_hex(32)
    return IssuedInvitation(
        Invitation(scope, _token_digest(scope, issued, expires, token), issued, expires), token
    )


def require_invitation_token(invitation, *, token, now):
    """Reject invalid, expired or terminal links before expensive identity checks."""
    if type(invitation) is not Invitation or invitation.state != "issued" or not _digest(token):
        raise InvitationError(_ERROR)
    instant = _utc(now)
    if not invitation.issued_at <= instant < invitation.expires_at:
        raise InvitationError(_ERROR)
    expected = _token_digest(invitation.scope, invitation.issued_at, invitation.expires_at, token)
    if not secrets.compare_digest(expected, invitation.token_sha256):
        raise InvitationError(_ERROR)
    return instant


def require_redeemable(invitation, *, token, access, now):
    """Check token, current authorization, verified identity and exact consent."""
    instant = require_invitation_token(invitation, token=token, now=now)
    if (
        type(access) is not CurrentAccess
        or type(access.scope) is not InvitationScope
        or instant >= _utc(access.request_expires_at)
        or access.scope != invitation.scope
        or access.authenticated_recipient_ref != invitation.scope.recipient_ref
        or access.accepted_consent_sha256 != invitation.scope.consent_sha256
        or any(
            flag is not True
            for flag in (
                access.identity_verified,
                access.remote_authorized,
                access.participant_eligible,
                access.consent_accepted,
            )
        )
    ):
        raise InvitationError(_ERROR)
    return instant


def redeem_invitation(invitation, *, token, access, now, session_id):
    """Return the terminal state for a capture session, never a signature receipt."""
    instant = require_redeemable(invitation, token=token, access=access, now=now)
    if not _uuid(session_id):
        raise InvitationError(_ERROR)
    return replace(invitation, state="redeemed", closed_at=instant, session_id=session_id)


def close_invitation(invitation, *, now):
    """Authorized server-side revocation or expiry. Never cancel signed evidence."""
    if type(invitation) is not Invitation or invitation.state != "issued":
        raise InvitationError(_ERROR)
    instant = _utc(now)
    if instant < _utc(invitation.issued_at):
        raise InvitationError(_ERROR)
    state = "expired" if instant >= _utc(invitation.expires_at) else "revoked"
    return replace(invitation, state=state, closed_at=instant)
