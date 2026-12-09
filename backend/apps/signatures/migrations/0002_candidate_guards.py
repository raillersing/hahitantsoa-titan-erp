"""Frozen candidate DDL. Irreversible: no automatic evidence destruction."""

import re
from importlib import import_module

from django.conf import settings
from django.db import migrations

_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_AUDIT_TABLE = "signatures_signatureevidenceaccessevent"
_TABLES = (
    "signatures_signatureconsumptionreceipt",
    "signatures_signaturerecord",
    "signatures_signatureevidenceenvelope",
)


class OutboxError(ValueError):
    pass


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


def evidence_guard_statements(schema: str) -> tuple[str, ...]:
    """Return schema-qualified DDL for a reviewed migration or isolated test.

    No SQL is executed here. The caller must install the entire set atomically.
    Only fixed table names and a validated, quoted schema identifier are used.
    """
    if not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise ValueError("Invalid evidence schema")
    namespace = f'"{schema}"'
    function = f'{namespace}."ts_reject_evidence_mutation"'
    statements = [
        f"CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "BEGIN RAISE EXCEPTION 'TitanSign evidence is append-only' "
        "USING ERRCODE = '55000'; END; $$"
    ]
    for table in _TABLES:
        statements.append(
            "CREATE TRIGGER ts_evidence_append_only BEFORE UPDATE OR DELETE OR TRUNCATE "
            f'ON {namespace}."{table}" FOR EACH STATEMENT EXECUTE FUNCTION {function}()'
        )
    return tuple(statements)


def audit_guard_statements(schema: str) -> tuple[str, ...]:
    """Candidate statement-level guards for the separate access audit table."""
    if not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise ValueError("Invalid evidence schema")
    namespace = f'"{schema}"'
    function = f'{namespace}."ts_reject_audit_mutation"'
    return (
        f"CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "BEGIN RAISE EXCEPTION 'TitanSign audit is append-only' "
        "USING ERRCODE = '55000'; END; $$",
        "CREATE TRIGGER ts_audit_append_only BEFORE UPDATE OR DELETE OR TRUNCATE "
        f'ON {namespace}."{_AUDIT_TABLE}" FOR EACH STATEMENT EXECUTE FUNCTION {function}()',
    )


def install_guards(apps, schema_editor):
    initial = import_module("apps.signatures.migrations.0001_initial")
    initial.require_dedicated_schema(apps, schema_editor)
    schema = settings.TITANSIGN_SCHEMA
    statements = (
        f'CREATE UNIQUE INDEX "ts_one_live_request_per_revision" '
        f'ON "{schema}"."signatures_signaturerequest" (tenant_id, revision_id) '
        "WHERE state IN ('draft', 'ready', 'in_progress', 'partially_signed', 'finalizing')",
        outbox_schema_statement(schema),
        *outbox_guard_statements(schema),
        *evidence_guard_statements(schema),
        *audit_guard_statements(schema),
    )
    for statement in statements:
        schema_editor.execute(statement)


class Migration(migrations.Migration):
    dependencies = [("signatures", "0001_initial")]
    operations = [migrations.RunPython(install_guards)]
