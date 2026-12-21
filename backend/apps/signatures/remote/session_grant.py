"""Post-OTP bearer bound to invitation, verified challenge and its original time.
No persistence or identity claim. The caller must recheck the durable OTP row.
"""

import hashlib
import hmac
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from apps.signatures.remote.invitation import InvitationError

_ERROR = "remote_invitation_unavailable"
_HEX = re.compile(r"[0-9a-f]{64}")
MAX_AGE = timedelta(minutes=25)


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise InvitationError(_ERROR)
    return value.astimezone(UTC)


def _payload(*, tenant_id, invitation_id, otp_id, token_digest, verified_at):
    if any(type(x) is not UUID or not x.int for x in (tenant_id, invitation_id, otp_id)):
        raise InvitationError(_ERROR)
    if type(token_digest) is not str or not _HEX.fullmatch(token_digest):
        raise InvitationError(_ERROR)
    stamp = _utc(verified_at).isoformat(timespec="microseconds")
    return (
        b"titansign-remote-session-v1\x00"
        + tenant_id.bytes
        + invitation_id.bytes
        + otp_id.bytes
        + bytes.fromhex(token_digest)
        + stamp.encode("ascii")
    )


def mint_grant(*, key, tenant_id, invitation_id, otp_id, token_digest, verified_at):
    if type(key) is not bytes or not 32 <= len(key) <= 64:
        raise InvitationError(_ERROR)
    return hmac.new(
        key,
        _payload(
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            otp_id=otp_id,
            token_digest=token_digest,
            verified_at=verified_at,
        ),
        hashlib.sha256,
    ).hexdigest()


def require_grant(
    *,
    remote_session,
    key,
    tenant_id,
    invitation_id,
    otp_id,
    token_digest,
    verified_at,
    otp_expires_at,
    consumed_at,
    now,
    final=False,
):
    if type(remote_session) is not str or not _HEX.fullmatch(remote_session):
        raise InvitationError(_ERROR)
    instant, verified, expires = _utc(now), _utc(verified_at), _utc(otp_expires_at)
    if not verified <= instant < verified + MAX_AGE or not verified < expires:
        raise InvitationError(_ERROR)
    if final:
        if (
            consumed_at is None
            or not verified <= _utc(consumed_at) < expires
            or _utc(consumed_at) > instant
        ):
            raise InvitationError(_ERROR)
    elif consumed_at is not None or instant >= expires:
        raise InvitationError(_ERROR)
    expected = mint_grant(
        key=key,
        tenant_id=tenant_id,
        invitation_id=invitation_id,
        otp_id=otp_id,
        token_digest=token_digest,
        verified_at=verified_at,
    )
    if not hmac.compare_digest(remote_session, expected):
        raise InvitationError(_ERROR)
