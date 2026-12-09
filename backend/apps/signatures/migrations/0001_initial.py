"""Frozen initial candidate schema. Not installed in the ERP app registry."""

import re
import uuid

import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

_DIGEST = r"^[0-9a-f]{64}$"
_IDENTIFIER = r"^[A-Za-z0-9_-]{1,128}$"


def require_dedicated_schema(apps, schema_editor):
    schema = getattr(settings, "TITANSIGN_SCHEMA", None)
    if (
        schema_editor.connection.vendor != "postgresql"
        or not isinstance(schema, str)
        or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema)
        or schema in ("public", "information_schema")
        or schema.startswith("pg_")
    ):
        raise RuntimeError("TitanSign dedicated schema required")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_catalog.current_schema()")
        if cursor.fetchone() != (schema,):
            raise RuntimeError("TitanSign schema mismatch")


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.RunPython(require_dedicated_schema),
        migrations.CreateModel(
            name="SignatureRequest",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        primary_key=True, default=uuid.uuid4, editable=False, serialize=False
                    ),
                ),
                ("tenant_id", models.UUIDField()),
                ("revision_id", models.UUIDField()),
                ("document_sha256", models.CharField(max_length=64)),
                ("policy_sha256", models.CharField(max_length=64)),
                ("state", models.CharField(max_length=24, default="draft")),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("expires_at", models.DateTimeField()),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            state__in=[
                                "draft",
                                "ready",
                                "in_progress",
                                "partially_signed",
                                "finalizing",
                                "completed",
                                "declined",
                                "cancelled",
                                "expired",
                                "failed",
                            ]
                        ),
                        name="ts_request_state_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(expires_at__gt=models.F("created_at")),
                        name="ts_request_expiry_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(document_sha256__regex=_DIGEST)
                        & models.Q(policy_sha256__regex=_DIGEST),
                        name="ts_request_digests_valid",
                    ),
                ],
                "indexes": [
                    models.Index(fields=["tenant_id", "revision_id"], name="ts_request_scope_idx")
                ],
            },
        ),
        migrations.CreateModel(
            name="SignatureParticipant",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        primary_key=True, default=uuid.uuid4, editable=False, serialize=False
                    ),
                ),
                (
                    "request",
                    models.ForeignKey(to="signatures.signaturerequest", on_delete=models.PROTECT),
                ),
                ("role", models.CharField(max_length=128)),
                ("position", models.PositiveIntegerField()),
                ("signer_ref", models.CharField(max_length=128)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=["request", "role"], name="ts_participant_role_unique"
                    ),
                    models.UniqueConstraint(
                        fields=["request", "position"], name="ts_participant_position_unique"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(position__gte=1), name="ts_participant_position_positive"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(role__regex=_IDENTIFIER)
                        & models.Q(signer_ref__regex=_IDENTIFIER),
                        name="ts_participant_identifiers_valid",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="SignatureSession",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        primary_key=True, default=uuid.uuid4, editable=False, serialize=False
                    ),
                ),
                (
                    "participant",
                    models.ForeignKey(
                        to="signatures.signatureparticipant",
                        on_delete=models.PROTECT,
                    ),
                ),
                ("provider", models.CharField(max_length=128)),
                ("capabilities_sha256", models.CharField(max_length=64)),
                ("challenge_digest", models.CharField(max_length=64, unique=True)),
                ("state", models.CharField(max_length=24, default="created")),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("expires_at", models.DateTimeField()),
                ("consumed_at", models.DateTimeField(null=True, blank=True)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            state__in=[
                                "created",
                                "active",
                                "consumed",
                                "cancelled",
                                "expired",
                                "failed",
                            ]
                        ),
                        name="ts_session_state_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(expires_at__gt=models.F("created_at")),
                        name="ts_session_expiry_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(challenge_digest__regex=_DIGEST)
                        & models.Q(capabilities_sha256__regex=_DIGEST)
                        & models.Q(provider__regex=_IDENTIFIER),
                        name="ts_session_binding_valid",
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(
                                state="consumed",
                                consumed_at__isnull=False,
                                consumed_at__gte=models.F("created_at"),
                                consumed_at__lt=models.F("expires_at"),
                            )
                            | (
                                ~models.Q(state="consumed")
                                & models.Q(consumed_at__isnull=True)
                            )
                        ),
                        name="ts_session_consumption_valid",
                    ),
                    models.UniqueConstraint(
                        fields=["participant"],
                        condition=models.Q(
                            state__in=[
                                "created",
                                "active",
                                "consumed",
                            ]
                        ),
                        name="ts_session_one_live_or_consumed",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="SignatureConsumptionReceipt",
            fields=[
                (
                    "session",
                    models.OneToOneField(
                        to="signatures.signaturesession",
                        on_delete=models.PROTECT,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("idempotency_key", models.UUIDField()),
                ("fingerprint", models.CharField(max_length=64)),
                ("consent_sha256", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(fingerprint__regex=_DIGEST)
                        & models.Q(consent_sha256__regex=_DIGEST),
                        name="ts_receipt_fingerprint_valid",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="SignatureRecord",
            fields=[
                (
                    "receipt",
                    models.OneToOneField(
                        to="signatures.signatureconsumptionreceipt",
                        on_delete=models.PROTECT,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("evidence_id", models.UUIDField(unique=True)),
                ("artifact_sha256", models.CharField(max_length=64)),
                ("artifact_size", models.PositiveBigIntegerField()),
                ("manifest_sha256", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(artifact_sha256__regex=_DIGEST)
                        & models.Q(manifest_sha256__regex=_DIGEST)
                        & models.Q(artifact_size__gt=0),
                        name="ts_record_evidence_valid",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="SignatureEvidenceEnvelope",
            fields=[
                (
                    "record",
                    models.OneToOneField(
                        to="signatures.signaturerecord",
                        on_delete=models.PROTECT,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("version", models.CharField(max_length=32)),
                ("key_ref", models.CharField(max_length=128)),
                ("nonce", models.BinaryField(max_length=12)),
                ("wrapped_key", models.BinaryField(max_length=40)),
                ("ciphertext", models.BinaryField(max_length=16 * 1024 * 1024 + 16)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(version="titansign-envelope-v1")
                        & models.Q(key_ref__regex=_IDENTIFIER),
                        name="ts_envelope_metadata_valid",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="SignatureEvidenceAccessEvent",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        primary_key=True, default=uuid.uuid4, editable=False, serialize=False
                    ),
                ),
                ("attempt_id", models.UUIDField()),
                ("actor_id", models.PositiveBigIntegerField(null=True)),
                ("tenant_id", models.UUIDField(null=True)),
                ("evidence_id", models.UUIDField(null=True)),
                ("outcome", models.CharField(max_length=16)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            outcome__in=["attempt", "denied", "failed", "release_ready"]
                        ),
                        name="ts_access_outcome_valid",
                    ),
                    models.UniqueConstraint(
                        fields=["attempt_id"],
                        condition=models.Q(outcome="attempt"),
                        name="ts_access_one_attempt",
                    ),
                    models.UniqueConstraint(
                        fields=["attempt_id"],
                        condition=~models.Q(outcome="attempt"),
                        name="ts_access_one_result",
                    ),
                ],
            },
        ),
    ]
