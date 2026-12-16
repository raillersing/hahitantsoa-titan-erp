"""Candidate LOT G migration. Irreversible: durable remote invitations, attempts & OTP store."""

from importlib import import_module

from django.conf import settings
from django.db import migrations

from apps.signatures.remote.access_gate import attempt_schema_statements
from apps.signatures.remote.invitation_store import invitation_schema_statements

_ZERO_UUID = "00000000-0000-0000-0000-000000000000"


def remote_otp_schema_statements(schema: str) -> tuple[str, ...]:
    """Immutable-audited OTP challenge table for isolated remote client verification."""
    table = f'"{schema}"."titansign_remote_otp_challenge"'
    guard_fn = f'"{schema}"."ts_guard_remote_otp_challenge"'
    return (
        f"""CREATE TABLE {table} (
            otp_id uuid PRIMARY KEY CHECK (otp_id <> '{_ZERO_UUID}'::uuid),
            tenant_id uuid NOT NULL CHECK (tenant_id <> '{_ZERO_UUID}'::uuid),
            invitation_id uuid NOT NULL CHECK (invitation_id <> '{_ZERO_UUID}'::uuid),
            salt_hex varchar(32) NOT NULL CHECK (salt_hex ~ '^[0-9a-f]{{32}}$'),
            code_sha256 varchar(64) NOT NULL CHECK (code_sha256 ~ '^[0-9a-f]{{64}}$'),
            delivery_channel varchar(32) NOT NULL DEFAULT 'simulated_isolated',
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
            max_attempts integer NOT NULL DEFAULT 5 CHECK (max_attempts BETWEEN 1 AND 5),
            issued_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
            expires_at timestamptz NOT NULL,
            verified_at timestamptz,
            consumed_at timestamptz,
            CHECK (expires_at > issued_at AND expires_at <= issued_at + interval '30 minutes'),
            CHECK (consumed_at IS NULL OR verified_at IS NOT NULL)
        )""",
        f"CREATE INDEX ts_remote_otp_inv_idx ON {table} (tenant_id, invitation_id, issued_at DESC)",
        f"""CREATE FUNCTION {guard_fn}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
                RAISE EXCEPTION 'Remote OTP challenge removal forbidden' USING ERRCODE = '55000';
            END IF;
            IF OLD.otp_id <> NEW.otp_id
               OR OLD.tenant_id <> NEW.tenant_id
               OR OLD.invitation_id <> NEW.invitation_id
               OR OLD.salt_hex <> NEW.salt_hex
               OR OLD.code_sha256 <> NEW.code_sha256
               OR OLD.delivery_channel <> NEW.delivery_channel
               OR OLD.max_attempts <> NEW.max_attempts
               OR OLD.issued_at <> NEW.issued_at
               OR OLD.expires_at <> NEW.expires_at
            THEN
                RAISE EXCEPTION 'Remote OTP immutable fields cannot change' USING ERRCODE = '55000';
            END IF;
            IF OLD.consumed_at IS NOT NULL THEN
                RAISE EXCEPTION 'Remote OTP already consumed' USING ERRCODE = '55000';
            END IF;
            IF NEW.attempts < OLD.attempts THEN
                RAISE EXCEPTION 'Remote OTP attempts cannot decrease' USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$""",
        f"CREATE TRIGGER ts_remote_otp_guard BEFORE UPDATE OR DELETE ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {guard_fn}()",
        f"CREATE TRIGGER ts_remote_otp_no_truncate BEFORE TRUNCATE ON {table} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {guard_fn}()",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_remote_otp_guard",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_remote_otp_no_truncate",
    )


def install_remote_signing_tables(apps, schema_editor):
    initial = import_module("apps.signatures.migrations.0001_initial")
    initial.require_dedicated_schema(apps, schema_editor)
    schema = settings.TITANSIGN_SCHEMA
    inv_table = f'"{schema}"."titansign_remote_invitation"'
    for stmt in invitation_schema_statements(schema):
        schema_editor.execute(stmt, params=None)
    schema_editor.execute(
        f"ALTER TABLE {inv_table} ENABLE ALWAYS TRIGGER ts_remote_invitation_update"
    )
    schema_editor.execute(
        f"ALTER TABLE {inv_table} ENABLE ALWAYS TRIGGER ts_remote_invitation_removal"
    )
    for stmt in attempt_schema_statements(schema):
        schema_editor.execute(stmt, params=None)
    for stmt in remote_otp_schema_statements(schema):
        schema_editor.execute(stmt, params=None)


class Migration(migrations.Migration):
    dependencies = [("signatures", "0006_paper_scan_submission")]
    operations = [migrations.RunPython(install_remote_signing_tables)]
