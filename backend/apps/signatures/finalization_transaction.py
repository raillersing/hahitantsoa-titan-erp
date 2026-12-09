"""Candidate Core/Vault/outbox transaction. No runtime activation.

Trusted server caller must establish authorization, freeze and independently
verify the actual policy, provider evidence, and immutable PDF artifacts.
The verifier is a server-side dependency, never a client boolean or callback.
The staged envelope proves byte integrity only; it does not prove signature
authenticity. No business markers, external effects, or storage writes here.
"""

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from django.db import connections, transaction
from django.utils import timezone

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence_guards import (
    require_evidence_runtime_privileges,
)
from apps.signatures.evidence_keys import EvidenceKeyProvider
from apps.signatures.evidence_storage import read_staged_evidence
from apps.signatures.final_document_readback import (
    PDFReadbackScope,
    PDFReadbackSource,
    read_verified_pdf_pair,
)
from apps.signatures.frozen_policy_binding import require_frozen_policy, require_native_role
from apps.signatures.lifecycle import (
    RequestState,
    SessionState,
    SignatureLifecycleError,
    require_request_transition,
)
from apps.signatures.models import (
    SignatureConsumptionReceipt,
    SignatureEvidenceEnvelope,
    SignatureParticipant,
    SignatureRecord,
    SignatureRequest,
    SignatureSession,
)
from apps.signatures.outbox_store import (
    OutboxCandidate,
    OutboxError,
    consume_next_candidate,
    require_outbox_runtime_ready,
    stage_outbox_candidate,
)
from apps.signatures.policies import SignaturePolicySnapshot

_DIGEST = re.compile(r"[0-9a-f]{64}")
_ERROR = "signature_finalization_invalid"


@dataclass(frozen=True, slots=True)
class ExpectedRoleEvidence:
    participant_id: UUID
    role: str
    evidence_id: UUID
    manifest_sha256: str
    key_ref: str


@dataclass(frozen=True, slots=True)
class FinalizationBinding:
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    original_sha256: str
    policy_sha256: str
    final_sha256: str
    roles: tuple[ExpectedRoleEvidence, ...]


def _validate(binding: FinalizationBinding) -> None:
    if not isinstance(binding, FinalizationBinding):
        raise SignatureLifecycleError(_ERROR)
    if any(
        not isinstance(value, UUID) or not value.int
        for value in (binding.tenant_id, binding.request_id, binding.revision_id)
    ):
        raise SignatureLifecycleError(_ERROR)
    if any(
        not isinstance(value, str) or not _DIGEST.fullmatch(value)
        for value in (binding.original_sha256, binding.policy_sha256, binding.final_sha256)
    ):
        raise SignatureLifecycleError(_ERROR)
    if (
        binding.original_sha256 == binding.final_sha256
        or type(binding.roles) is not tuple
        or not binding.roles
        or len(binding.roles) > 32
    ):
        raise SignatureLifecycleError(_ERROR)
    for role in binding.roles:
        if (
            not isinstance(role, ExpectedRoleEvidence)
            or any(
                not isinstance(value, UUID) or not value.int
                for value in (role.participant_id, role.evidence_id)
            )
            or not isinstance(role.role, str)
            or not role.role
            or not isinstance(role.key_ref, str)
            or not role.key_ref
            or not isinstance(role.manifest_sha256, str)
            or not _DIGEST.fullmatch(role.manifest_sha256)
        ):
            raise SignatureLifecycleError(_ERROR)
    if any(
        len({getattr(role, field) for role in binding.roles}) != len(binding.roles)
        for field in ("participant_id", "role", "evidence_id")
    ):
        raise SignatureLifecycleError(_ERROR)


def finalization_manifest(binding: FinalizationBinding) -> str:
    """Proposed aggregate binding, not the final sealed proof format."""
    _validate(binding)
    payload = [
        "titansign-finalization-binding-v1",
        str(binding.tenant_id),
        str(binding.request_id),
        str(binding.revision_id),
        binding.original_sha256,
        binding.policy_sha256,
        binding.final_sha256,
        [
            [str(role.participant_id), role.role, str(role.evidence_id), role.manifest_sha256]
            for role in binding.roles
        ],
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    ).hexdigest()


