"""Candidate TS-019/020/025 migration. Irreversible: preserve projection receipts & replay audit."""

from importlib import import_module

from django.conf import settings
from django.db import migrations

_ZERO_UUID = "00000000-0000-0000-0000-000000000000"


def projection_and_offline_replay_schema_statements(schema: str) -> tuple[str, ...]:
    """Frozen candidate DDL for projection receipts & offline replay tables (zero crypto import)."""
    proj_table = f'"{schema}"."titansign_operational_projection_receipt"'
    proj_guard = f'"{schema}"."ts_guard_operational_projection"'
    off_table = f'"{schema}"."titansign_offline_ticket_consumption"'
    off_guard = f'"{schema}"."ts_reject_offline_replay_mutation"'
    return (
        f"""CREATE TABLE {proj_table} (
            tenant_id uuid NOT NULL CHECK (tenant_id <> '{_ZERO_UUID}'::uuid),
            outbox_event_id uuid NOT NULL CHECK (outbox_event_id <> '{_ZERO_UUID}'::uuid),
            activity varchar(16) NOT NULL CHECK (activity IN ('titan', 'hahitantsoa')),
            dossier_id uuid NOT NULL CHECK (dossier_id <> '{_ZERO_UUID}'::uuid),
            document_id uuid NOT NULL CHECK (document_id <> '{_ZERO_UUID}'::uuid),
            revision_id uuid NOT NULL CHECK (revision_id <> '{_ZERO_UUID}'::uuid),
            event_id uuid CHECK (event_id <> '{_ZERO_UUID}'::uuid),
            template_key varchar(128) NOT NULL,
            application_id uuid CHECK (application_id <> '{_ZERO_UUID}'::uuid),
            request_id uuid NOT NULL CHECK (request_id <> '{_ZERO_UUID}'::uuid),
            policy_sha256 varchar(64) NOT NULL CHECK (policy_sha256 ~ '^[0-9a-f]{{64}}$'),
            original_pdf_sha256 varchar(64) NOT NULL
                CHECK (original_pdf_sha256 ~ '^[0-9a-f]{{64}}$'),
            signed_pdf_sha256 varchar(64) NOT NULL
                CHECK (signed_pdf_sha256 ~ '^[0-9a-f]{{64}}$'),
            manifest_sha256 varchar(64) NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{{64}}$'),
            roles_sha256 varchar(64) NOT NULL CHECK (roles_sha256 ~ '^[0-9a-f]{{64}}$'),
            projection_status varchar(16) NOT NULL
                CHECK (projection_status IN ('unprojected', 'projected')),
            projection_reason varchar(128),
            created_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
            projected_at timestamptz,
            PRIMARY KEY (tenant_id, outbox_event_id),
            CHECK (original_pdf_sha256 <> signed_pdf_sha256),
            CHECK (
                (projection_status = 'unprojected' AND projected_at IS NULL)
                OR (
                    projection_status = 'projected'
                    AND projection_reason IS NULL
                    AND projected_at IS NOT NULL
                )
            )
        )""",
        f"""CREATE FUNCTION {proj_guard}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
                RAISE EXCEPTION 'TitanSign operational projection receipt is immutable'
                    USING ERRCODE = '55000';
            END IF;
            IF OLD.tenant_id <> NEW.tenant_id
               OR OLD.outbox_event_id <> NEW.outbox_event_id
               OR OLD.activity <> NEW.activity
               OR OLD.dossier_id <> NEW.dossier_id
               OR OLD.document_id <> NEW.document_id
               OR OLD.revision_id <> NEW.revision_id
               OR OLD.event_id IS DISTINCT FROM NEW.event_id
               OR OLD.template_key <> NEW.template_key
               OR OLD.application_id IS DISTINCT FROM NEW.application_id
               OR OLD.request_id <> NEW.request_id
               OR OLD.policy_sha256 <> NEW.policy_sha256
               OR OLD.original_pdf_sha256 <> NEW.original_pdf_sha256
               OR OLD.signed_pdf_sha256 <> NEW.signed_pdf_sha256
               OR OLD.manifest_sha256 <> NEW.manifest_sha256
               OR OLD.roles_sha256 <> NEW.roles_sha256
               OR OLD.created_at <> NEW.created_at
            THEN
                RAISE EXCEPTION 'TitanSign operational projection binding is immutable'
                    USING ERRCODE = '55000';
            END IF;
            IF OLD.projection_status = 'projected' THEN
                RAISE EXCEPTION 'TitanSign operational projection already finalized'
                    USING ERRCODE = '55000';
            END IF;
            IF NEW.projection_status <> 'projected' OR NEW.projection_reason IS NOT NULL THEN
                RAISE EXCEPTION 'TitanSign projection allows only unprojected->projected'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$""",
        "CREATE TRIGGER ts_operational_projection_guard "
        "BEFORE UPDATE OR DELETE "
        f"ON {proj_table} FOR EACH ROW EXECUTE FUNCTION {proj_guard}()",
        "CREATE TRIGGER ts_operational_projection_no_truncate "
        "BEFORE TRUNCATE "
        f"ON {proj_table} FOR EACH STATEMENT EXECUTE FUNCTION {proj_guard}()",
        f"ALTER TABLE {proj_table} ENABLE ALWAYS TRIGGER ts_operational_projection_guard",
        f"ALTER TABLE {proj_table} ENABLE ALWAYS TRIGGER ts_operational_projection_no_truncate",
        f"""CREATE TABLE {off_table} (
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
        f"""CREATE FUNCTION {off_guard}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'TitanSign offline ticket consumption is append-only'
                USING ERRCODE = '55000';
        END;
        $$""",
        "CREATE TRIGGER ts_offline_replay_append_only "
        "BEFORE UPDATE OR DELETE OR TRUNCATE "
        f"ON {off_table} FOR EACH STATEMENT EXECUTE FUNCTION {off_guard}()",
        f"ALTER TABLE {off_table} ENABLE ALWAYS TRIGGER ts_offline_replay_append_only",
    )


def install_projection_and_offline_replay_tables(apps, schema_editor):
    initial = import_module("apps.signatures.migrations.0001_initial")
    initial.require_dedicated_schema(apps, schema_editor)
    for statement in projection_and_offline_replay_schema_statements(settings.TITANSIGN_SCHEMA):
        schema_editor.execute(statement)


class Migration(migrations.Migration):
    dependencies = [("signatures", "0004_operational_document_revision")]
    operations = [migrations.RunPython(install_projection_and_offline_replay_tables)]
