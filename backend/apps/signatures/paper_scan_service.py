"""Internal single-company preflight adapter, not a public signature service.

Lock the current dossier, contract and attachment before reading private bytes.
The current ERP's sensitive-write permission is required; this does not implement
future SaaS tenant authorization or a manual-review permission. No writes.
"""

from pathlib import PurePosixPath
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, SuspiciousFileOperation
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone

from apps.customers.models import Customer
from apps.documents.models import (
    DocumentInstance,
    DocumentInstanceStatus,
    UploadedAttachment,
    UploadedAttachmentCategory,
    uploaded_attachment_path,
)
from apps.documents.pdf import build_pdf_artifact_storage_path
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.identity.authorization import capabilities_for_persisted_actor
from apps.reservations.models import ReservationDraft
from apps.signatures.paper_scan import (
    MAX_SCAN_BYTES,
    PaperScanReviewCandidate,
    PaperScanReviewError,
    prepare_paper_scan_review,
)


def _require_actor(actor: object) -> None:
    if (
        not isinstance(actor, get_user_model())
        or actor.pk is None
        or not capabilities_for_persisted_actor(actor=actor).get("canSensitiveWrite")
    ):
        raise PermissionDenied("paper_scan_access_denied")


@transaction.atomic
def inspect_current_paper_scan(
    *,
    actor: object,
    business_scope: str,
    dossier_id: UUID,
    document_id: UUID,
    attachment_id: UUID,
    expected_pdf_sha256: str,
    expected_scan_sha256: str,
) -> PaperScanReviewCandidate:
    """Read server-owned artifacts only; return non-authoritative review metadata.

    The supplied IDs and hashes are consistency assertions, not access grants.
    This internal candidate is deliberately not mounted on an API. It is scoped
    to the existing single-company ERP. A new authorization and transaction-safe
    persistence boundary are required before an acceptance may be recorded.
    """
    _require_actor(actor)
    error = "paper_scan_review_invalid"
    if (
        transaction.get_connection().vendor != "postgresql"
        or any(
            not isinstance(value, UUID) or not value.int
            for value in (dossier_id, document_id, attachment_id)
        )
        or any(
            not isinstance(value, str)
            or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)
            for value in (expected_pdf_sha256, expected_scan_sha256)
        )
    ):
        raise PaperScanReviewError(error)

    if business_scope == "titan":
        model = ReservationDraft
        link = {"reservation_draft_id": dossier_id, "hahitantsoa_event_draft_id": None}
        template_key = "titan.material_contract.v1"
    elif business_scope == "hahitantsoa":
        model = HahitantsoaEventDraft
        link = {"reservation_draft_id": None, "hahitantsoa_event_draft_id": dossier_id}
        template_key = "hahitantsoa.contract.v1"
    else:
        raise PaperScanReviewError(error)

    try:
        # The existing business confirmation services lock the dossier first.
        dossier = model.objects.select_for_update().get(
            pk=dossier_id, is_deleted=False, status="draft"
        )
        if not Customer.objects.filter(
            pk=dossier.customer_id, is_deleted=False, is_active=True
        ).exists():
            raise PaperScanReviewError(error)

        # Reject ambiguous current contract selection rather than guess a revision.
        document = DocumentInstance.objects.select_for_update().get(
            template_key=template_key,
            status__in=(DocumentInstanceStatus.GENERATED, DocumentInstanceStatus.ISSUED),
            **link,
        )
        if (
            document.pk != document_id
            or document.customer_id != dossier.customer_id
            or document.business_scope != business_scope
            or document.pdf_content_checksum != expected_pdf_sha256
            or document.pdf_generated_at is None
            or timezone.is_naive(document.pdf_generated_at)
            or document.pdf_generated_at > timezone.now()
            or document.valid_until is None
            or timezone.is_naive(document.valid_until)
            or timezone.now() >= document.valid_until
            or document.pdf_storage_path
            != build_pdf_artifact_storage_path(document, expected_pdf_sha256)
        ):
            raise PaperScanReviewError(error)

        attachment = UploadedAttachment.objects.select_for_update().get(
            pk=attachment_id, is_deleted=False, **link
        )
        name = attachment.file.name
        if (
            not name
            or attachment.sha256 != expected_scan_sha256
            or attachment.deleted_at is not None
            or attachment.category != UploadedAttachmentCategory.OTHER
            or attachment.content_type != "application/pdf"
            or not 0 < attachment.size_bytes <= MAX_SCAN_BYTES
            or (
                attachment.customer_id is not None
                and attachment.customer_id != dossier.customer_id
            )
            or "\\" in name
            or PurePosixPath(name).is_absolute()
            or ".." in PurePosixPath(name).parts
            or name != uploaded_attachment_path(attachment, PurePosixPath(name).name)
        ):
            raise PaperScanReviewError(error)

        with (
            default_storage.open(document.pdf_storage_path, "rb") as original_stream,
            attachment.file.storage.open(name, "rb") as scan_stream,
        ):
            candidate = prepare_paper_scan_review(
                document=document,
                attachment=attachment,
                expected_document_id=document_id,
                expected_pdf_sha256=expected_pdf_sha256,
                now=timezone.now(),
                original_stream=original_stream,
                scan_stream=scan_stream,
            )
        if timezone.now() >= document.valid_until:
            raise PaperScanReviewError(error)
        _require_actor(actor)
        return candidate
    except (
        ReservationDraft.DoesNotExist,
        HahitantsoaEventDraft.DoesNotExist,
        DocumentInstance.DoesNotExist,
        DocumentInstance.MultipleObjectsReturned,
        UploadedAttachment.DoesNotExist,
        OSError,
        SuspiciousFileOperation,
    ):
        # Never expose private storage paths or object existence through errors.
        raise PaperScanReviewError(error) from None
