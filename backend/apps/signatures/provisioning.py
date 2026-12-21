"""Least-privilege PostgreSQL provisioning & runtime preflight for TitanSign operational tables.

Generates explicit `REVOKE ALL` + minimal table/column `GRANT` statements for a
dedicated non-superuser runtime role (`runtime_role`), and provides read-only
`pg_catalog` preflight verification (`require_operational_runtime_ready`) so the
application role can never DELETE, TRUNCATE, ALTER, disable triggers, or mutate
immutable cryptographic identity columns.
"""

from __future__ import annotations

import re

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.outbox_store import (
    outbox_runtime_grant_statements,
    require_outbox_runtime_ready,
)

_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_PROJECTION_TABLE = "titansign_operational_projection_receipt"
_OFFLINE_REPLAY_TABLE = "titansign_offline_ticket_consumption"
_REVISION_TABLE = "titansign_operational_revision"
_PAPER_SCAN_TABLE = "titansign_paper_scan_submission"
_REMOTE_INVITATION_TABLE = "titansign_remote_invitation"
_REMOTE_ATTEMPT_TABLE = "titansign_remote_attempt"
_REMOTE_OTP_TABLE = "titansign_remote_otp_challenge"

_PROJECTION_INSERT_COLUMNS = (
    "tenant_id",
    "outbox_event_id",
    "activity",
    "dossier_id",
    "document_id",
    "revision_id",
    "event_id",
    "template_key",
    "application_id",
    "request_id",
    "policy_sha256",
    "original_pdf_sha256",
    "signed_pdf_sha256",
    "manifest_sha256",
    "roles_sha256",
    "projection_status",
    "projection_reason",
)
_PROJECTION_UPDATE_COLUMNS = (
    "projection_status",
    "projection_reason",
    "projected_at",
)
_OFFLINE_REPLAY_INSERT_COLUMNS = (
    "tenant_id",
    "ticket_id",
    "request_id",
    "revision_id",
    "participant_id",
    "device_id",
    "provider",
    "document_sha256",
    "policy_sha256",
    "consent_sha256",
    "envelope_sha256",
    "key_id",
)
_REVISION_INSERT_COLUMNS = (
    "revision_id",
    "tenant_id",
    "activity",
    "dossier_id",
    "document_id",
    "event_id",
    "template_key",
    "application_id",
    "pdf_sha256",
    "pdf_size",
    "pdf_bytes",
)
_PAPER_SCAN_INSERT_COLUMNS = (
    "scan_id",
    "tenant_id",
    "request_id",
    "activity",
    "dossier_id",
    "document_id",
    "revision_id",
    "storage_path",
    "scan_sha256",
    "scan_size_bytes",
    "uploader_actor_id",
)
_PAPER_SCAN_UPDATE_COLUMNS = (
    "review_status",
    "review_id",
    "reviewer_actor_id",
    "review_note",
    "reviewed_at",
)
_REMOTE_INVITATION_INSERT_COLUMNS = (
    "invitation_id",
    "tenant_id",
    "request_id",
    "revision_id",
    "participant_id",
    "document_sha256",
    "policy_sha256",
    "consent_sha256",
    "recipient_ref",
    "token_sha256",
    "issued_at",
    "expires_at",
    "state",
    "closed_at",
    "session_id",
)
_REMOTE_INVITATION_UPDATE_COLUMNS = ("state", "closed_at", "session_id")
_REMOTE_ATTEMPT_INSERT_COLUMNS = ("bucket_sha256", "window_start", "hits")
_REMOTE_ATTEMPT_UPDATE_COLUMNS = ("hits",)
_REMOTE_OTP_INSERT_COLUMNS = (
    "otp_id",
    "tenant_id",
    "invitation_id",
    "salt_hex",
    "code_sha256",
    "delivery_channel",
    "attempts",
    "max_attempts",
    "issued_at",
    "expires_at",
)
_REMOTE_OTP_UPDATE_COLUMNS = ("attempts", "verified_at", "consumed_at")


def _validate_identifier(value: object, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or not _IDENTIFIER.fullmatch(value)
        or value in {"public", "information_schema"}
        or value.startswith("pg_")
    ):
        raise SignatureLifecycleError(f"signature_provisioning_invalid_{label}")
    return value


def operational_projection_grant_statements(schema: str, runtime_role: str) -> tuple[str, ...]:
    """Least-privilege grants for `titansign_operational_projection_receipt`.

    Allows SELECT, column-scoped INSERT, and column-scoped UPDATE only on the
    monotonic transition columns (`projection_status`, `projection_reason`,
    `projected_at`). Explicitly revokes DELETE, TRUNCATE, TRIGGER, and all
    updates to immutable identity/digest columns.
    """
    s = _validate_identifier(schema, label="schema")
    r = _validate_identifier(runtime_role, label="role")
    table = f'"{s}"."{_PROJECTION_TABLE}"'
    role = f'"{r}"'
    all_cols = ", ".join(_PROJECTION_INSERT_COLUMNS + ("created_at", "projected_at"))
    return (
        f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM PUBLIC, {role}",
        f"REVOKE ALL PRIVILEGES ({all_cols}) ON TABLE {table} FROM PUBLIC, {role}",
        f"GRANT SELECT ON TABLE {table} TO {role}",
        f"GRANT INSERT ({', '.join(_PROJECTION_INSERT_COLUMNS)}) ON TABLE {table} TO {role}",
        f"GRANT UPDATE ({', '.join(_PROJECTION_UPDATE_COLUMNS)}) ON TABLE {table} TO {role}",
    )


