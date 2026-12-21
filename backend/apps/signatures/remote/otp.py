"""PostgreSQL-backed salted SHA-256 OTP verification for remote client signing (LOT G).

Invariants:
- Never stores plaintext OTP codes in PostgreSQL (only 16-byte random salt + salted SHA-256).
- Strictly bound to `(tenant_id, invitation_id)` with bounded TTL (<= 30 min, default 10 min)
  and strict attempt cap (`max_attempts=5`).
- Single-use: `consume_verified_otp` locks the row (`FOR UPDATE`), verifies it was verified
  and not yet consumed, and marks `consumed_at` inside the same transaction as redemption.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from django.db import connections
from django.utils import timezone

from apps.signatures.remote.invitation import InvitationError

_ERROR = "remote_invitation_unavailable"
_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_OTP_CODE = re.compile(r"^[0-9]{6}$")
DEFAULT_OTP_TTL_SECONDS = 600
MAX_OTP_TTL_SECONDS = 1800
MAX_OTP_ATTEMPTS = 5


@dataclass(frozen=True, slots=True)
class IssuedRemoteOTP:
    otp_id: UUID
    code: str
    expires_at: datetime


def _table(schema: str) -> str:
    if not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise InvitationError(_ERROR)
    return f'"{schema}"."titansign_remote_otp_challenge"'


def _hash_otp(salt_hex: str, tenant_id: UUID, invitation_id: UUID, code: str) -> str:
    raw = f"titansign-remote-otp-v1|{salt_hex}|{tenant_id}|{invitation_id}|{code}".encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def issue_remote_otp(
    *,
    schema: str,
    tenant_id: UUID,
    invitation_id: UUID,
    ttl_seconds: int = DEFAULT_OTP_TTL_SECONDS,
    delivery_channel: str = "simulated_isolated",
    using: str = "default",
) -> IssuedRemoteOTP:
    """Persist a new salted OTP challenge for an active remote invitation."""
    if not isinstance(ttl_seconds, int) or not 60 <= ttl_seconds <= MAX_OTP_TTL_SECONDS:
        raise InvitationError(_ERROR)
    db = connections[using]
    if db.vendor != "postgresql":
        raise InvitationError(_ERROR)
    table = _table(schema)
    otp_id = uuid4()
    salt_hex = secrets.token_hex(16)
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_sha = _hash_otp(salt_hex, tenant_id, invitation_id, code)
    now = timezone.now().astimezone(UTC)
    expires_at = now + timedelta(seconds=ttl_seconds)
    with db.cursor() as cur:
        cur.execute(
            f"""
            INSERT INTO {table} (
                otp_id, tenant_id, invitation_id, salt_hex, code_sha256,
                delivery_channel, attempts, max_attempts, issued_at, expires_at
            ) VALUES (%s, %s, %s, %s, %s, %s, 0, %s, %s, %s)
            """,
            [
                otp_id,
                tenant_id,
                invitation_id,
                salt_hex,
                code_sha,
                delivery_channel[:32],
                MAX_OTP_ATTEMPTS,
                now,
                expires_at,
            ],
        )
    return IssuedRemoteOTP(otp_id=otp_id, code=code, expires_at=expires_at)


def verify_remote_otp(
    *,
    schema: str,
    tenant_id: UUID,
    invitation_id: UUID,
    otp_id: UUID,
    code: str,
    using: str = "default",
) -> datetime | None:
    """Verify OTP code with persistent attempt increment (even on wrong code!).

    Caller MUST invoke this in its own short atomic transaction so failed attempts
    are committed and never rolled back!
    """
    if not isinstance(code, str) or not _OTP_CODE.fullmatch(code.strip()):
        raise InvitationError(_ERROR)
    clean_code = code.strip()
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise InvitationError(_ERROR)
    table = _table(schema)
    now = timezone.now().astimezone(UTC)
    with db.cursor() as cur:
        cur.execute(
            f"""
            SELECT salt_hex, code_sha256, attempts, max_attempts, expires_at,
                   verified_at, consumed_at
            FROM {table}
            WHERE tenant_id = %s AND invitation_id = %s AND otp_id = %s
            FOR UPDATE
            """,
            [tenant_id, invitation_id, otp_id],
        )
        row = cur.fetchone()
        if row is None:
            raise InvitationError(_ERROR)
        salt_hex, expected_sha, attempts, max_attempts, expires_at, verified_at, consumed_at = row
        if consumed_at is not None or expires_at <= now or attempts >= max_attempts:
            raise InvitationError(_ERROR)
        if verified_at is not None:
            # Already verified once; allow idempotent check only if exact code matches
            candidate = _hash_otp(salt_hex, tenant_id, invitation_id, clean_code)
            if not hmac.compare_digest(candidate, expected_sha):
                cur.execute(
                    f"UPDATE {table} SET attempts = %s WHERE tenant_id = %s "
                    "AND invitation_id = %s AND otp_id = %s",
                    [attempts + 1, tenant_id, invitation_id, otp_id],
                )
                return None
            return verified_at.astimezone(UTC)
        next_attempts = attempts + 1
        candidate = _hash_otp(salt_hex, tenant_id, invitation_id, clean_code)
        matched = hmac.compare_digest(candidate, expected_sha)
        if matched:
            cur.execute(
                f"""
                UPDATE {table}
                SET attempts = %s, verified_at = %s
                WHERE tenant_id = %s AND invitation_id = %s AND otp_id = %s
                """,
                [next_attempts, now, tenant_id, invitation_id, otp_id],
            )
            return now
        cur.execute(
            f"""
            UPDATE {table}
            SET attempts = %s
            WHERE tenant_id = %s AND invitation_id = %s AND otp_id = %s
            """,
            [next_attempts, tenant_id, invitation_id, otp_id],
        )
    # Return outside cursor without raising so the failed attempt increment commits!
    return None


def has_verified_unconsumed_otp(
    *,
    schema: str,
    tenant_id: UUID,
    invitation_id: UUID,
    using: str = "default",
) -> bool:
    """Read-only check whether at least one unexpired OTP has been verified for this invitation."""
    db = connections[using]
    table = _table(schema)
    now = timezone.now().astimezone(UTC)
    with db.cursor() as cur:
        cur.execute(
            f"""
            SELECT 1 FROM {table}
            WHERE tenant_id = %s AND invitation_id = %s
              AND verified_at IS NOT NULL AND consumed_at IS NULL
              AND expires_at > %s
            LIMIT 1
            """,
            [tenant_id, invitation_id, now],
        )
        return cur.fetchone() is not None


def consume_verified_otp(
    *,
    schema: str,
    tenant_id: UUID,
    invitation_id: UUID,
    otp_id: UUID,
    using: str = "default",
) -> datetime:
    """Atomically consume a verified, unexpired OTP inside the redemption transaction."""
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise InvitationError(_ERROR)
    table = _table(schema)
    now = timezone.now().astimezone(UTC)
    with db.cursor() as cur:
        cur.execute(
            f"""
            SELECT expires_at, verified_at, consumed_at
            FROM {table}
            WHERE tenant_id = %s AND invitation_id = %s AND otp_id = %s
            FOR UPDATE
            """,
            [tenant_id, invitation_id, otp_id],
        )
        row = cur.fetchone()
        if row is None:
            raise InvitationError(_ERROR)
        expires_at, verified_at, consumed_at = row
        if verified_at is None or consumed_at is not None or expires_at <= now:
            raise InvitationError(_ERROR)
        cur.execute(
            f"""
            UPDATE {table}
            SET consumed_at = %s
            WHERE tenant_id = %s AND invitation_id = %s AND otp_id = %s
              AND consumed_at IS NULL
            """,
            [now, tenant_id, invitation_id, otp_id],
        )
        if cur.rowcount != 1:
            raise InvitationError(_ERROR)
    return now
