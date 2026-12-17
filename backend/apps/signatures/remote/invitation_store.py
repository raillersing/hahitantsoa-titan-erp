"""PostgreSQL candidate. No migration, endpoint, mail or identity service is enabled.

All callbacks are trusted server implementations. The resolver locks the current
business revision (when needed), request and participant BEFORE the invitation
row lock. No network calls or external writes in the transaction. The session
factory must create an authorized Core session on the same alias, rechecking
policy, method, participant, consent and TTL; it must not send notifications.
Stage/close callers must already hold the same Core locks and be authorized.
"""

import re
from uuid import UUID

from apps.signatures.remote.invitation import (
    Invitation,
    InvitationError,
    InvitationScope,
    close_invitation,
    redeem_invitation,
    require_invitation_token,
    require_redeemable,
)

_ERROR = "remote_invitation_unavailable"
_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_COLUMNS = (
    "invitation_id, tenant_id, request_id, revision_id, participant_id, "
    "document_sha256, policy_sha256, consent_sha256, recipient_ref, token_sha256, "
    "issued_at, expires_at, state, closed_at, session_id"
)


def _table(schema):
    if not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise InvitationError(_ERROR)
    return f'"{schema}"."titansign_remote_invitation"'


def invitation_schema_statements(schema):
    """Proposed DDL; migration, runtime grants and schema attestation are separate."""
    table = _table(schema)
    function = f'"{schema}"."ts_remote_invitation_guard"'
    return (
        f"""CREATE TABLE {table} (
            invitation_id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL, request_id uuid NOT NULL,
            revision_id uuid NOT NULL, participant_id uuid NOT NULL,
            document_sha256 varchar(64) NOT NULL CHECK (document_sha256 ~ '^[0-9a-f]{{64}}$'),
            policy_sha256 varchar(64) NOT NULL CHECK (policy_sha256 ~ '^[0-9a-f]{{64}}$'),
            consent_sha256 varchar(64) NOT NULL CHECK (consent_sha256 ~ '^[0-9a-f]{{64}}$'),
            recipient_ref varchar(128) NOT NULL CHECK (recipient_ref ~ '^[A-Za-z0-9_-]{{1,128}}$'),
            token_sha256 varchar(64) NOT NULL UNIQUE CHECK (token_sha256 ~ '^[0-9a-f]{{64}}$'),
            issued_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
            state varchar(16) NOT NULL DEFAULT 'issued', closed_at timestamptz,
            session_id uuid UNIQUE,
            CHECK (expires_at > issued_at AND expires_at <= issued_at + interval '24 hours'),
            CHECK ((state = 'issued' AND closed_at IS NULL AND session_id IS NULL)
                OR (state = 'redeemed' AND closed_at >= issued_at AND closed_at < expires_at
                    AND session_id IS NOT NULL)
                OR (state = 'revoked' AND closed_at >= issued_at AND closed_at < expires_at
                    AND session_id IS NULL)
                OR (state = 'expired' AND closed_at >= expires_at AND session_id IS NULL)),
            CHECK ((state = 'issued') = (closed_at IS NULL))
        )""",
        f"CREATE UNIQUE INDEX ts_remote_one_issued ON {table} "
        "(tenant_id, request_id, participant_id) WHERE state = 'issued'",
        f"""CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $guard$
        BEGIN
            IF TG_OP <> 'UPDATE' THEN
                RAISE EXCEPTION 'Remote invitation removal forbidden' USING ERRCODE = '55000';
            END IF;
            IF OLD.state <> 'issued' OR NEW.state = 'issued' OR
                (NEW.invitation_id, NEW.tenant_id, NEW.request_id, NEW.revision_id,
                 NEW.participant_id, NEW.document_sha256, NEW.policy_sha256,
                 NEW.consent_sha256, NEW.recipient_ref, NEW.token_sha256,
                 NEW.issued_at, NEW.expires_at) IS DISTINCT FROM
                (OLD.invitation_id, OLD.tenant_id, OLD.request_id, OLD.revision_id,
                 OLD.participant_id, OLD.document_sha256, OLD.policy_sha256,
                 OLD.consent_sha256, OLD.recipient_ref, OLD.token_sha256,
                 OLD.issued_at, OLD.expires_at) THEN
                RAISE EXCEPTION 'Remote invitation mutation forbidden' USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END; $guard$""",
        f"CREATE TRIGGER ts_remote_invitation_update BEFORE UPDATE ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {function}()",
        f"CREATE TRIGGER ts_remote_invitation_removal BEFORE DELETE OR TRUNCATE ON {table} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {function}()",
    )