def offline_replay_grant_statements(schema: str, runtime_role: str) -> tuple[str, ...]:
    """Least-privilege append-only grants for `titansign_offline_ticket_consumption`."""
    s = _validate_identifier(schema, label="schema")
    r = _validate_identifier(runtime_role, label="role")
    table = f'"{s}"."{_OFFLINE_REPLAY_TABLE}"'
    role = f'"{r}"'
    all_cols = ", ".join(_OFFLINE_REPLAY_INSERT_COLUMNS + ("consumed_at",))
    return (
        f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM PUBLIC, {role}",
        f"REVOKE ALL PRIVILEGES ({all_cols}) ON TABLE {table} FROM PUBLIC, {role}",
        f"GRANT SELECT ON TABLE {table} TO {role}",
        f"GRANT INSERT ({', '.join(_OFFLINE_REPLAY_INSERT_COLUMNS)}) ON TABLE {table} TO {role}",
    )


def operational_revision_grant_statements(schema: str, runtime_role: str) -> tuple[str, ...]:
    """Least-privilege append-only grants for `titansign_operational_revision`."""
    s = _validate_identifier(schema, label="schema")
    r = _validate_identifier(runtime_role, label="role")
    table = f'"{s}"."{_REVISION_TABLE}"'
    role = f'"{r}"'
    all_cols = ", ".join(_REVISION_INSERT_COLUMNS + ("created_at",))
    return (
        f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM PUBLIC, {role}",
        f"REVOKE ALL PRIVILEGES ({all_cols}) ON TABLE {table} FROM PUBLIC, {role}",
        f"GRANT SELECT ON TABLE {table} TO {role}",
        f"GRANT INSERT ({', '.join(_REVISION_INSERT_COLUMNS)}) ON TABLE {table} TO {role}",
    )


def paper_scan_grant_statements(schema: str, runtime_role: str) -> tuple[str, ...]:
    """Least-privilege grants for `titansign_paper_scan_submission`."""
    s = _validate_identifier(schema, label="schema")
    r = _validate_identifier(runtime_role, label="role")
    table = f'"{s}"."{_PAPER_SCAN_TABLE}"'
    role = f'"{r}"'
    all_cols = ", ".join(_PAPER_SCAN_INSERT_COLUMNS + _PAPER_SCAN_UPDATE_COLUMNS + ("created_at",))
    return (
        f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM PUBLIC, {role}",
        f"REVOKE ALL PRIVILEGES ({all_cols}) ON TABLE {table} FROM PUBLIC, {role}",
        f"GRANT SELECT ON TABLE {table} TO {role}",
        f"GRANT INSERT ({', '.join(_PAPER_SCAN_INSERT_COLUMNS)}) ON TABLE {table} TO {role}",
        f"GRANT UPDATE ({', '.join(_PAPER_SCAN_UPDATE_COLUMNS)}) ON TABLE {table} TO {role}",
    )


def remote_signing_grant_statements(schema: str, runtime_role: str) -> tuple[str, ...]:
    """Least-privilege grants for isolated remote invitation, attempt throttle & OTP tables."""
    s = _validate_identifier(schema, label="schema")
    r = _validate_identifier(runtime_role, label="role")
    role = f'"{r}"'
    inv = f'"{s}"."{_REMOTE_INVITATION_TABLE}"'
    att = f'"{s}"."{_REMOTE_ATTEMPT_TABLE}"'
    otp = f'"{s}"."{_REMOTE_OTP_TABLE}"'
    return (
        f"REVOKE ALL PRIVILEGES ON TABLE {inv} FROM PUBLIC, {role}",
        f"GRANT SELECT ON TABLE {inv} TO {role}",
        f"GRANT INSERT ({', '.join(_REMOTE_INVITATION_INSERT_COLUMNS)}) ON TABLE {inv} TO {role}",
        f"GRANT UPDATE ({', '.join(_REMOTE_INVITATION_UPDATE_COLUMNS)}) ON TABLE {inv} TO {role}",
        f"REVOKE ALL PRIVILEGES ON TABLE {att} FROM PUBLIC, {role}",
        f"GRANT SELECT ON TABLE {att} TO {role}",
        f"GRANT INSERT ({', '.join(_REMOTE_ATTEMPT_INSERT_COLUMNS)}) ON TABLE {att} TO {role}",
        f"GRANT UPDATE ({', '.join(_REMOTE_ATTEMPT_UPDATE_COLUMNS)}) ON TABLE {att} TO {role}",
        f"REVOKE ALL PRIVILEGES ON TABLE {otp} FROM PUBLIC, {role}",
        f"GRANT SELECT ON TABLE {otp} TO {role}",
        f"GRANT INSERT ({', '.join(_REMOTE_OTP_INSERT_COLUMNS)}) ON TABLE {otp} TO {role}",
        f"GRANT UPDATE ({', '.join(_REMOTE_OTP_UPDATE_COLUMNS)}) ON TABLE {otp} TO {role}",
    )


