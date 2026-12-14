"""Candidate TS-019/020 migration. Irreversible: preserve frozen originals."""
from importlib import import_module

from django.conf import settings
from django.db import migrations



def revision_schema_statements(schema: str) -> tuple[str, ...]:
    """Candidate migration DDL. Restricted app role needs SELECT/INSERT only."""
    table = f'"{schema}"."titansign_operational_revision"'
    zero = "00000000-0000-0000-0000-000000000000"
    return (
        f"""CREATE TABLE {table} (
            revision_id uuid PRIMARY KEY CHECK (revision_id <> '{zero}'::uuid),
            tenant_id uuid NOT NULL CHECK (tenant_id <> '{zero}'::uuid),
            activity varchar(16) NOT NULL CHECK (activity IN ('titan', 'hahitantsoa')),
            dossier_id uuid NOT NULL CHECK (dossier_id <> '{zero}'::uuid),
            document_id uuid NOT NULL CHECK (document_id <> '{zero}'::uuid),
            event_id uuid CHECK (event_id <> '{zero}'::uuid),
            template_key varchar(128) NOT NULL,
            application_id uuid CHECK (application_id <> '{zero}'::uuid),
            pdf_sha256 varchar(64) NOT NULL CHECK (pdf_sha256 ~ '^[0-9a-f]{{64}}$'),
            pdf_size bigint NOT NULL CHECK (pdf_size > 0),
            pdf_bytes bytea NOT NULL,
            created_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
            UNIQUE (tenant_id, document_id, pdf_sha256),
            CHECK (pdf_size = pg_catalog.octet_length(pdf_bytes)),
            CHECK (pdf_sha256 = pg_catalog.encode(pg_catalog.sha256(pdf_bytes), 'hex'))
        )""",
        f"CREATE TRIGGER ts_operational_revision_append_only BEFORE UPDATE OR DELETE OR TRUNCATE "
        f'ON {table} FOR EACH STATEMENT EXECUTE FUNCTION "{schema}"."ts_reject_evidence_mutation"()',
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_operational_revision_append_only",
    )


def install_operational_revision_store(apps, schema_editor):
    initial = import_module("apps.signatures.migrations.0001_initial")
    initial.require_dedicated_schema(apps, schema_editor)
    for statement in revision_schema_statements(settings.TITANSIGN_SCHEMA):
        schema_editor.execute(statement)


class Migration(migrations.Migration):
    dependencies = [("signatures", "0003_signature_request_policy")]
    operations = [migrations.RunPython(install_operational_revision_store)]
