from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("documents", "0027_contractscanreview")]

    operations = [
        migrations.RunSQL(
            sql="""
                CREATE FUNCTION documents_protect_reviewed_contract_scan()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM documents_contractscanreview AS review
                        WHERE review.attachment_id = OLD.id
                    ) AND (
                        NEW.file IS DISTINCT FROM OLD.file
                        OR NEW.sha256 IS DISTINCT FROM OLD.sha256
                        OR NEW.size_bytes IS DISTINCT FROM OLD.size_bytes
                        OR NEW.content_type IS DISTINCT FROM OLD.content_type
                        OR NEW.original_name IS DISTINCT FROM OLD.original_name
                        OR NEW.reservation_draft_id IS DISTINCT FROM OLD.reservation_draft_id
                        OR NEW.hahitantsoa_event_draft_id IS DISTINCT FROM OLD.hahitantsoa_event_draft_id
                        OR NEW.customer_id IS DISTINCT FROM OLD.customer_id
                        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id
                        OR NEW.is_deleted IS DISTINCT FROM OLD.is_deleted
                        OR NEW.deleted_at IS DISTINCT FROM OLD.deleted_at
                    ) THEN
                        RAISE EXCEPTION 'Reviewed contract scan attachment must be preserved'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END;
                $$;
                CREATE TRIGGER contract_scan_protect_attachment
                BEFORE UPDATE ON documents_uploadedattachment
                FOR EACH ROW EXECUTE FUNCTION documents_protect_reviewed_contract_scan();
            """,
            reverse_sql="""
                DROP TRIGGER contract_scan_protect_attachment ON documents_uploadedattachment;
                DROP FUNCTION documents_protect_reviewed_contract_scan();
            """,
        ),
    ]