def require_finalization_vault_ready(*, schema: str, using: str = "default") -> None:
    """Read-only deployment preflight; never grant UPDATE on evidence tables.

    Run as the actual non-owner service role in the same transaction and alias
    as finalization/projection. Privileged DDL and maintenance must be excluded
    by deployment governance. Catalog shape checks do not attest function code.
    """
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    with db.cursor() as cursor:
        cursor.execute("SELECT current_user, current_setting('session_replication_role')")
        runtime_role, replication_role = cursor.fetchone()
        if replication_role != "origin":
            raise SignatureLifecycleError("signature_vault_guard_unavailable")
        try:
            require_evidence_runtime_privileges(cursor, schema=schema, runtime_role=runtime_role)
        except ValueError:
            raise SignatureLifecycleError("signature_vault_guard_unavailable") from None
        # The ORM uses unqualified table names. Do not accept a shadow Core
        # table in another schema while the outbox remains schema-qualified.
        for model in (SignatureRequest, SignatureParticipant, SignatureSession):
            table = model._meta.db_table
            cursor.execute(
                """
                SELECT c.oid = pg_catalog.to_regclass(%s)
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s AND c.relkind = 'r'
                """,
                [table, schema, table],
            )
            if cursor.fetchone() != (True,):
                raise SignatureLifecycleError("signature_vault_guard_unavailable")
        for model in (SignatureConsumptionReceipt, SignatureRecord, SignatureEvidenceEnvelope):
            table = model._meta.db_table
            cursor.execute(
                """
                SELECT c.oid = pg_catalog.to_regclass(%s)
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_catalog.pg_trigger t ON t.tgrelid = c.oid
                JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
                WHERE n.nspname = %s AND c.relname = %s
                  AND t.tgname = 'ts_evidence_append_only'
                  AND NOT t.tgisinternal AND t.tgenabled IN ('O', 'A')
                  AND t.tgtype = 58
                  AND t.tgqual IS NULL
                  AND p.pronamespace = n.oid
                  AND p.proname = 'ts_reject_evidence_mutation'
                """,
                [table, schema, table],
            )
            if cursor.fetchone() != (True,):
                raise SignatureLifecycleError("signature_vault_guard_unavailable")
        try:
            require_outbox_runtime_ready(cursor, schema=schema)
        except OutboxError:
            raise SignatureLifecycleError("signature_vault_guard_unavailable") from None


def _verify_locked_request(
    *,
    request: SignatureRequest,
    binding: FinalizationBinding,
    frozen_policy: SignaturePolicySnapshot,
    page_count: int,
    key_provider: EvidenceKeyProvider,
    verify_role_artifact: Callable[[ExpectedRoleEvidence, ChallengeScope, bytes], None],
    document_source: PDFReadbackSource,
    verify_final_document: Callable[[FinalizationBinding, bytes, bytes], None],
    require_unexpired: bool,
    using: str,
) -> None:
    """Common verification for finalization and subsequent projection."""
    roles = require_frozen_policy(
        frozen_policy, page_count=page_count, expected_sha256=binding.policy_sha256
    )
    if tuple(role.role for role in binding.roles) != roles:
        raise SignatureLifecycleError("signature_policy_not_satisfied")
    now = timezone.now()
    if now < request.created_at or (require_unexpired and now >= request.expires_at):
        raise SignatureLifecycleError("signature_request_expired")
    participants = list(
        SignatureParticipant.objects.using(using)
        .select_for_update()
        .filter(request=request)
        .order_by("position")
    )
    if len(participants) != len(binding.roles):
        raise SignatureLifecycleError(_ERROR)
    # Request lock serializes cooperating writers, then participant/session locks.
    # Evidence rows are append-only under independently qualified vault guards.
    # SELECT FOR UPDATE would require forbidden evidence UPDATE privileges.
    previous_consumed = request.created_at
    for position, (participant, expected) in enumerate(
        zip(participants, binding.roles, strict=True), start=1
    ):
        if (
            participant.pk != expected.participant_id
            or participant.role != expected.role
            or participant.position != position
        ):
            raise SignatureLifecycleError(_ERROR)
        try:
            session = (
                SignatureSession.objects.using(using)
                .select_for_update()
                .get(participant=participant, state=SessionState.CONSUMED.value)
            )
            stored = (
                SignatureEvidenceEnvelope.objects.using(using)
                .select_related("record__receipt")
                .get(pk=session.pk)
            )
        except (
            SignatureSession.DoesNotExist,
            SignatureEvidenceEnvelope.DoesNotExist,
        ):
            raise SignatureLifecycleError(_ERROR) from None
        if (
            session.consumed_at is None
            or not previous_consumed <= session.consumed_at < request.expires_at
            or session.consumed_at > now
            or stored.record.evidence_id != expected.evidence_id
            or stored.record.manifest_sha256 != expected.manifest_sha256
            or stored.key_ref != expected.key_ref
        ):
            raise SignatureLifecycleError(_ERROR)
        previous_consumed = session.consumed_at
        if session.provider == "native_web":
            require_native_role(frozen_policy, role=participant.role)
        scope = ChallengeScope(
            session.pk,
            str(request.tenant_id),
            str(request.pk),
            str(request.revision_id),
            str(participant.pk),
            session.provider,
            session.capabilities_sha256,
            request.document_sha256,
        )
        artifact = read_staged_evidence(
            expected_scope=scope,
            expected_evidence_id=expected.evidence_id,
            expected_policy_sha256=binding.policy_sha256,
            expected_key_ref=expected.key_ref,
            key_provider=key_provider,
            using=using,
        )
        if verify_role_artifact(expected, scope, artifact) is not None:
            raise SignatureLifecycleError(_ERROR)
        del artifact

    original_pdf, final_pdf = read_verified_pdf_pair(
        PDFReadbackScope(
            binding.tenant_id,
            binding.request_id,
            binding.revision_id,
            binding.original_sha256,
            binding.final_sha256,
        ),
        document_source,
    )
    verification_result = verify_final_document(binding, original_pdf, final_pdf)
    if verification_result is not None or transaction.get_rollback(using=using):
        raise SignatureLifecycleError(_ERROR)


