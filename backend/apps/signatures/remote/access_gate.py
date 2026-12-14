"""TS-024 bounded remote exchange gate; no HTTP endpoint or identity provider.

The peer address must be derived by trusted ingress, never from arbitrary
forwarding headers. Enforce ingress-wide limits as well (distributed attacks,
malformed routes and requests never reaching this service). HMAC key is a
server-managed secret, stable across workers; rotation resets these counters.
"""

import hashlib
import hmac
import ipaddress
import re
from uuid import UUID

from apps.signatures.remote.invitation import InvitationError
from apps.signatures.remote.invitation_store import exchange_invitation

WINDOW_SECONDS = 60
SOURCE_LIMIT = 30
TARGET_LIMIT = 5
_ERROR = "remote_invitation_unavailable"
_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def _table(schema):
    if not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise InvitationError(_ERROR)
    return f'"{schema}"."titansign_remote_attempt"'


def attempt_schema_statements(schema):
    table = _table(schema)
    return (
        f"""CREATE TABLE {table} (
            bucket_sha256 varchar(64) NOT NULL CHECK (bucket_sha256 ~ '^[0-9a-f]{{64}}$'),
            window_start bigint NOT NULL CHECK (window_start >= 0 AND window_start % 60 = 0),
            hits integer NOT NULL CHECK (hits BETWEEN 1 AND 30),
            PRIMARY KEY (bucket_sha256, window_start)
        )""",
        f"CREATE INDEX ts_remote_attempt_expiry ON {table} (window_start)",
    )


def _source(peer):
    if not isinstance(peer, str) or len(peer) > 45 or "%" in peer:
        raise InvitationError(_ERROR)
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        raise InvitationError(_ERROR) from None
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        else:
            # Aggregate IPv6 privacy addresses within one /64.
            return b"6:" + address.packed[:8]
    return b"4:" + address.packed


def attempt_buckets(*, peer, tenant_id, invitation_id, key):
    """Return domain-separated pseudonyms; never hash or retain the token."""
    if (
        type(key) is not bytes
        or not 32 <= len(key) <= 64
        or any(not isinstance(v, UUID) or not v.int for v in (tenant_id, invitation_id))
    ):
        raise InvitationError(_ERROR)
    source = _source(peer)
    prefix = b"titansign-remote-attempt-v1\x00"
    return (
        hmac.new(key, prefix + b"source\x00" + source, hashlib.sha256).hexdigest(),
        hmac.new(
            key,
            prefix + b"target\x00" + source + tenant_id.bytes + invitation_id.bytes,
            hashlib.sha256,
        ).hexdigest(),
    )


def _autocommit_db(using):
    from django.db import connections

    db = connections[using]
    if db.vendor != "postgresql" or db.in_atomic_block or not db.get_autocommit():
        raise InvitationError(_ERROR)
    return db


def _window(cursor):
    cursor.execute("SELECT floor(extract(epoch FROM clock_timestamp()) / 60)::bigint * 60")
    value = cursor.fetchone()[0]
    if type(value) is not int or value < 0 or value % WINDOW_SECONDS:
        raise InvitationError(_ERROR)
    return value


def _charge(cursor, table, bucket, window, limit):
    # PostgreSQL serializes concurrent updates to the same unique row. Saturate
    # rather than overflow; no read/modify/write race outside the database.
    cursor.execute(
        f"INSERT INTO {table} AS current_attempt "
        "(bucket_sha256, window_start, hits) VALUES (%s, %s, 1) "
        "ON CONFLICT (bucket_sha256, window_start) DO UPDATE "
        "SET hits = current_attempt.hits + 1 "
        "WHERE current_attempt.hits < %s RETURNING hits",
        [bucket, window, limit],
    )
    row = cursor.fetchone()
    if row is None:
        return False
    if type(row[0]) is not int or not 1 <= row[0] <= limit:
        raise InvitationError(_ERROR)
    return True


def charge_attempt(*, peer, tenant_id, invitation_id, key, schema, using="default"):
    """Commit counters BEFORE any lookup, including attempts on unknown IDs.

    No nested transaction: rejection/rollback of the later exchange must not
    refund the attempt. Lock source before target consistently. A saturated
    source cannot create more target rows during this window.
    """
    from django.db import transaction

    table = _table(schema)
    source, target = attempt_buckets(
        peer=peer, tenant_id=tenant_id, invitation_id=invitation_id, key=key
    )
    db = _autocommit_db(using)
    with transaction.atomic(using=using):
        with db.cursor() as cursor:
            window = _window(cursor)
            if not _charge(cursor, table, source, window, SOURCE_LIMIT):
                return False
            return _charge(cursor, table, target, window, TARGET_LIMIT)


def throttled_exchange(
    *,
    peer,
    tenant_id,
    invitation_id,
    token,
    key,
    schema,
    resolve_current_access,
    create_capture_session,
    using="default",
):
    """Public service boundary candidate; always invoke before token lookup.

    Route must be POST, rate limited at ingress, no-store and non-atomic at
    request level. Independent identity proof is still required by resolver.
    HTTP adapter must normalize expected failures; do not expose SQL errors.
    """
    from django.db import transaction

    if not charge_attempt(
        peer=peer,
        tenant_id=tenant_id,
        invitation_id=invitation_id,
        key=key,
        schema=schema,
        using=using,
    ):
        raise InvitationError(_ERROR)
    with transaction.atomic(using=using):
        return exchange_invitation(
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            token=token,
            schema=schema,
            using=using,
            resolve_current_access=resolve_current_access,
            create_capture_session=create_capture_session,
        )


def purge_old_attempts(*, schema, batch_size=1000, using="default"):
    """Bounded maintenance, retaining current and previous two windows.

    Dedicated maintenance grants required. Schedule repeated calls separately;
    this is not an automatic job. Monitor row counts and ingress abuse.
    """
    from django.db import transaction

    if type(batch_size) is not int or not 1 <= batch_size <= 10000:
        raise InvitationError(_ERROR)
    table, db = _table(schema), _autocommit_db(using)
    with transaction.atomic(using=using):
        with db.cursor() as cursor:
            cutoff = _window(cursor) - 2 * WINDOW_SECONDS
            cursor.execute(
                f"WITH expired AS (SELECT bucket_sha256, window_start FROM {table} "
                "WHERE window_start < %s ORDER BY window_start, bucket_sha256 "
                "LIMIT %s FOR UPDATE SKIP LOCKED) "
                f"DELETE FROM {table} AS a USING expired AS e "
                "WHERE a.bucket_sha256 = e.bucket_sha256 "
                "AND a.window_start = e.window_start",
                [cutoff, batch_size],
            )
            return cursor.rowcount
