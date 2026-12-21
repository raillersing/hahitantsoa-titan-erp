"""Server-only binding of post-OTP grant to exact durable challenge and invitation."""

from django.db import connections
from django.utils import timezone

from apps.signatures.remote.invitation import InvitationError
from apps.signatures.remote.otp import _table
from apps.signatures.remote.session_grant import require_grant


def require_session(*, schema, inv, otp_id, remote_session, key, using, final=False):
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise InvitationError("remote_invitation_unavailable")
    with db.cursor() as cur:
        cur.execute(
            f"SELECT verified_at, expires_at, consumed_at FROM {_table(schema)} "
            "WHERE tenant_id = %s AND invitation_id = %s AND otp_id = %s FOR UPDATE",
            [inv.scope.tenant_id, inv.scope.invitation_id, otp_id],
        )
        row = cur.fetchone()
    if row is None or row[0] is None:
        raise InvitationError("remote_invitation_unavailable")
    if final and (
        inv.state != "redeemed" or inv.closed_at is None or row[2] is None or row[2] > inv.closed_at
    ):
        raise InvitationError("remote_invitation_unavailable")
    require_grant(
        remote_session=remote_session,
        key=key,
        tenant_id=inv.scope.tenant_id,
        invitation_id=inv.scope.invitation_id,
        otp_id=otp_id,
        token_digest=inv.token_sha256,
        verified_at=row[0],
        otp_expires_at=row[1],
        consumed_at=row[2],
        now=timezone.now(),
        final=final,
    )
