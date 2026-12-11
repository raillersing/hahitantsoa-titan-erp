import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0025_contractrevisionproposal"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ContractRevisionApplication",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("revision_number", models.PositiveIntegerField()),
                ("operation_id", models.UUIDField(editable=False, unique=True)),
                ("provider", models.CharField(max_length=64)),
                ("proof_id", models.CharField(max_length=255)),
                ("signed_pdf_sha256", models.CharField(max_length=64)),
                ("applied_at", models.DateTimeField(auto_now_add=True)),
                ("applied_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("hahitantsoa_event_draft", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to="hahitantsoa.hahitantsoaeventdraft")),
                ("predecessor_application", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="successor", to="documents.contractrevisionapplication")),
                ("proposal", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="application", to="documents.contractrevisionproposal")),
                ("reservation_draft", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to="reservations.reservationdraft")),
            ],
            options={
                "ordering": ["revision_number", "id"],
                "constraints": [
                    models.CheckConstraint(
                        condition=(
                            models.Q(reservation_draft__isnull=False, hahitantsoa_event_draft__isnull=True)
                            | models.Q(reservation_draft__isnull=True, hahitantsoa_event_draft__isnull=False)
                        ),
                        name="contract_application_single_owner",
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(revision_number=1, predecessor_application__isnull=True)
                            | models.Q(revision_number__gt=1, predecessor_application__isnull=False)
                        ),
                        name="contract_application_predecessor",
                    ),
                    models.UniqueConstraint(fields=["reservation_draft", "revision_number"], name="contract_application_titan_revision"),
                    models.UniqueConstraint(fields=["hahitantsoa_event_draft", "revision_number"], name="contract_application_event_revision"),
                    models.UniqueConstraint(fields=["provider", "proof_id"], name="contract_application_provider_proof"),
                    models.CheckConstraint(condition=models.Q(signed_pdf_sha256__regex=r"^[0-9a-f]{64}$"), name="contract_application_signed_digest"),
                    models.CheckConstraint(condition=~models.Q(provider="") & ~models.Q(proof_id=""), name="contract_application_proof_present"),
                ],
            },
        ),
        migrations.RunSQL(
            sql="""
                CREATE FUNCTION documents_validate_revision_application()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM documents_contractrevisionproposal AS proposal
                        WHERE proposal.id = NEW.proposal_id
                          AND proposal.reservation_draft_id IS NOT DISTINCT FROM NEW.reservation_draft_id
                          AND proposal.hahitantsoa_event_draft_id IS NOT DISTINCT FROM NEW.hahitantsoa_event_draft_id
                          AND proposal.revision_number = NEW.revision_number
                          AND (
                            (NEW.revision_number = 1 AND proposal.predecessor_id IS NULL)
                            OR EXISTS (
                                SELECT 1 FROM documents_contractrevisionapplication AS parent
                                WHERE parent.id = NEW.predecessor_application_id
                                  AND parent.proposal_id = proposal.predecessor_id
                                  AND parent.reservation_draft_id IS NOT DISTINCT FROM NEW.reservation_draft_id
                                  AND parent.hahitantsoa_event_draft_id IS NOT DISTINCT FROM NEW.hahitantsoa_event_draft_id
                                  AND parent.revision_number = NEW.revision_number - 1
                            )
                          )
                    ) THEN
                        RAISE EXCEPTION 'Application must extend the same dossier and applied proposal chain'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END;
                $$;
                CREATE TRIGGER contract_application_validate_chain
                BEFORE INSERT ON documents_contractrevisionapplication
                FOR EACH ROW EXECUTE FUNCTION documents_validate_revision_application();
                CREATE TRIGGER contract_application_append_only
                BEFORE UPDATE OR DELETE ON documents_contractrevisionapplication
                FOR EACH ROW EXECUTE FUNCTION documents_reject_revision_proposal_change();
            """,
            reverse_sql="""
                DROP TRIGGER contract_application_append_only ON documents_contractrevisionapplication;
                DROP TRIGGER contract_application_validate_chain ON documents_contractrevisionapplication;
                DROP FUNCTION documents_validate_revision_application();
            """,
        ),
    ]