def _finalize_candidate_in_transaction(
    *,
    binding: FinalizationBinding,
    frozen_policy: SignaturePolicySnapshot,
    page_count: int,
    event_id: UUID,
    schema: str,
    key_provider: EvidenceKeyProvider,
    verify_role_artifact: Callable[[ExpectedRoleEvidence, ChallengeScope, bytes], None],
    document_source: PDFReadbackSource,
    verify_final_document: Callable[[FinalizationBinding, bytes, bytes], None],
    using: str = "default",
) -> UUID:
    """Verify the exact complete evidence set, then atomically stage completion.

    The caller must enforce append-only evidence guards and restricted privileges
    before invoking this candidate; privileged maintenance must be quiesced.
    Verifiers must independently enforce all policy/method/authenticity and
    durable original/final PDF rules and raise on failure. They must have no
    external write side effects. This is a draft dependency contract with
    synthetic verifiers in tests, not a production trust implementation.
    """
    _validate(binding)
    if (
        not isinstance(event_id, UUID)
        or not event_id.int
        or not callable(verify_role_artifact)
        or not callable(verify_final_document)
    ):
        raise SignatureLifecycleError(_ERROR)
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")

    with transaction.atomic(using=using):
        requests = SignatureRequest.objects.using(using).select_for_update()
        try:
            request = requests.get(
                pk=binding.request_id,
                tenant_id=binding.tenant_id,
                revision_id=binding.revision_id,
                document_sha256=binding.original_sha256,
                policy_sha256=binding.policy_sha256,
                state__in=(
                    RequestState.IN_PROGRESS.value,
                    RequestState.PARTIALLY_SIGNED.value,
                    RequestState.FINALIZING.value,
                ),
            )
        except SignatureRequest.DoesNotExist:
            raise SignatureLifecycleError(_ERROR) from None

        _verify_locked_request(
            request=request,
            binding=binding,
            frozen_policy=frozen_policy,
            page_count=page_count,
            key_provider=key_provider,
            verify_role_artifact=verify_role_artifact,
            document_source=document_source,
            verify_final_document=verify_final_document,
            require_unexpired=True,
            using=using,
        )
        if timezone.now() >= request.expires_at:
            raise SignatureLifecycleError("signature_request_expired")
        # The verified evidence set, not receipt count, permits finalization.
        current = RequestState(request.state)
        if current != RequestState.FINALIZING:
            target = require_request_transition(current, RequestState.FINALIZING)
            if requests.filter(pk=request.pk, state=current.value).update(state=target.value) != 1:
                raise SignatureLifecycleError(_ERROR)
        require_request_transition(RequestState.FINALIZING, RequestState.COMPLETED)
        event = OutboxCandidate(
            event_id,
            binding.tenant_id,
            binding.request_id,
            binding.revision_id,
            binding.original_sha256,
            binding.final_sha256,
            finalization_manifest(binding),
        )
        stage_outbox_candidate(event, schema=schema, using=using)
        updated = requests.filter(pk=request.pk, state=RequestState.FINALIZING.value).update(
            state=RequestState.COMPLETED.value
        )
        if updated != 1:
            raise SignatureLifecycleError(_ERROR)
        return event_id


