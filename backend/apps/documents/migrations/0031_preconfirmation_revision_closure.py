import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("documents", "0030_preconfirmation_contract_revision")]

    operations = [
        migrations.AlterField(
            model_name="preconfirmationcontractrevision",
            name="predecessor_document",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="preconfirmation_revisions",
                to="documents.documentinstance",
            ),
        ),
        migrations.CreateModel(
            name="PreconfirmationRevisionClosure",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("reason", models.CharField(max_length=1000)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "proposal",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="closure",
                        to="documents.preconfirmationcontractrevision",
                    ),
                ),
                (
                    "replacement",
                    models.OneToOneField(
                        null=True,
                        blank=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="replaced_proposal_closure",
                        to="documents.preconfirmationcontractrevision",
                    ),
                ),
            ],
            options={"abstract": False},
        ),
        migrations.RunSQL(
            """
            CREATE TRIGGER preconfirmation_revision_closure_append_only
            BEFORE UPDATE OR DELETE ON documents_preconfirmationrevisionclosure
            FOR EACH ROW EXECUTE FUNCTION documents_reject_revision_proposal_change();
            """,
            "DROP TRIGGER preconfirmation_revision_closure_append_only "
            "ON documents_preconfirmationrevisionclosure;",
        ),
    ]
