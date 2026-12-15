"""TS-025 persistent PostgreSQL anti-replay store for offline capture tickets.

Offline tickets are signed capture preauthorizations (`offline_ticket.py`),
never final signatures or ERP confirmations. On upload, the server must
re-verify the Ed25519 ticket with its own clock and atomically record single-use
consumption in PostgreSQL inside the same transaction as evidence staging.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from django.db import connections

from apps.signatures.sync.offline_ticket import (
    OfflineScope,
    OfflineTicket,
    OfflineTicketError,
    SignedOfflineTicket,
    verify_offline_ticket,
)

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ZERO_UUID = "00000000-0000-0000-0000-000000000000"


def _table(schema: str) -> str:
    if (
        not isinstance(schema, str)
        or not _SCHEMA.fullmatch(schema)
        or schema in {"public", "information_schema"}
        or schema.startswith("pg_")
    ):
        raise OfflineTicketError("offline_replay_invalid_schema")
    return f'"{schema}"."titansign_offline_ticket_consumption"'


def offline_replay_schema_statements(schema: str) -> tuple[str, ...]:
    """Candidate PostgreSQL DDL for append-only single-use offline ticket consumption."""
    table = _table(schema)
    guard_fn = f'"{schema}"."ts_reject_offline_replay_mutation"'
    return (
        f"""CREATE TABLE {table} (
            tenant_id uuid NOT NULL CHECK (tenant_id <> '{_ZERO_UUID}'::uuid),
            ticket_id uuid NOT NULL CHECK (ticket_id <> '{_ZERO_UUID}'::uuid),
            request_id uuid NOT NULL CHECK (request_id <> '{_ZERO_UUID}'::uuid),
            revision_id uuid NOT NULL CHECK (revision_id <> '{_ZERO_UUID}'::uuid),
            participant_id uuid NOT NULL CHECK (participant_id <> '{_ZERO_UUID}'::uuid),
            device_id uuid NOT NULL CHECK (device_id <> '{_ZERO_UUID}'::uuid),
            provider varchar(32) NOT NULL CHECK (provider IN ('native_web', 'native_wacom_stu')),
            document_sha256 varchar(64) NOT NULL CHECK (document_sha256 ~ '^[0-9a-f]{{64}}$'),
            policy_sha256 varchar(64) NOT NULL CHECK (policy_sha256 ~ '^[0-9a-f]{{64}}$'),
            consent_sha256 varchar(64) NOT NULL CHECK (consent_sha256 ~ '^[0-9a-f]{{64}}$'),
            envelope_sha256 varchar(64) NOT NULL CHECK (envelope_sha256 ~ '^[0-9a-f]{{64}}$'),
            key_id varchar(64) NOT NULL,
            consumed_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
            PRIMARY KEY (tenant_id, ticket_id)
        )""",
        f"""CREATE FUNCTION {guard_fn}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'TitanSign offline ticket consumption is append-only'
                USING ERRCODE = '55000';
        END;
        $$""",
        "CREATE TRIGGER ts_offline_replay_append_only "
        "BEFORE UPDATE OR DELETE OR TRUNCATE "
        f"ON {table} FOR EACH STATEMENT EXECUTE FUNCTION {guard_fn}()",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_offline_replay_append_only",
    )


def consume_offline_ticket_once(
    *,
    schema: str,
    signed_ticket: SignedOfflineTicket,
    expected_scope: OfflineScope,
    expected_key_id: str,
    pinned_key: Ed25519PublicKey,
    envelope_sha256: str,
    now: datetime,
    request_expires_at: datetime,
    revoked_device_ids: frozenset[UUID] = frozenset(),
    using: str = "default",
) -> OfflineTicket:
    """Verify and atomically consume an offline capture ticket once in PostgreSQL.

    Must run inside an active PostgreSQL `transaction.atomic(using=using)` block.
    Under concurrent uploads of the same `(tenant_id, ticket_id)`, PostgreSQL's
    `PRIMARY KEY` + `ON CONFLICT DO NOTHING RETURNING ticket_id` guarantees at
    most one winner; all replays fail closed with `OfflineTicketError`.
    """
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise OfflineTicketError("offline_replay_transaction_required")
    if not isinstance(envelope_sha256, str) or not _DIGEST.fullmatch(envelope_sha256):
        raise OfflineTicketError("offline_ticket_unavailable")
    if not isinstance(revoked_device_ids, frozenset):
        raise OfflineTicketError("offline_ticket_unavailable")

    table = _table(schema)
    ticket = verify_offline_ticket(
        signed_ticket,
        expected_scope=expected_scope,
        expected_key_id=expected_key_id,
        pinned_key=pinned_key,
        now=now,
        request_expires_at=request_expires_at,
    )
    if ticket.scope.device_id in revoked_device_ids:
        raise OfflineTicketError("offline_device_revoked")

    with db.cursor() as cursor:
        cursor.execute(
            f"""
            INSERT INTO {table} (
                tenant_id, ticket_id, request_id, revision_id, participant_id,
                device_id, provider, document_sha256, policy_sha256,
                consent_sha256, envelope_sha256, key_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, ticket_id) DO NOTHING
            RETURNING ticket_id
            """,
            [
                ticket.scope.tenant_id,
                ticket.ticket_id,
                ticket.scope.request_id,
                ticket.scope.revision_id,
                ticket.scope.participant_id,
                ticket.scope.device_id,
                ticket.scope.provider,
                ticket.scope.document_sha256,
                ticket.scope.policy_sha256,
                ticket.scope.consent_sha256,
                envelope_sha256,
                ticket.key_id,
            ],
        )
        inserted = cursor.fetchone()
    if inserted is None:
        raise OfflineTicketError("offline_ticket_replayed")
    return ticket
