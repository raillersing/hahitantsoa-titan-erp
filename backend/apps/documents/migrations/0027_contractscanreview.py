import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0026_contractrevisionapplication"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ContractScanReview",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("scan_sha256", models.CharField(max_length=64)),
                ("approved", models.BooleanField()),
                ("review_note", models.TextField()),
                ("reviewed_at", models.DateTimeField(auto_now_add=True)),
                ("attachment", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, to="documents.uploadedattachment")),
                ("proposal", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="scan_reviews", to="documents.contractrevisionproposal")),
                ("reviewed_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("uploaded_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(condition=~models.Q(reviewed_by=models.F("uploaded_by")), name="contract_scan_distinct_reviewer"),
                    models.CheckConstraint(condition=models.Q(scan_sha256__regex=r"^[0-9a-f]{64}$"), name="contract_scan_digest"),
                    models.CheckConstraint(condition=~models.Q(review_note=""), name="contract_scan_note_present"),
                    models.UniqueConstraint(condition=models.Q(approved=True), fields=["scan_sha256"], name="contract_scan_unique_approved_digest"),
                ],
            },
        ),
        migrations.RunSQL(
            sql="""
                CREATE FUNCTION documents_validate_contract_scan_review()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM documents_uploadedattachment AS attachment
                        JOIN documents_contractrevisionproposal AS proposal
                          ON proposal.id = NEW.proposal_id
                        WHERE attachment.id = NEW.attachment_id
                          AND attachment.reservation_draft_id IS NOT DISTINCT FROM proposal.reservation_draft_id
                          AND attachment.hahitantsoa_event_draft_id IS NOT DISTINCT FROM proposal.hahitantsoa_event_draft_id
                          AND attachment.created_by_id = NEW.uploaded_by_id
                          AND attachment.sha256 = NEW.scan_sha256
                          AND attachment.content_type = 'application/pdf'
                          AND attachment.is_deleted = FALSE
                    ) THEN
                        RAISE EXCEPTION 'Scan review must match its scoped original attachment'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END;
                $$;
                CREATE TRIGGER contract_scan_validate_attachment
                BEFORE INSERT ON documents_contractscanreview
                FOR EACH ROW EXECUTE FUNCTION documents_validate_contract_scan_review();
                CREATE TRIGGER contract_scan_append_only
                BEFORE UPDATE OR DELETE ON documents_contractscanreview
                FOR EACH ROW EXECUTE FUNCTION documents_reject_revision_proposal_change();
            """,
            reverse_sql="""
                DROP TRIGGER contract_scan_append_only ON documents_contractscanreview;
                DROP TRIGGER contract_scan_validate_attachment ON documents_contractscanreview;
                DROP FUNCTION documents_validate_contract_scan_review();
            """,
        ),
    ]
