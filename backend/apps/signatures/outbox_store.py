"""Draft PostgreSQL TS-010 outbox persistence, not a business projection.

The trusted finalizer must verify policy, authorization, durable PDF and evidence,
and enqueue in the same transaction as the final state. No migration is applied.
The consumer callback must perform only database work on the supplied alias;
external effects require a separate protocol. No sensitive payload is accepted.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from django.db import connections, transaction

_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_ATTEMPTS = 5


class OutboxError(ValueError):
    """Invalid scope, transaction or conflicting event."""


class RetryableOutboxError(Exception):
    """Explicit transient failure; exception details are never persisted."""


class AdapterUnavailableOutboxError(Exception):
    """Non-consuming deferral when the ERP projection adapter is not mounted.

    Rolls back the inner savepoint without incrementing `attempts`, without
    acknowledging delivery, and without pushing the candidate to quarantine.
    """


@dataclass(frozen=True, slots=True)
class OutboxCandidate:
    event_id: UUID
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    original_sha256: str
    final_sha256: str
    manifest_sha256: str


def _table(schema: str) -> str:
    if not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise OutboxError("outbox_invalid_schema")
    return f'"{schema}"."titansign_finalization_outbox"'


def outbox_schema_statement(schema: str) -> str:
    """Candidate DDL for isolated tests or a future reviewed migration only."""
    table = _table(schema)
    return f"""
        CREATE TABLE {table} (
            event_id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            request_id uuid NOT NULL,
            revision_id uuid NOT NULL,
            original_sha256 varchar(64) NOT NULL CHECK (original_sha256 ~ '^[0-9a-f]{{64}}$'),
            final_sha256 varchar(64) NOT NULL CHECK (final_sha256 ~ '^[0-9a-f]{{64}}$'),
            manifest_sha256 varchar(64) NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{{64}}$'),
            state varchar(16) NOT NULL DEFAULT 'pending',
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
            available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            delivered_at timestamptz,
            UNIQUE (tenant_id, request_id),
            CHECK (
                (state = 'pending' AND attempts < 5 AND delivered_at IS NULL)
                OR (state = 'delivered' AND attempts > 0 AND delivered_at IS NOT NULL)
                OR (state = 'quarantined' AND attempts = 5 AND delivered_at IS NULL)
            )
        )
    """


def outbox_guard_statements(schema: str) -> tuple[str, ...]:
    """Protect event identity and history; a reviewed migration must install these.

    Owners can still bypass DDL. State writes require a dedicated runtime role.
    Retention or controlled replay needs a separate privileged procedure.
    """
    table = _table(schema)
    function = f'"{schema}"."ts_outbox_protect_metadata"'
    return (
        f"""
        CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $ts_outbox$
        BEGIN
            IF (NEW.event_id, NEW.tenant_id, NEW.request_id, NEW.revision_id,
                NEW.original_sha256, NEW.final_sha256, NEW.manifest_sha256)
                IS DISTINCT FROM
                (OLD.event_id, OLD.tenant_id, OLD.request_id, OLD.revision_id,
                 OLD.original_sha256, OLD.final_sha256, OLD.manifest_sha256)
                OR OLD.state <> 'pending'
                OR NEW.attempts < OLD.attempts
                OR NEW.attempts > OLD.attempts + 1
                OR (NEW.state <> OLD.state AND NEW.attempts <> OLD.attempts + 1)
            THEN
                RAISE EXCEPTION 'TitanSign outbox mutation forbidden' USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END; $ts_outbox$
        """,
        f"CREATE TRIGGER ts_outbox_metadata_guard BEFORE UPDATE ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {function}()",
        f"""
        CREATE FUNCTION "{schema}"."ts_outbox_reject_removal"()
        RETURNS trigger LANGUAGE plpgsql AS $ts_outbox$
        BEGIN
            RAISE EXCEPTION 'TitanSign outbox removal forbidden' USING ERRCODE = '55000';
        END; $ts_outbox$
        """,
        f"CREATE TRIGGER ts_outbox_no_removal BEFORE DELETE OR TRUNCATE ON {table} "
        f'FOR EACH STATEMENT EXECUTE FUNCTION "{schema}"."ts_outbox_reject_removal"()',
    )


_IDENTITY_COLUMNS = (
    "event_id",
    "tenant_id",
    "request_id",
    "revision_id",
    "original_sha256",
    "final_sha256",
    "manifest_sha256",
)
_DELIVERY_COLUMNS = ("state", "attempts", "available_at", "delivered_at")


def outbox_runtime_grant_statements(schema: str, runtime_role: str) -> tuple[str, ...]:
    """Candidate column grants, in addition to the qualified vault role profile."""
    table = _table(schema)
    if (
        not isinstance(runtime_role, str)
        or not _SCHEMA.fullmatch(runtime_role)
        or runtime_role == "public"
        or runtime_role.startswith("pg_")
    ):
        raise OutboxError("outbox_invalid_role")
    role = f'"{runtime_role}"'
    columns = ", ".join(_IDENTITY_COLUMNS + _DELIVERY_COLUMNS)
    return (
        f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM PUBLIC, {role}",
        f"REVOKE ALL PRIVILEGES ({columns}) ON TABLE {table} FROM PUBLIC, {role}",
        f"GRANT SELECT ON TABLE {table} TO {role}",
        f"GRANT INSERT ({', '.join(_IDENTITY_COLUMNS)}) ON TABLE {table} TO {role}",
        f"GRANT UPDATE ({', '.join(_DELIVERY_COLUMNS)}) ON TABLE {table} TO {role}",
    )


def require_outbox_runtime_ready(cursor, *, schema: str) -> None:
    """Check actual role's table/column privileges and guard shape, read-only.

    Requires the independent role/schema checks of the vault preflight first.
    Does not attest trigger implementation or authorize actor/business access.
    """
    table = _table(schema)
    cursor.execute(
        """
        SELECT c.oid, c.relowner = r.oid,
               pg_catalog.has_table_privilege(c.oid, 'SELECT'),
               pg_catalog.has_table_privilege(
                   c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER, MAINTAIN'
               ),
               pg_catalog.has_any_column_privilege(
                   c.oid, 'REFERENCES, SELECT WITH GRANT OPTION, INSERT WITH GRANT OPTION,
                           UPDATE WITH GRANT OPTION'
               )
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_roles r ON r.rolname = current_user
        WHERE c.oid = pg_catalog.to_regclass(%s) AND c.relkind = 'r'
        """,
        [table],
    )
    row = cursor.fetchone()
    if row is None or row[1:] != (False, True, False, False):
        raise OutboxError("outbox_runtime_unsafe")
    oid = row[0]
    cursor.execute(
        """
        SELECT a.attname,
               pg_catalog.has_column_privilege(a.attrelid, a.attnum, 'INSERT'),
               pg_catalog.has_column_privilege(a.attrelid, a.attnum, 'UPDATE')
        FROM pg_catalog.pg_attribute a
        WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped
        """,
        [oid],
    )
    expected = {
        **{name: (True, False) for name in _IDENTITY_COLUMNS},
        **{name: (False, True) for name in _DELIVERY_COLUMNS},
    }
    if {name: (insert, update) for name, insert, update in cursor.fetchall()} != expected:
        raise OutboxError("outbox_runtime_unsafe")
    cursor.execute(
        """
        SELECT t.tgname, t.tgtype, p.proname
        FROM pg_catalog.pg_trigger t
        JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
        JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
        WHERE t.tgrelid = %s AND NOT t.tgisinternal
          AND t.tgenabled IN ('O', 'A') AND t.tgqual IS NULL AND n.nspname = %s
        """,
        [oid, schema],
    )
    guards = set(cursor.fetchall())
    if not {
        ("ts_outbox_metadata_guard", 19, "ts_outbox_protect_metadata"),
        ("ts_outbox_no_removal", 42, "ts_outbox_reject_removal"),
    }.issubset(guards):
        raise OutboxError("outbox_runtime_unsafe")


def _validate(candidate: OutboxCandidate) -> None:
    if not isinstance(candidate, OutboxCandidate):
        raise OutboxError("outbox_invalid_candidate")
    if any(
        not isinstance(value, UUID) or not value.int
        for value in (
            candidate.event_id,
            candidate.tenant_id,
            candidate.request_id,
            candidate.revision_id,
        )
    ):
        raise OutboxError("outbox_invalid_candidate")
    if any(
        not isinstance(value, str) or not _DIGEST.fullmatch(value)
        for value in (candidate.original_sha256, candidate.final_sha256, candidate.manifest_sha256)
    ):
        raise OutboxError("outbox_invalid_candidate")


_COLUMNS = (
    "event_id, tenant_id, request_id, revision_id, original_sha256, final_sha256, manifest_sha256"
)


def _values(candidate: OutboxCandidate) -> tuple:
    return (
        candidate.event_id,
        candidate.tenant_id,
        candidate.request_id,
        candidate.revision_id,
        candidate.original_sha256,
        candidate.final_sha256,
        candidate.manifest_sha256,
    )


def stage_outbox_candidate(
    candidate: OutboxCandidate, *, schema: str, using: str = "default"
) -> UUID:
    """Idempotently stage one candidate per tenant/request; caller owns commit."""
    _validate(candidate)
    table = _table(schema)
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise OutboxError("outbox_transaction_required")
    with db.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} ({_COLUMNS}) VALUES (%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT DO NOTHING",
            _values(candidate),
        )
        cursor.execute(
            f"SELECT {_COLUMNS} FROM {table} WHERE tenant_id = %s AND request_id = %s",
            [candidate.tenant_id, candidate.request_id],
        )
        row = cursor.fetchone()
    if row is None or tuple(row) != _values(candidate):
        raise OutboxError("outbox_event_conflict")
    return candidate.event_id


def consume_next_candidate(
    *,
    schema: str,
    apply_database_projection: Callable[[OutboxCandidate, str], None],
    using: str = "default",
) -> str | None:
    """Consume a due candidate under a PostgreSQL row lock.

    A successful callback and delivered marker commit together. An explicitly
    retryable exception rolls back callback work before recording a bounded
    retry. Unexpected failures roll back everything. This primitive does not
    verify evidence or grant authority to project a contract/payment.
    """
    table = _table(schema)
    db = connections[using]
    if db.vendor != "postgresql" or not callable(apply_database_projection):
        raise OutboxError("outbox_consumer_invalid")
    with transaction.atomic(using=using):
        with db.cursor() as cursor:
            cursor.execute(
                f"SELECT {_COLUMNS}, attempts FROM {table} "
                "WHERE state = 'pending' AND available_at <= clock_timestamp() "
                "ORDER BY available_at, event_id LIMIT 1 FOR UPDATE SKIP LOCKED"
            )
            row = cursor.fetchone()
        if row is None:
            return None
        candidate = OutboxCandidate(*row[:7])
        _validate(candidate)
        attempts = row[7] + 1
        try:
            with transaction.atomic(using=using):
                result = apply_database_projection(candidate, using)
                # A callback must not silently roll back its own writes or signal
                # failure by returning a value: never acknowledge such a delivery.
                if result is not None or transaction.get_rollback(using=using):
                    raise OutboxError("outbox_projection_not_committed")
        except AdapterUnavailableOutboxError:
            # Inner savepoint rolled back any callback writes. Do not increment
            # attempts or alter state so prolonged adapter absence never
            # exhausts retry budgets or quarantines valid signatures.
            return "deferred"
        except RetryableOutboxError:
            state = "quarantined" if attempts >= MAX_ATTEMPTS else "pending"
            with db.cursor() as cursor:
                cursor.execute(
                    f"UPDATE {table} SET state = %s, attempts = %s, "
                    "available_at = clock_timestamp() + (%s * interval '1 second') "
                    "WHERE event_id = %s",
                    [state, attempts, 2**attempts, candidate.event_id],
                )
            return state
        with db.cursor() as cursor:
            cursor.execute(
                f"UPDATE {table} SET state = 'delivered', attempts = %s, "
                "delivered_at = clock_timestamp() WHERE event_id = %s",
                [attempts, candidate.event_id],
            )
        return "delivered"


def list_quarantined_candidates(
    *,
    schema: str,
    tenant_id: UUID | None = None,
    limit: int = 100,
    using: str = "default",
) -> tuple[OutboxCandidate, ...]:
    """List quarantined outbox candidates for explicit operator/adapter replay."""
    table = _table(schema)
    if tenant_id is not None and (not isinstance(tenant_id, UUID) or not tenant_id.int):
        raise OutboxError("outbox_invalid_candidate")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise OutboxError("outbox_invalid_candidate")
    db = connections[using]
    if db.vendor != "postgresql":
        raise OutboxError("outbox_consumer_invalid")
    with db.cursor() as cursor:
        if tenant_id is None:
            cursor.execute(
                f"SELECT {_COLUMNS} FROM {table} "
                "WHERE state = 'quarantined' ORDER BY available_at, event_id LIMIT %s",
                [limit],
            )
        else:
            cursor.execute(
                f"SELECT {_COLUMNS} FROM {table} "
                "WHERE state = 'quarantined' AND tenant_id = %s "
                "ORDER BY available_at, event_id LIMIT %s",
                [tenant_id, limit],
            )
        rows = cursor.fetchall()
    candidates = tuple(OutboxCandidate(*row) for row in rows)
    for item in candidates:
        _validate(item)
    return candidates
