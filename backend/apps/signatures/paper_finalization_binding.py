"""Canonical proof binding for reviewed paper scans and derived final PDFs.

The immutable reviewed scan digest is role evidence, not necessarily the final PDF
hash. This distinction prepares organizational sealing without changing historical
unsealed manifests. It does not itself authorize, seal, store or project a PDF.
"""

from __future__ import annotations

import re
from uuid import UUID, uuid5

from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    validate_finalization_binding,
)
from apps.signatures.lifecycle import SignatureLifecycleError

PAPER_SCAN_OUTBOX_NS = UUID("8d6e8f14-75de-41c8-8789-4c9df63b7a01")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ERROR = "signature_operational_finalization_invalid"


def build_paper_finalization_binding(
    *,
    tenant_id: UUID,
    request_id: UUID,
    revision_id: UUID,
    original_sha256: str,
    policy_sha256: str,
    review_id: UUID,
    scan_sha256: str,
    final_sha256: str,
    participants: tuple[tuple[UUID, str], ...],
) -> FinalizationBinding:
    """Bind an approved scan's evidence and the final artifact independently.

    Callers must obtain the reviewed scan and participants from trusted durable
    records, and verify private bytes and any required seal before projection.
    """
    if (
        not isinstance(review_id, UUID)
        or not review_id.int
        or not isinstance(scan_sha256, str)
        or not _DIGEST.fullmatch(scan_sha256)
        or scan_sha256 == original_sha256
        or type(participants) is not tuple
        or not 1 <= len(participants) <= 32
        or any(type(item) is not tuple or len(item) != 2 for item in participants)
    ):
        raise SignatureLifecycleError(_ERROR)
    roles = tuple(
        ExpectedRoleEvidence(
            participant_id=participant_id,
            role=role,
            evidence_id=(
                review_id
                if len(participants) == 1
                else uuid5(PAPER_SCAN_OUTBOX_NS, f"{review_id}:{participant_id}")
            ),
            manifest_sha256=scan_sha256,
            key_ref="paper_scan_review_v1",
        )
        for participant_id, role in participants
    )
    binding = FinalizationBinding(
        tenant_id=tenant_id,
        request_id=request_id,
        revision_id=revision_id,
        original_sha256=original_sha256,
        policy_sha256=policy_sha256,
        final_sha256=final_sha256,
        roles=roles,
    )
    validate_finalization_binding(binding)
    return binding


def paper_review_outbox_event_id(*, tenant_id: UUID, request_id: UUID, review_id: UUID) -> UUID:
    """Preserve the existing event identity formula for approved paper reviews."""
    if any(
        not isinstance(value, UUID) or not value.int for value in (tenant_id, request_id, review_id)
    ):
        raise SignatureLifecycleError(_ERROR)
    return uuid5(PAPER_SCAN_OUTBOX_NS, f"{tenant_id}:{request_id}:{review_id}")
