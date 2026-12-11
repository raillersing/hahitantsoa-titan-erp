"""TS-019/020 operational finalization verification and idempotent projection contract.

Connects Core finalization (`FinalizationBinding` + `OutboxCandidate`) with the
frozen operational revision (`OperationalRevision`) and independent signed-PDF
verification without mutating ERP-SYNC tables directly.

When no ERP projection adapter is mounted by the owning business domain, this
module keeps the finalization explicitly `UNPROJECTED` rather than fabricating
stock, handover, payment, or invoice side effects.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from hashlib import sha256
from hmac import compare_digest
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_issuance import ROUTES
from apps.signatures.operational_revision_store import OperationalRevision
from apps.signatures.pdf_limits import (
    PDFLimitError,
    has_basic_pdf_envelope,
    resolve_pdf_limit,
)

if TYPE_CHECKING:
    from apps.signatures.finalization_transaction import FinalizationBinding
    from apps.signatures.outbox_store import OutboxCandidate


class _RoleEvidenceLike(Protocol):
    participant_id: UUID


class _FinalizationBindingLike(Protocol):
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    original_sha256: str
    policy_sha256: str
    final_sha256: str
    roles: tuple[_RoleEvidenceLike, ...]


class _OutboxCandidateLike(Protocol):
    event_id: UUID
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    original_sha256: str
    final_sha256: str
    manifest_sha256: str


_ERROR = "signature_operational_finalization_invalid"
_CONFLICT_ERROR = "signature_operational_finalization_conflict"
_DIGEST = re.compile(r"[0-9a-f]{64}")


class ProjectionStatus(StrEnum):
    PROJECTED = "projected"
    UNPROJECTED = "unprojected"


@dataclass(frozen=True, slots=True)
class OperationalFinalizationReceipt:
    tenant_id: UUID
    activity: str
    dossier_id: UUID
    document_id: UUID
    revision_id: UUID
    event_id: UUID | None
    template_key: str
    application_id: UUID | None
    request_id: UUID
    policy_sha256: str
    original_pdf_sha256: str
    signed_pdf_sha256: str
    participant_ids: tuple[UUID, ...]
    outbox_event_id: UUID
    projection_status: ProjectionStatus
    projection_reason: str | None = None


def _fail(code: str = _ERROR) -> None:
    raise SignatureLifecycleError(code)


def _valid_uuid(value: object) -> bool:
    return isinstance(value, UUID) and value.int != 0


def _valid_digest(value: object) -> bool:
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


def verify_operational_finalization_binding(
    *,
    revision: OperationalRevision,
    binding: FinalizationBinding | _FinalizationBindingLike,
    candidate: OutboxCandidate | _OutboxCandidateLike,
    signed_pdf_bytes: bytes,
    verify_signed_pdf: Callable[
        [bytes, bytes, OperationalRevision, FinalizationBinding | _FinalizationBindingLike], None
    ],
    tenant_max_pdf_bytes: int | None = None,
) -> OperationalFinalizationReceipt:
    """Verify exact binding between frozen operational revision, Core finalization, and signed PDF.

    `verify_signed_pdf` must be an independent server-side verifier (never a
    client boolean or callback payload). Raises `SignatureLifecycleError` on
    any mismatch, corrupted envelope, size breach, or verifier rejection.
    """
    required_binding_attrs = (
        "tenant_id",
        "request_id",
        "revision_id",
        "original_sha256",
        "policy_sha256",
        "final_sha256",
        "roles",
    )
    required_candidate_attrs = (
        "event_id",
        "tenant_id",
        "request_id",
        "revision_id",
        "original_sha256",
        "final_sha256",
        "manifest_sha256",
    )
    if (
        not isinstance(revision, OperationalRevision)
        or not all(hasattr(binding, attr) for attr in required_binding_attrs)
        or not all(hasattr(candidate, attr) for attr in required_candidate_attrs)
        or not callable(verify_signed_pdf)
    ):
        _fail()

    target = revision.target
    route = ROUTES.get(revision.template_key)
    if route is None or target.activity not in {"titan", "hahitantsoa"}:
        _fail()
    if route.activity != "shared" and route.activity != target.activity:
        _fail()
    if route.operation is not None and not _valid_uuid(target.event_id):
        _fail()
    if route.operation is None and target.event_id is not None:
        _fail()
    if revision.application_id is not None and not _valid_uuid(revision.application_id):
        _fail()
    if any(
        not _valid_uuid(v)
        for v in (
            target.tenant_id,
            target.dossier_id,
            target.document_id,
            target.revision_id,
            binding.tenant_id,
            binding.request_id,
            binding.revision_id,
            candidate.event_id,
            candidate.tenant_id,
            candidate.request_id,
            candidate.revision_id,
        )
    ):
        _fail()

    # Exact cross-boundary identity binding across revision, finalization, and outbox.
    if (
        target.tenant_id != binding.tenant_id
        or target.tenant_id != candidate.tenant_id
        or target.revision_id != binding.revision_id
        or target.revision_id != candidate.revision_id
        or binding.request_id != candidate.request_id
    ):
        _fail()

    if any(
        not _valid_digest(d)
        for d in (
            revision.pdf_sha256,
            binding.original_sha256,
            binding.final_sha256,
            binding.policy_sha256,
            candidate.original_sha256,
            candidate.final_sha256,
            candidate.manifest_sha256,
        )
    ):
        _fail()

    if (
        not compare_digest(revision.pdf_sha256, binding.original_sha256)
        or not compare_digest(revision.pdf_sha256, candidate.original_sha256)
        or not compare_digest(binding.final_sha256, candidate.final_sha256)
        or compare_digest(binding.original_sha256, binding.final_sha256)
    ):
        _fail()

    if type(binding.roles) is not tuple or not binding.roles:
        _fail()
    participant_ids = tuple(role.participant_id for role in binding.roles)
    if len(set(participant_ids)) != len(participant_ids) or any(
        not _valid_uuid(pid) for pid in participant_ids
    ):
        _fail()

    try:
        limit = resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
    except PDFLimitError:
        _fail("signature_pdf_limit_invalid")

    if (
        type(revision.pdf_bytes) is not bytes
        or not 0 < len(revision.pdf_bytes) <= limit
        or not compare_digest(sha256(revision.pdf_bytes).hexdigest(), revision.pdf_sha256)
        or not has_basic_pdf_envelope(revision.pdf_bytes)
    ):
        _fail()

    if (
        type(signed_pdf_bytes) is not bytes
        or not 0 < len(signed_pdf_bytes) <= limit
        or not compare_digest(sha256(signed_pdf_bytes).hexdigest(), binding.final_sha256)
        or not has_basic_pdf_envelope(signed_pdf_bytes)
    ):
        _fail()

    try:
        verify_signed_pdf(revision.pdf_bytes, signed_pdf_bytes, revision, binding)
    except SignatureLifecycleError:
        raise
    except Exception:
        _fail()

    return OperationalFinalizationReceipt(
        tenant_id=target.tenant_id,
        activity=target.activity,
        dossier_id=target.dossier_id,
        document_id=target.document_id,
        revision_id=target.revision_id,
        event_id=target.event_id,
        template_key=revision.template_key,
        application_id=revision.application_id,
        request_id=binding.request_id,
        policy_sha256=binding.policy_sha256,
        original_pdf_sha256=revision.pdf_sha256,
        signed_pdf_sha256=binding.final_sha256,
        participant_ids=participant_ids,
        outbox_event_id=candidate.event_id,
        projection_status=ProjectionStatus.UNPROJECTED,
        projection_reason="verification_only",
    )


def consume_operational_outbox_projection(
    *,
    revision: OperationalRevision,
    binding: FinalizationBinding | _FinalizationBindingLike,
    candidate: OutboxCandidate | _OutboxCandidateLike,
    signed_pdf_bytes: bytes,
    verify_signed_pdf: Callable[
        [bytes, bytes, OperationalRevision, FinalizationBinding | _FinalizationBindingLike], None
    ],
    load_existing_receipt: Callable[[UUID, UUID], OperationalFinalizationReceipt | None],
    save_receipt: Callable[[OperationalFinalizationReceipt], None],
    apply_erp_projection: Callable[[OperationalFinalizationReceipt], None] | None = None,
    tenant_max_pdf_bytes: int | None = None,
) -> OperationalFinalizationReceipt:
    """Idempotently consume a verified operational finalization outbox candidate.

    - Re-verifies all cryptographic and identity bindings before any projection.
    - If an identical receipt already exists for `(tenant_id, outbox_event_id)`,
      returns it idempotently without re-invoking `apply_erp_projection`.
    - If an existing receipt for `(tenant_id, outbox_event_id)` differs on any
      cryptographic or target field, fails closed with conflict error.
    - If `apply_erp_projection` is `None`, persists and returns an explicit
      `ProjectionStatus.UNPROJECTED` receipt with zero ERP business side effect.
    """
    if not callable(load_existing_receipt) or not callable(save_receipt):
        _fail()
    if apply_erp_projection is not None and not callable(apply_erp_projection):
        _fail()

    verified = verify_operational_finalization_binding(
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=signed_pdf_bytes,
        verify_signed_pdf=verify_signed_pdf,
        tenant_max_pdf_bytes=tenant_max_pdf_bytes,
    )

    existing = load_existing_receipt(verified.tenant_id, verified.outbox_event_id)
    if existing is not None:
        if not isinstance(existing, OperationalFinalizationReceipt):
            _fail(_CONFLICT_ERROR)
        same_identity = (
            existing.tenant_id == verified.tenant_id
            and existing.activity == verified.activity
            and existing.dossier_id == verified.dossier_id
            and existing.document_id == verified.document_id
            and existing.revision_id == verified.revision_id
            and existing.event_id == verified.event_id
            and existing.template_key == verified.template_key
            and existing.application_id == verified.application_id
            and existing.request_id == verified.request_id
            and compare_digest(existing.policy_sha256, verified.policy_sha256)
            and compare_digest(existing.original_pdf_sha256, verified.original_pdf_sha256)
            and compare_digest(existing.signed_pdf_sha256, verified.signed_pdf_sha256)
            and existing.participant_ids == verified.participant_ids
            and existing.outbox_event_id == verified.outbox_event_id
        )
        if not same_identity:
            _fail(_CONFLICT_ERROR)
        if existing.projection_status is ProjectionStatus.PROJECTED or apply_erp_projection is None:
            return existing

    if apply_erp_projection is None:
        unprojected = replace(
            verified,
            projection_status=ProjectionStatus.UNPROJECTED,
            projection_reason="erp_projection_adapter_unavailable",
        )
        save_receipt(unprojected)
        return unprojected

    projected = replace(
        verified,
        projection_status=ProjectionStatus.PROJECTED,
        projection_reason=None,
    )
    apply_erp_projection(projected)
    save_receipt(projected)
    return projected