def operational_runtime_grant_statements(
    schema: str,
    runtime_role: str,
    *,
    include_paper_scan: bool = False,
    include_remote_signing: bool = False,
) -> tuple[str, ...]:
    """Complete least-privilege PostgreSQL runtime grant bundle for operational tables."""
    s = _validate_identifier(schema, label="schema")
    r = _validate_identifier(runtime_role, label="role")
    grants = [
        f'REVOKE CREATE ON SCHEMA "{s}" FROM PUBLIC, "{r}"',
        f'GRANT USAGE ON SCHEMA "{s}" TO "{r}"',
        *outbox_runtime_grant_statements(s, r),
        *operational_revision_grant_statements(s, r),
        *operational_projection_grant_statements(s, r),
        *offline_replay_grant_statements(s, r),
    ]
    if include_paper_scan:
        grants.extend(paper_scan_grant_statements(s, r))
    if include_remote_signing:
        grants.extend(remote_signing_grant_statements(s, r))
    return tuple(grants)


def _require_table_privileges(
    cursor,
    *,
    schema: str,
    table_name: str,
    expected_insert: frozenset[str],
    expected_update: frozenset[str],
    expected_triggers: frozenset[str],
) -> None:
    qualified = f'"{schema}"."{table_name}"'
    cursor.execute(
        """
        SELECT c.oid, c.relowner = r.oid,
               pg_catalog.has_table_privilege(c.oid, 'SELECT'),
               pg_catalog.has_table_privilege(
                   c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER, MAINTAIN'
               ),
               pg_catalog.has_any_column_privilege(
                   c.oid,
                   'REFERENCES, SELECT WITH GRANT OPTION, INSERT WITH GRANT OPTION, '
                   'UPDATE WITH GRANT OPTION'
               )
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_roles r ON r.rolname = current_user
        WHERE c.oid = pg_catalog.to_regclass(%s) AND c.relkind = 'r'
        """,
        [qualified],
    )
    row = cursor.fetchone()
    if row is None or row[1:] != (False, True, False, False):
        raise SignatureLifecycleError("signature_operational_runtime_unsafe")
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
    actual_insert: set[str] = set()
    actual_update: set[str] = set()
    for col, can_insert, can_update in cursor.fetchall():
        if can_insert:
            actual_insert.add(col)
        if can_update:
            actual_update.add(col)
    if frozenset(actual_insert) != expected_insert or frozenset(actual_update) != expected_update:
        raise SignatureLifecycleError("signature_operational_runtime_unsafe")
    cursor.execute(
        """
        SELECT t.tgname
        FROM pg_catalog.pg_trigger t
        WHERE t.tgrelid = %s AND NOT t.tgisinternal
          AND t.tgenabled IN ('O', 'A') AND t.tgqual IS NULL
        """,
        [oid],
    )
    triggers = {row[0] for row in cursor.fetchall()}
    if not expected_triggers.issubset(triggers):
        raise SignatureLifecycleError("signature_operational_runtime_unsafe")


def require_operational_runtime_ready(
    cursor, *, schema: str, require_paper_scan: bool = False
) -> None:
    """Read-only `pg_catalog` check that the active DB role has minimal operational privileges."""
    s = _validate_identifier(schema, label="schema")
    require_outbox_runtime_ready(cursor, schema=s)
    _require_table_privileges(
        cursor,
        schema=s,
        table_name=_PROJECTION_TABLE,
        expected_insert=frozenset(_PROJECTION_INSERT_COLUMNS),
        expected_update=frozenset(_PROJECTION_UPDATE_COLUMNS),
        expected_triggers=frozenset(
            {"ts_operational_projection_guard", "ts_operational_projection_no_truncate"}
        ),
    )
    _require_table_privileges(
        cursor,
        schema=s,
        table_name=_OFFLINE_REPLAY_TABLE,
        expected_insert=frozenset(_OFFLINE_REPLAY_INSERT_COLUMNS),
        expected_update=frozenset(),
        expected_triggers=frozenset({"ts_offline_replay_append_only"}),
    )
    _require_table_privileges(
        cursor,
        schema=s,
        table_name=_REVISION_TABLE,
        expected_insert=frozenset(_REVISION_INSERT_COLUMNS),
        expected_update=frozenset(),
        expected_triggers=frozenset({"ts_operational_revision_append_only"}),
    )
    if require_paper_scan:
        _require_table_privileges(
            cursor,
            schema=s,
            table_name=_PAPER_SCAN_TABLE,
            expected_insert=frozenset(_PAPER_SCAN_INSERT_COLUMNS),
            expected_update=frozenset(_PAPER_SCAN_UPDATE_COLUMNS),
            expected_triggers=frozenset(
                {"ts_paper_scan_submission_guard", "ts_paper_scan_submission_no_truncate"}
            ),
        )
