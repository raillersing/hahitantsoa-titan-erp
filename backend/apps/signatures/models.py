"""Draft TS-007F ORM schema; deliberately not registered in ERP settings.

Tenant and revision references are provisional UUIDs pending TS-004/005. No
service may use these models until ownership, migrations and permissions are
validated. Scope is inherited through foreign keys, not copied onto children.
"""

import uuid

from django.db import models
from django.utils import timezone

from apps.signatures.lifecycle import RequestState, SessionState

_DIGEST = r"^[0-9a-f]{64}$"
_IDENTIFIER = r"^[A-Za-z0-9_-]{1,128}$"


class SignatureRequest(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant_id = models.UUIDField()
    revision_id = models.UUIDField()
    document_sha256 = models.CharField(max_length=64)
    policy_sha256 = models.CharField(max_length=64)
    state = models.CharField(max_length=24, default=RequestState.DRAFT.value)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=[s.value for s in RequestState]),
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
        ]
        indexes = [models.Index(fields=["tenant_id", "revision_id"], name="ts_request_scope_idx")]


class SignatureRequestPolicy(models.Model):
    request = models.OneToOneField(SignatureRequest, on_delete=models.PROTECT, primary_key=True)
    payload = models.TextField(editable=False)


class SignatureParticipant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request = models.ForeignKey(SignatureRequest, on_delete=models.PROTECT)
    role = models.CharField(max_length=128)
    position = models.PositiveIntegerField()
    signer_ref = models.CharField(max_length=128)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["request", "role"], name="ts_participant_role_unique"),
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
        ]


class SignatureSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    participant = models.ForeignKey(SignatureParticipant, on_delete=models.PROTECT)
    provider = models.CharField(max_length=128)
    capabilities_sha256 = models.CharField(max_length=64)
    challenge_digest = models.CharField(max_length=64, unique=True)
    state = models.CharField(max_length=24, default=SessionState.CREATED.value)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=[s.value for s in SessionState]),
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
                        state=SessionState.CONSUMED.value,
                        consumed_at__isnull=False,
                        consumed_at__gte=models.F("created_at"),
                        consumed_at__lt=models.F("expires_at"),
                    )
                    | (
                        ~models.Q(state=SessionState.CONSUMED.value)
                        & models.Q(consumed_at__isnull=True)
                    )
                ),
                name="ts_session_consumption_valid",
            ),
            models.UniqueConstraint(
                fields=["participant"],
                condition=models.Q(
                    state__in=[
                        SessionState.CREATED.value,
                        SessionState.ACTIVE.value,
                        SessionState.CONSUMED.value,
                    ]
                ),
                name="ts_session_one_live_or_consumed",
            ),
        ]


class SignatureConsumptionReceipt(models.Model):
    """Draft idempotency metadata, not proof of a completed signature."""

    session = models.OneToOneField(SignatureSession, on_delete=models.PROTECT, primary_key=True)
    idempotency_key = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    consent_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(fingerprint__regex=_DIGEST)
                & models.Q(consent_sha256__regex=_DIGEST),
                name="ts_receipt_fingerprint_valid",
            ),
        ]


class SignatureRecord(models.Model):
    """Candidate proof reference only; never a verified or completed signature."""

    receipt = models.OneToOneField(
        SignatureConsumptionReceipt, on_delete=models.PROTECT, primary_key=True
    )
    evidence_id = models.UUIDField(unique=True)
    artifact_sha256 = models.CharField(max_length=64)
    artifact_size = models.PositiveBigIntegerField()
    manifest_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(artifact_sha256__regex=_DIGEST)
                & models.Q(manifest_sha256__regex=_DIGEST)
                & models.Q(artifact_size__gt=0),
                name="ts_record_evidence_valid",
            ),
        ]


class SignatureEvidenceEnvelope(models.Model):
    """Draft encrypted bytes; not an authorized, immutable evidence vault."""

    record = models.OneToOneField(SignatureRecord, on_delete=models.PROTECT, primary_key=True)
    version = models.CharField(max_length=32)
    key_ref = models.CharField(max_length=128)
    nonce = models.BinaryField(max_length=12)
    wrapped_key = models.BinaryField(max_length=40)
    ciphertext = models.BinaryField(max_length=16 * 1024 * 1024 + 16)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(version="titansign-envelope-v1")
                & models.Q(key_ref__regex=_IDENTIFIER),
                name="ts_envelope_metadata_valid",
            ),
        ]


class SignatureEvidenceAccessEvent(models.Model):
    """Draft audit metadata; distinct privileges and retention remain required."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attempt_id = models.UUIDField()
    actor_id = models.PositiveBigIntegerField(null=True)
    tenant_id = models.UUIDField(null=True)
    evidence_id = models.UUIDField(null=True)
    outcome = models.CharField(max_length=16)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(outcome__in=["attempt", "denied", "failed", "release_ready"]),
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
        ]