def _consume_verified_finalization_candidate(
    *,
    schema: str,
    resolve_inputs: Callable[
        [OutboxCandidate, str],
        tuple[FinalizationBinding, PDFReadbackSource, SignaturePolicySnapshot, int],
    ],
    key_provider: EvidenceKeyProvider,
    verify_role_artifact: Callable[[ExpectedRoleEvidence, ChallengeScope, bytes], None],
    verify_final_document: Callable[[FinalizationBinding, bytes, bytes], None],
    apply_database_projection: Callable[[OutboxCandidate, str], None],
    using: str = "default",
) -> str | None:
    """Revalidate a completed request, exact manifest and PDF bytes before projection.

    All dependencies are trusted server implementations. The resolver must read
    the frozen finalization inputs from authorized storage, not reconstruct them
    from untrusted event parameters. The projection must independently enforce
    current business eligibility (including contract validity, current revision,
    payment and availability), using the same DB alias and no external effects.
    A completed signature request's capture TTL is not its contract expiry.
    """
    if not all(
        callable(value)
        for value in (
            resolve_inputs,
            verify_role_artifact,
            verify_final_document,
            apply_database_projection,
        )
    ):
        raise SignatureLifecycleError(_ERROR)

    def apply(event: OutboxCandidate, alias: str) -> None:
        binding, document_source, frozen_policy, page_count = resolve_inputs(event, alias)
        _validate(binding)
        expected = OutboxCandidate(
            event.event_id,
            binding.tenant_id,
            binding.request_id,
            binding.revision_id,
            binding.original_sha256,
            binding.final_sha256,
            finalization_manifest(binding),
        )
        if event != expected:
            raise SignatureLifecycleError(_ERROR)
        try:
            request = (
                SignatureRequest.objects.using(alias)
                .select_for_update()
                .get(
                    pk=binding.request_id,
                    tenant_id=binding.tenant_id,
                    revision_id=binding.revision_id,
                    document_sha256=binding.original_sha256,
                    policy_sha256=binding.policy_sha256,
                    state=RequestState.COMPLETED.value,
                )
            )
        except SignatureRequest.DoesNotExist:
            raise SignatureLifecycleError(_ERROR) from None
        _verify_locked_request(
            request=request,
            binding=binding,
            frozen_policy=frozen_policy,
            page_count=page_count,
            key_provider=key_provider,
            verify_role_artifact=verify_role_artifact,
            document_source=document_source,
            verify_final_document=verify_final_document,
            require_unexpired=False,
            using=alias,
        )
        if apply_database_projection(event, alias) is not None:
            raise SignatureLifecycleError(_ERROR)

    return consume_next_candidate(schema=schema, apply_database_projection=apply, using=using)


def finalize_candidate_in_transaction(
    *,
    binding: FinalizationBinding,
    frozen_policy: SignaturePolicySnapshot,
    page_count: int,
    event_id: UUID,
    schema: str,
    key_provider: EvidenceKeyProvider,
    verify_role_artifact: Callable[[ExpectedRoleEvidence, ChallengeScope, bytes], None],
    document_source: PDFReadbackSource,
    verify_final_document: Callable[[FinalizationBinding, bytes, bytes], None],
    using: str = "default",
) -> UUID:
    """Guarded candidate entry point; authorization remains the caller's duty."""
    require_finalization_vault_ready(schema=schema, using=using)
    return _finalize_candidate_in_transaction(
        binding=binding,
        frozen_policy=frozen_policy,
        page_count=page_count,
        event_id=event_id,
        schema=schema,
        key_provider=key_provider,
        verify_role_artifact=verify_role_artifact,
        document_source=document_source,
        verify_final_document=verify_final_document,
        using=using,
    )


def consume_verified_finalization_candidate(
    *,
    schema: str,
    resolve_inputs: Callable[
        [OutboxCandidate, str],
        tuple[FinalizationBinding, PDFReadbackSource, SignaturePolicySnapshot, int],
    ],
    key_provider: EvidenceKeyProvider,
    verify_role_artifact: Callable[[ExpectedRoleEvidence, ChallengeScope, bytes], None],
    verify_final_document: Callable[[FinalizationBinding, bytes, bytes], None],
    apply_database_projection: Callable[[OutboxCandidate, str], None],
    using: str = "default",
) -> str | None:
    """Guard the consumer in the same transaction and alias as delivery."""
    with transaction.atomic(using=using):
        require_finalization_vault_ready(schema=schema, using=using)
        return _consume_verified_finalization_candidate(
            schema=schema,
            resolve_inputs=resolve_inputs,
            key_provider=key_provider,
            verify_role_artifact=verify_role_artifact,
            verify_final_document=verify_final_document,
            apply_database_projection=apply_database_projection,
            using=using,
        )
