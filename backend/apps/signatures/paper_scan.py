"""Preparatory paper-scan review for Titan and Hahitantsoa contracts.

This is not a signature, acceptance decision, or authorization service.
The caller must authorize the actor and load current, locked, scoped rows and
private streams from server-owned references. No writes, storage, or projections.
"""

from dataclasses import dataclass
from datetime import datetime
from hmac import compare_digest
from typing import BinaryIO
from uuid import UUID

from django.utils.timezone import is_aware

from apps.documents.models import (
    DocumentInstance,
    DocumentInstanceStatus,
    UploadedAttachment,
    UploadedAttachmentCategory,
)
from apps.documents.revision_integrity import (
    ArtifactFingerprint,
    fingerprint_artifact,
    verify_artifact,
)

# Match the existing attachment intake limit; original PDFs have a separate cap.
MAX_SCAN_BYTES = 10 * 1024 * 1024
MAX_ORIGINAL_BYTES = 16 * 1024 * 1024

_CONTRACTS = {
    "titan": ("titan.material_contract.v1", "material_contract"),
    "hahitantsoa": ("hahitantsoa.contract.v1", "contract"),
}


class PaperScanReviewError(ValueError):
    """The candidate cannot enter manual review."""


@dataclass(frozen=True, slots=True)
class PaperScanReviewCandidate:
    business_scope: str
    dossier_id: UUID
    customer_id: UUID
    document_id: UUID
    attachment_id: UUID
    generated_at: datetime
    valid_until: datetime
    uploader_id: int | None
    original: ArtifactFingerprint
    scan: ArtifactFingerprint


def _reject() -> PaperScanReviewError:
    return PaperScanReviewError("paper_scan_review_invalid")


def _uuid(value: object) -> bool:
    return isinstance(value, UUID) and value.int != 0


def _digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _require_pdf_header(stream: BinaryIO) -> None:
    # Header is only a format precheck, not structural validation or malware scanning.
    if stream.seek(0) != 0 or stream.read(5) != b"%PDF-" or stream.seek(0) != 0:
        raise _reject()


def prepare_paper_scan_review(
    *,
    document: DocumentInstance,
    attachment: UploadedAttachment,
    expected_document_id: UUID,
    expected_pdf_sha256: str,
    now: datetime,
    original_stream: BinaryIO,
    scan_stream: BinaryIO,
) -> PaperScanReviewCandidate:
    """Validate scope and byte integrity before a separate manual review.

    A PDF header and matching hashes cannot establish authenticity, completeness
    of pages, handwritten signature validity or equivalence to the original.
    The streams must belong to the exact locked rows, not arbitrary uploads.
    Reject expired contracts; recheck all facts again at any later acceptance.
    """
    if not all(
        _uuid(value)
        for value in (document.pk, attachment.pk, expected_document_id, document.customer_id)
    ):
        raise _reject()
    if (
        document.pk != expected_document_id
        or not _digest(expected_pdf_sha256)
        or document.pdf_content_checksum != expected_pdf_sha256
        or not document.pdf_storage_path
        or not isinstance(document.pdf_generated_at, datetime)
        or not is_aware(document.pdf_generated_at)
        or document.status not in (DocumentInstanceStatus.GENERATED, DocumentInstanceStatus.ISSUED)
        or not isinstance(now, datetime)
        or not is_aware(now)
        or not isinstance(document.valid_until, datetime)
        or not is_aware(document.valid_until)
        or not document.pdf_generated_at <= now < document.valid_until
    ):
        raise _reject()

    scope = document.business_scope
    if _CONTRACTS.get(scope) != (document.template_key, document.document_type):
        raise _reject()
    if scope == "titan":
        dossier_id = document.reservation_draft_id
        if (
            document.hahitantsoa_event_draft_id is not None
            or attachment.hahitantsoa_event_draft_id is not None
            or attachment.reservation_draft_id != dossier_id
        ):
            raise _reject()
    else:
        dossier_id = document.hahitantsoa_event_draft_id
        if (
            document.reservation_draft_id is not None
            or attachment.reservation_draft_id is not None
            or attachment.hahitantsoa_event_draft_id != dossier_id
        ):
            raise _reject()
    if not _uuid(dossier_id):
        raise _reject()

    # Reuse generic private attachment intake without changing the category schema.
    # A dedicated paper-scan category and retention policy remain future work.
    if (
        attachment.is_deleted is not False
        or attachment.deleted_at is not None
        or attachment.category != UploadedAttachmentCategory.OTHER
        or attachment.content_type != "application/pdf"
        or not attachment.file.name
        or (attachment.customer_id is not None and attachment.customer_id != document.customer_id)
        or not _digest(attachment.sha256)
        or type(attachment.size_bytes) is not int
        or not 0 < attachment.size_bytes <= MAX_SCAN_BYTES
        or original_stream is scan_stream
    ):
        raise _reject()

    try:
        _require_pdf_header(original_stream)
        original = fingerprint_artifact(original_stream, max_bytes=MAX_ORIGINAL_BYTES)
        if not compare_digest(original.sha256_hex, expected_pdf_sha256):
            raise _reject()
        _require_pdf_header(scan_stream)
        scan = verify_artifact(
            scan_stream,
            expected=ArtifactFingerprint(
                sha256_hex=attachment.sha256,
                size_bytes=attachment.size_bytes,
            ),
            max_bytes=MAX_SCAN_BYTES,
        )
    except (OSError, ValueError) as error:
        raise _reject() from error

    # An unchanged original is not evidence that a new paper artifact was scanned.
    if compare_digest(original.sha256_hex, scan.sha256_hex):
        raise _reject()

    return PaperScanReviewCandidate(
        business_scope=scope,
        dossier_id=dossier_id,
        customer_id=document.customer_id,
        document_id=document.pk,
        attachment_id=attachment.pk,
        generated_at=document.pdf_generated_at,
        valid_until=document.valid_until,
        uploader_id=attachment.created_by_id,
        original=original,
        scan=scan,
    )
