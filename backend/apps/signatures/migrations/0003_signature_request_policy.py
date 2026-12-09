"""Add append-only policy storage without reinterpreting historical digests."""

from importlib import import_module

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def install_policy_guards(apps, schema_editor):
    initial = import_module("apps.signatures.migrations.0001_initial")
    initial.require_dedicated_schema(apps, schema_editor)
    namespace = schema_editor.quote_name(settings.TITANSIGN_SCHEMA)
    table = f'{namespace}."signatures_signaturerequestpolicy"'
    request = f'{namespace}."signatures_signaturerequest"'
    function = f'{namespace}."ts_require_policy_digest"'
    schema_editor.execute(
        f"""CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF pg_catalog.octet_length(NEW.payload) > 512000 OR NOT EXISTS (
                SELECT 1 FROM {request} r
                WHERE r.id = NEW.request_id AND r.policy_sha256 =
                    pg_catalog.encode(
                        pg_catalog.sha256(pg_catalog.convert_to(NEW.payload, 'UTF8')), 'hex'
                    )
            ) THEN
                RAISE EXCEPTION 'TitanSign policy digest mismatch' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END; $$"""
    )
    schema_editor.execute(
        f"CREATE TRIGGER ts_policy_digest BEFORE INSERT ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {function}()"
    )
    schema_editor.execute(
        f"CREATE TRIGGER ts_policy_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON {table} "
        f'FOR EACH STATEMENT EXECUTE FUNCTION {namespace}."ts_reject_evidence_mutation"()'
    )
    schema_editor.execute(
        "CREATE TRIGGER ts_request_policy_digest_immutable "
        f"BEFORE UPDATE OF policy_sha256 ON {request} "
        "FOR EACH ROW WHEN (OLD.policy_sha256 IS DISTINCT FROM NEW.policy_sha256) "
        f'EXECUTE FUNCTION {namespace}."ts_reject_evidence_mutation"()'
    )


class Migration(migrations.Migration):
    dependencies = [("signatures", "0002_candidate_guards")]
    operations = [
        migrations.CreateModel(
            name="SignatureRequestPolicy",
            fields=[
                (
                    "request",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        serialize=False,
                        to="signatures.signaturerequest",
                    ),
                ),
                ("payload", models.TextField(editable=False)),
            ],
        ),
        migrations.RunPython(install_policy_guards),
    ]
