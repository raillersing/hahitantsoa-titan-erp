"""Internal paper review observation, not a validated signature or payment grant.

AuditEvent is the existing ERP journal, not an immutable evidence vault. A future
policy, protected review record, and atomic business projection remain required.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction

from apps.audit.models import AuditEvent
from apps.identity.authorization import capabilities_for_persisted_actor
from apps.signatures.paper_scan import PaperScanReviewCandidate, PaperScanReviewError
from apps.signatures.paper_scan_service import inspect_current_paper_scan

_ACTION = "titansign.paper_scan_review_observed"
_TARGET = "document_instance"
_REASONS = frozenset(
    {"unreadable", "missing_pages", "content_mismatch", "signature_missing", "identity_uncertain"}
)


@dataclass(frozen=True, slots=True)
class PaperReviewChecks:
    pages_complete: bool
    content_matches: bool
    signature_present: bool
    signer_checked: bool


def paper_review_fingerprint(candidate: PaperScanReviewCandidate) -> str:
    """Bind a displayed candidate to the exact dossier, document and scan bytes."""
    payload = [
        "titansign-paper-review-v2",
        candidate.business_scope,
        str(candidate.dossier_id),
        str(candidate.customer_id),
        str(candidate.document_id),
        str(candidate.attachment_id),
        candidate.generated_at.astimezone(UTC).isoformat(timespec="microseconds"),
        candidate.valid_until.astimezone(UTC).isoformat(timespec="microseconds"),
        candidate.uploader_id,
        candidate.original.sha256_hex,
        candidate.original.size_bytes,
        candidate.scan.sha256_hex,
        candidate.scan.size_bytes,
    ]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode("ascii")).hexdigest()


@transaction.atomic
def record_paper_review_observation(
    *,
    actor: object,
    operation_id: UUID,
    business_scope: str,
    dossier_id: UUID,
    document_id: UUID,
    attachment_id: UUID,
    expected_pdf_sha256: str,
    expected_scan_sha256: str,
    reviewed_fingerprint: str,
    checks: PaperReviewChecks,
    outcome: str,
    rejection_reason: str = "",
) -> UUID:
    """Revalidate and record an explicit operator observation in the ERP journal.

    Proposed conservative internal rule: a different employee from the uploader,
    with current sensitive-write AND audit capabilities. This is not a dedicated
    production review permission. The caller must not expose this as a public API.
    Human declarations do not establish cryptographic or legal verification.
    """
    error = "paper_scan_review_invalid"
    if not isinstance(operation_id, UUID) or not operation_id.int:
        raise PaperScanReviewError(error)
    if not isinstance(checks, PaperReviewChecks):
        raise PaperScanReviewError(error)
    values = (
        checks.pages_complete,
        checks.content_matches,
        checks.signature_present,
        checks.signer_checked,
    )
    if any(type(value) is not bool for value in values):
        raise PaperScanReviewError(error)
    if outcome == "reviewed":
        if not all(values) or rejection_reason != "":
            raise PaperScanReviewError(error)
    elif outcome == "rejected":
        if not isinstance(rejection_reason, str) or rejection_reason not in _REASONS:
            raise PaperScanReviewError(error)
        failed_check = {
            "missing_pages": checks.pages_complete,
            "content_mismatch": checks.content_matches,
            "signature_missing": checks.signature_present,
            "identity_uncertain": checks.signer_checked,
        }
        if all(values) or failed_check.get(rejection_reason, False):
            raise PaperScanReviewError(error)
    else:
        raise PaperScanReviewError(error)

    if not isinstance(actor, get_user_model()) or actor.pk is None:
        raise PermissionDenied("paper_scan_review_access_denied")
    capabilities = capabilities_for_persisted_actor(actor=actor)
    if not capabilities.get("canSensitiveWrite") or not capabilities.get("canViewAudit"):
        raise PermissionDenied("paper_scan_review_access_denied")

    # Nested atomic block retains its row locks until this outer transaction ends.
    candidate = inspect_current_paper_scan(
        actor=actor,
        business_scope=business_scope,
        dossier_id=dossier_id,
        document_id=document_id,
        attachment_id=attachment_id,
        expected_pdf_sha256=expected_pdf_sha256,
        expected_scan_sha256=expected_scan_sha256,
    )
    actor_id = actor.pk
    if candidate.uploader_id is None or candidate.uploader_id == actor_id:
        raise PermissionDenied("paper_scan_independent_reviewer_required")
    fingerprint = paper_review_fingerprint(candidate)
    if reviewed_fingerprint != fingerprint:
        raise PaperScanReviewError(error)
    capabilities = capabilities_for_persisted_actor(actor=actor)
    if not capabilities.get("canSensitiveWrite") or not capabilities.get("canViewAudit"):
        raise PermissionDenied("paper_scan_review_access_denied")

    metadata = {
        "version": 2,
        "method": "paper_scan",
        "business_scope": business_scope,
        "dossier_id": str(dossier_id),
        "attachment_id": str(attachment_id),
        "candidate_sha256": fingerprint,
        "uploader_id": candidate.uploader_id,
        "generated_at": candidate.generated_at.astimezone(UTC).isoformat(timespec="microseconds"),
        "valid_until": candidate.valid_until.astimezone(UTC).isoformat(timespec="microseconds"),
        "original_sha256": candidate.original.sha256_hex,
        "scan_sha256": candidate.scan.sha256_hex,
        "outcome": outcome,
        "rejection_reason": rejection_reason,
        "checks": {
            "pages_complete": checks.pages_complete,
            "content_matches": checks.content_matches,
            "signature_present": checks.signature_present,
            "signer_checked": checks.signer_checked,
        },
    }
    # Existing globally unique AuditEvent PK bounds retry duplication. A reused
    # operation ID with different actor, scope, decision or bytes is rejected.
    event, _created = AuditEvent.objects.get_or_create(
        pk=operation_id,
        defaults={
            "actor_id": actor_id,
            "action": _ACTION,
            "target_type": _TARGET,
            "target_id": str(document_id),
            "metadata": metadata,
        },
    )
    if (
        event.actor_id != actor_id
        or event.action != _ACTION
        or event.target_type != _TARGET
        or event.target_id != str(document_id)
        or event.metadata != metadata
    ):
        raise PaperScanReviewError(error)
    return event.pk