def _db(using):
    from django.db import connections

    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise InvitationError(_ERROR)
    return db


def _values(record):
    s = record.scope
    return (
        s.invitation_id,
        s.tenant_id,
        s.request_id,
        s.revision_id,
        s.participant_id,
        s.document_sha256,
        s.policy_sha256,
        s.consent_sha256,
        s.recipient_ref,
        record.token_sha256,
        record.issued_at,
        record.expires_at,
        record.state,
        record.closed_at,
        record.session_id,
    )


def _load(db, table, tenant_id, invitation_id, *, lock):
    if any(not isinstance(v, UUID) or not v.int for v in (tenant_id, invitation_id)):
        raise InvitationError(_ERROR)
    with db.cursor() as cursor:
        cursor.execute(
            f"SELECT {_COLUMNS} FROM {table} "
            "WHERE tenant_id = %s AND invitation_id = %s" + (" FOR UPDATE" if lock else ""),
            [tenant_id, invitation_id],
        )
        row = cursor.fetchone()
    if row is None:
        raise InvitationError(_ERROR)
    return Invitation(InvitationScope(*row[:9]), *row[9:])


def _update(db, table, previous, closed):
    with db.cursor() as cursor:
        cursor.execute(
            f"UPDATE {table} SET state = %s, closed_at = %s, session_id = %s "
            "WHERE tenant_id = %s AND invitation_id = %s AND state = 'issued' "
            "AND token_sha256 = %s",
            [
                closed.state,
                closed.closed_at,
                closed.session_id,
                previous.scope.tenant_id,
                previous.scope.invitation_id,
                previous.token_sha256,
            ],
        )
        if cursor.rowcount != 1:
            raise InvitationError(_ERROR)


def stage_invitation(record, *, schema, using="default"):
    """Close expired invitations for this scope before inserting a new one."""
    db, table = _db(using), _table(schema)
    if type(record) is not Invitation or record.state != "issued":
        raise InvitationError(_ERROR)
    with db.cursor() as cursor:
        scope = record.scope
        cursor.execute(
            f"""
            UPDATE {table} SET state = 'expired', closed_at = %s
            WHERE tenant_id = %s AND request_id = %s AND revision_id = %s
              AND participant_id = %s AND state = 'issued' AND expires_at <= %s
            """,
            [
                record.issued_at,
                scope.tenant_id,
                scope.request_id,
                scope.revision_id,
                scope.participant_id,
                record.issued_at,
            ],
        )
        cursor.execute(
            f"INSERT INTO {table} ({_COLUMNS}) VALUES ("
            + ",".join(["%s"] * 15)
            + ") ON CONFLICT DO NOTHING",
            _values(record),
        )
        if cursor.rowcount != 1:
            raise InvitationError(_ERROR)


def exchange_invitation(
    *,
    tenant_id,
    invitation_id,
    token,
    schema,
    resolve_current_access,
    create_capture_session,
    using="default",
):
    """Atomically exchange once for a session, with no signature or ERP mutation."""
    from django.db import transaction
    from django.utils import timezone

    if not callable(resolve_current_access) or not callable(create_capture_session):
        raise InvitationError(_ERROR)
    db, table = _db(using), _table(schema)
    with transaction.atomic(using=using):
        observed = _load(db, table, tenant_id, invitation_id, lock=False)
        require_invitation_token(observed, token=token, now=timezone.now())
        # Server identity resolution and ordered request/participant locks first.
        access = resolve_current_access(observed.scope, using)
        current = _load(db, table, tenant_id, invitation_id, lock=True)
        if current != observed:
            raise InvitationError(_ERROR)
        require_redeemable(current, token=token, access=access, now=timezone.now())
        session_id = create_capture_session(current.scope, using)
        # A slow factory may cross the invitation deadline. Roll back its work.
        closed = redeem_invitation(
            current, token=token, access=access, now=timezone.now(), session_id=session_id
        )
        if transaction.get_rollback(using=using):
            raise InvitationError(_ERROR)
        _update(db, table, current, closed)
        return session_id


def revoke_invitation(
    *, tenant_id, invitation_id, request_id, revision_id, schema, using="default"
):
    """Caller has authorized revocation and holds the ordered Core locks."""
    from django.utils import timezone

    db, table = _db(using), _table(schema)
    current = _load(db, table, tenant_id, invitation_id, lock=True)
    if current.scope.request_id != request_id or current.scope.revision_id != revision_id:
        raise InvitationError(_ERROR)
    closed = close_invitation(current, now=timezone.now())
    _update(db, table, current, closed)
    return closed.state
