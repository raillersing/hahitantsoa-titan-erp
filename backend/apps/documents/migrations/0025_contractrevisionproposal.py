import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0024_documentinstance_invoice_amount_snapshot"),
        ("reservations", "0017_reservationdraft_proforma_requested_at"),
        ("hahitantsoa", "0024_hahitantsoaeventdraft_proforma_requested_at"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ContractRevisionProposal",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("revision_number", models.PositiveIntegerField()),
                ("canonical_content", models.BinaryField(editable=False)),
                ("content_sha256", models.CharField(editable=False, max_length=64, unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("hahitantsoa_event_draft", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="contract_revision_proposals", to="hahitantsoa.hahitantsoaeventdraft")),
                ("predecessor", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="successors", to="documents.contractrevisionproposal")),
                ("reservation_draft", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="contract_revision_proposals", to="reservations.reservationdraft")),
            ],
            options={
                "ordering": ["revision_number", "created_at", "id"],
                "constraints": [
                    models.CheckConstraint(
                        condition=(
                            models.Q(reservation_draft__isnull=False, hahitantsoa_event_draft__isnull=True)
                            | models.Q(reservation_draft__isnull=True, hahitantsoa_event_draft__isnull=False)
                        ),
                        name="contract_revision_proposal_single_owner",
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(revision_number=1, predecessor__isnull=True)
                            | models.Q(revision_number__gt=1, predecessor__isnull=False)
                        ),
                        name="contract_revision_proposal_predecessor",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql="""
                CREATE FUNCTION documents_reject_revision_proposal_change()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'Contract revision proposals are append-only'
                        USING ERRCODE = '23514';
                END;
                $$;
                CREATE TRIGGER contract_revision_proposal_append_only
                BEFORE UPDATE OR DELETE ON documents_contractrevisionproposal
                FOR EACH ROW EXECUTE FUNCTION documents_reject_revision_proposal_change();
                CREATE FUNCTION documents_validate_revision_proposal_predecessor()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.predecessor_id IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM documents_contractrevisionproposal AS parent
                        WHERE parent.id = NEW.predecessor_id
                          AND parent.reservation_draft_id IS NOT DISTINCT FROM NEW.reservation_draft_id
                          AND parent.hahitantsoa_event_draft_id IS NOT DISTINCT FROM NEW.hahitantsoa_event_draft_id
                          AND parent.revision_number = NEW.revision_number - 1
                    ) THEN
                        RAISE EXCEPTION 'Contract revision predecessor must belong to the same dossier and immediately precede the revision'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END;
                $$;
                CREATE TRIGGER contract_revision_proposal_validate_predecessor
                BEFORE INSERT ON documents_contractrevisionproposal
                FOR EACH ROW EXECUTE FUNCTION documents_validate_revision_proposal_predecessor();
            """,
            reverse_sql="""
                DROP TRIGGER contract_revision_proposal_validate_predecessor
                    ON documents_contractrevisionproposal;
                DROP FUNCTION documents_validate_revision_proposal_predecessor();
                DROP TRIGGER contract_revision_proposal_append_only
                    ON documents_contractrevisionproposal;
                DROP FUNCTION documents_reject_revision_proposal_change();
            """,
        ),
    ]
