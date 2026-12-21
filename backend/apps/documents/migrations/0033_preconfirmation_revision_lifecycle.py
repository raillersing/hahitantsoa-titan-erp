import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0032_preconfirmation_revision_preview"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PreconfirmationRevisionIssuance",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("canonical_snapshot", models.BinaryField(editable=False)),
                ("snapshot_sha256", models.CharField(editable=False, max_length=64)),
                ("pdf_sha256", models.CharField(editable=False, max_length=64)),
                ("pdf_size_bytes", models.PositiveIntegerField(editable=False)),
                (
                    "issued_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "issued_document",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="preconfirmation_issuance",
                        to="documents.documentinstance",
                    ),
                ),
                (
                    "proposal",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="issuance",
                        to="documents.preconfirmationcontractrevision",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(snapshot_sha256__regex=r"^[0-9a-f]{64}$"),
                        name="preconf_issuance_snapshot_digest",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(pdf_sha256__regex=r"^[0-9a-f]{64}$"),
                        name="preconf_issuance_pdf_digest",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(pdf_size_bytes__gt=0),
                        name="preconf_issuance_pdf_nonempty",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="PreconfirmationRevisionApplication",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("operation_id", models.UUIDField(editable=False, unique=True)),
                ("provider", models.CharField(max_length=64)),
                ("proof_id", models.CharField(max_length=255)),
                ("signed_pdf_sha256", models.CharField(max_length=64)),
                ("previous_contract_sha256", models.CharField(max_length=64)),
                ("titansign_request_id", models.UUIDField(blank=True, null=True)),
                ("titansign_outbox_event_id", models.UUIDField(blank=True, null=True)),
                (
                    "applied_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "applied_document",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="preconfirmation_application",
                        to="documents.documentinstance",
                    ),
                ),
                (
                    "issuance",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="application",
                        to="documents.preconfirmationrevisionissuance",
                    ),
                ),
                (
                    "proposal",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="application",
                        to="documents.preconfirmationcontractrevision",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("provider", "proof_id"),
                        name="preconf_application_provider_proof",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(signed_pdf_sha256__regex=r"^[0-9a-f]{64}$"),
                        name="preconf_application_signed_digest",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(previous_contract_sha256__regex=r"^[0-9a-f]{64}$"),
                        name="preconf_application_previous_digest",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("provider", ""), _negated=True)
                        & models.Q(("proof_id", ""), _negated=True),
                        name="preconf_application_proof_present",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql="""
                CREATE TRIGGER preconfirmation_revision_issuance_append_only
                BEFORE UPDATE OR DELETE ON documents_preconfirmationrevisionissuance
                FOR EACH ROW EXECUTE FUNCTION documents_reject_revision_proposal_change();
                CREATE TRIGGER preconfirmation_revision_application_append_only
                BEFORE UPDATE OR DELETE ON documents_preconfirmationrevisionapplication
                FOR EACH ROW EXECUTE FUNCTION documents_reject_revision_proposal_change();
            """,
            reverse_sql="""
                DROP TRIGGER preconfirmation_revision_application_append_only
                ON documents_preconfirmationrevisionapplication;
                DROP TRIGGER preconfirmation_revision_issuance_append_only
                ON documents_preconfirmationrevisionissuance;
            """,
        ),
    ]
