"""Candidate F01 migration. Irreversible: durable paper-scan upload & independent review audit."""

from importlib import import_module

from django.conf import settings
from django.db import migrations

_ZERO_UUID = "00000000-0000-0000-0000-000000000000"
_MAX_PAPER_SCAN_BYTES = 10 * 1024 * 1024


def paper_scan_submission_schema_statements(schema: str) -> tuple[str, ...]:
    """Frozen candidate DDL for durable paper-scan submissions (zero crypto import)."""
    table = f'"{schema}"."titansign_paper_scan_submission"'
    guard_fn = f'"{schema}"."ts_guard_paper_scan_submission"'
    return (
        f"""CREATE TABLE {table} (
            scan_id uuid PRIMARY KEY CHECK (scan_id <> '{_ZERO_UUID}'::uuid),
            tenant_id uuid NOT NULL CHECK (tenant_id <> '{_ZERO_UUID}'::uuid),
            request_id uuid NOT NULL CHECK (request_id <> '{_ZERO_UUID}'::uuid),
            activity varchar(16) NOT NULL CHECK (activity IN ('titan', 'hahitantsoa')),
            dossier_id uuid NOT NULL CHECK (dossier_id <> '{_ZERO_UUID}'::uuid),
            document_id uuid NOT NULL CHECK (document_id <> '{_ZERO_UUID}'::uuid),
            revision_id uuid NOT NULL CHECK (revision_id <> '{_ZERO_UUID}'::uuid),
            storage_path varchar(512) NOT NULL CHECK (length(storage_path) > 0),
            scan_sha256 varchar(64) NOT NULL CHECK (scan_sha256 ~ '^[0-9a-f]{{64}}$'),
            scan_size_bytes bigint NOT NULL
                CHECK (scan_size_bytes > 0 AND scan_size_bytes <= {_MAX_PAPER_SCAN_BYTES}),
            uploader_actor_id bigint NOT NULL CHECK (uploader_actor_id > 0),
            review_status varchar(16) NOT NULL DEFAULT 'pending_review'
                CHECK (review_status IN ('pending_review', 'approved', 'rejected')),
            review_id uuid CHECK (review_id <> '{_ZERO_UUID}'::uuid),
            reviewer_actor_id bigint
                CHECK (reviewer_actor_id IS NULL OR reviewer_actor_id > 0),
            review_note varchar(500) NOT NULL DEFAULT '',
            created_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
            reviewed_at timestamptz,
            UNIQUE (tenant_id, request_id, scan_sha256),
            CHECK (reviewer_actor_id IS NULL OR reviewer_actor_id <> uploader_actor_id),
            CHECK (
                (
                    review_status = 'pending_review'
                    AND review_id IS NULL
                    AND reviewer_actor_id IS NULL
                    AND reviewed_at IS NULL
                )
                OR (
                    review_status IN ('approved', 'rejected')
                    AND review_id IS NOT NULL
                    AND reviewer_actor_id IS NOT NULL
                    AND reviewed_at IS NOT NULL
                )
            )
        )""",
        f"""CREATE FUNCTION {guard_fn}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
                RAISE EXCEPTION 'TitanSign paper scan submission is immutable'
                    USING ERRCODE = '55000';
            END IF;
            IF OLD.scan_id <> NEW.scan_id
               OR OLD.tenant_id <> NEW.tenant_id
               OR OLD.request_id <> NEW.request_id
               OR OLD.activity <> NEW.activity
               OR OLD.dossier_id <> NEW.dossier_id
               OR OLD.document_id <> NEW.document_id
               OR OLD.revision_id <> NEW.revision_id
               OR OLD.storage_path <> NEW.storage_path
               OR OLD.scan_sha256 <> NEW.scan_sha256
               OR OLD.scan_size_bytes <> NEW.scan_size_bytes
               OR OLD.uploader_actor_id <> NEW.uploader_actor_id
               OR OLD.created_at <> NEW.created_at
            THEN
                RAISE EXCEPTION 'TitanSign paper scan upload metadata is immutable'
                    USING ERRCODE = '55000';
            END IF;
            IF OLD.review_status <> 'pending_review' THEN
                RAISE EXCEPTION 'TitanSign paper scan review already finalized'
                    USING ERRCODE = '55000';
            END IF;
            IF NEW.review_status NOT IN ('approved', 'rejected') THEN
                RAISE EXCEPTION 'TitanSign paper scan allows only pending_review->approved|rejected'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$""",
        "CREATE TRIGGER ts_paper_scan_submission_guard "
        "BEFORE UPDATE OR DELETE "
        f"ON {table} FOR EACH ROW EXECUTE FUNCTION {guard_fn}()",
        "CREATE TRIGGER ts_paper_scan_submission_no_truncate "
        "BEFORE TRUNCATE "
        f"ON {table} FOR EACH STATEMENT EXECUTE FUNCTION {guard_fn}()",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_paper_scan_submission_guard",
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_paper_scan_submission_no_truncate",
    )


def install_paper_scan_submission_table(apps, schema_editor):
    initial = import_module("apps.signatures.migrations.0001_initial")
    initial.require_dedicated_schema(apps, schema_editor)
    for statement in paper_scan_submission_schema_statements(settings.TITANSIGN_SCHEMA):
        schema_editor.execute(statement)


class Migration(migrations.Migration):
    dependencies = [("signatures", "0005_projection_and_offline_replay")]
    operations = [migrations.RunPython(install_paper_scan_submission_table)]
