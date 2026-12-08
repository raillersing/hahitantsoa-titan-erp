"""Real ORM and private-storage adapter tests with synthetic documents."""

from datetime import timedelta
from hashlib import sha256
from unittest.mock import Mock
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import connection
from django.utils import timezone

from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, UploadedAttachment
from apps.documents.pdf import build_pdf_artifact_storage_path
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.reservations.models import ReservationDraft
from apps.signatures.paper_scan import PaperScanReviewError
from apps.signatures.paper_scan_service import inspect_current_paper_scan

pytestmark = pytest.mark.django_db
ORIGINAL = b"%PDF-1.4\nsynthetic original\n%%EOF\n"
SCAN = b"%PDF-1.4\nsynthetic signed copy\n%%EOF\n"


def digest(data):
    return sha256(data).hexdigest()


@pytest.fixture
def actor():
    return get_user_model().objects.create_user(
        username="paper-review-operator", is_staff=True, is_superuser=True
    )


def fixture(settings, tmp_path, actor, scope="titan"):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row locks are required")
    settings.MEDIA_ROOT = tmp_path
    now = timezone.now()
    customer = Customer.objects.create(display_name="Synthetic test customer")
    fields = {
        "customer": customer,
        "start_at": now + timedelta(days=2),
        "end_at": now + timedelta(days=3),
    }
    if scope == "titan":
        dossier = ReservationDraft.objects.create(**fields)
        links = {"reservation_draft": dossier}
        key, kind = "titan.material_contract.v1", "material_contract"
    else:
        dossier = HahitantsoaEventDraft.objects.create(**fields)
        links = {"hahitantsoa_event_draft": dossier}
        key, kind = "hahitantsoa.contract.v1", "contract"
    doc = DocumentInstance.objects.create(
        customer=customer,
        business_scope=scope,
        template_key=key,
        document_type=kind,
        status="issued",
        pdf_generated_at=now,
        valid_until=now + timedelta(days=1),
        pdf_content_checksum=digest(ORIGINAL),
        **links,
    )
    doc.pdf_storage_path = build_pdf_artifact_storage_path(doc, digest(ORIGINAL))
    default_storage.save(doc.pdf_storage_path, ContentFile(ORIGINAL))
    doc.save(update_fields=["pdf_storage_path"])
    attachment = UploadedAttachment(
        customer=customer,
        category="Autre",
        content_type="application/pdf",
        original_name="scan.pdf",
        size_bytes=len(SCAN),
        sha256=digest(SCAN),
        created_by=actor,
        **links,
    )
    attachment.file.save("scan.pdf", ContentFile(SCAN), save=True)
    return (
        dossier,
        doc,
        attachment,
        {
            "actor": actor,
            "business_scope": scope,
            "dossier_id": dossier.pk,
            "document_id": doc.pk,
            "attachment_id": attachment.pk,
            "expected_pdf_sha256": digest(ORIGINAL),
            "expected_scan_sha256": digest(SCAN),
        },
    )


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_real_storage_preflight_is_read_only(settings, tmp_path, actor, scope):
    dossier, doc, attachment, args = fixture(settings, tmp_path, actor, scope)
    candidate = inspect_current_paper_scan(**args)
    assert candidate.business_scope == scope
    assert candidate.document_id == doc.pk
    assert candidate.attachment_id == attachment.pk
    assert candidate.scan.sha256_hex == digest(SCAN)
    dossier.refresh_from_db()
    assert dossier.contract_signed_at is None
    assert dossier.required_deposit_received_at is None
    assert dossier.status == "draft"


def test_deny_unprivileged_actor_before_querying_artifacts(settings, tmp_path, actor):
    _, _, _, args = fixture(settings, tmp_path, actor)
    args["actor"] = get_user_model().objects.create_user(username="paper-review-denied")
    with pytest.raises(PermissionDenied, match="paper_scan_access_denied"):
        inspect_current_paper_scan(**args)


def test_deny_revoked_actor_even_with_stale_instance(settings, tmp_path, actor):
    _, _, _, args = fixture(settings, tmp_path, actor)
    get_user_model().objects.filter(pk=actor.pk).update(is_active=False)
    with pytest.raises(PermissionDenied, match="paper_scan_access_denied"):
        inspect_current_paper_scan(**args)


@pytest.mark.parametrize(
    "field",
    ["dossier_id", "document_id", "attachment_id", "expected_pdf_sha256", "expected_scan_sha256"],
)
def test_reject_substitution(settings, tmp_path, actor, field):
    _, _, _, args = fixture(settings, tmp_path, actor)
    args[field] = "0" * 64 if field.endswith("sha256") else uuid4()
    with pytest.raises(PaperScanReviewError, match="paper_scan_review_invalid"):
        inspect_current_paper_scan(**args)


def test_reject_wrong_business_scope(settings, tmp_path, actor):
    _, _, _, args = fixture(settings, tmp_path, actor)
    args["business_scope"] = "hahitantsoa"
    with pytest.raises(PaperScanReviewError):
        inspect_current_paper_scan(**args)


def test_reject_soft_deleted_dossier(settings, tmp_path, actor):
    dossier, _, _, args = fixture(settings, tmp_path, actor)
    dossier.is_deleted = True
    dossier.save(update_fields=["is_deleted"])
    with pytest.raises(PaperScanReviewError):
        inspect_current_paper_scan(**args)


def test_reject_ambiguous_active_contracts(settings, tmp_path, actor):
    dossier, doc, _, args = fixture(settings, tmp_path, actor)
    DocumentInstance.objects.create(
        reservation_draft=dossier,
        customer_id=doc.customer_id,
        business_scope="titan",
        template_key=doc.template_key,
        document_type=doc.document_type,
        status="generated",
    )
    with pytest.raises(PaperScanReviewError):
        inspect_current_paper_scan(**args)


def test_reject_modified_storage_bytes(settings, tmp_path, actor):
    _, _, attachment, args = fixture(settings, tmp_path, actor)
    storage = attachment.file.storage
    name = attachment.file.name
    storage.delete(name)
    storage.save(name, ContentFile(b"%PDF-1.4\nchanged"))
    with pytest.raises(PaperScanReviewError):
        inspect_current_paper_scan(**args)


def test_reject_missing_original(settings, tmp_path, actor):
    _, doc, _, args = fixture(settings, tmp_path, actor)
    default_storage.delete(doc.pdf_storage_path)
    with pytest.raises(PaperScanReviewError):
        inspect_current_paper_scan(**args)


def test_reject_noncanonical_attachment_path(settings, tmp_path, actor):
    _, _, attachment, args = fixture(settings, tmp_path, actor)
    attachment.file.name = "foreign/scan.pdf"
    attachment.save(update_fields=["file"])
    with pytest.raises(PaperScanReviewError):
        inspect_current_paper_scan(**args)


@pytest.mark.parametrize("invalid", ["customer", "type", "expiry", "future_pdf"])
def test_invalid_metadata_never_opens_private_storage(
    settings, tmp_path, actor, invalid, monkeypatch
):
    _, doc, attachment, args = fixture(settings, tmp_path, actor)
    if invalid == "customer":
        attachment.customer = Customer.objects.create(display_name="Synthetic other customer")
        attachment.save(update_fields=["customer"])
    elif invalid == "type":
        attachment.content_type = "image/png"
        attachment.save(update_fields=["content_type"])
    elif invalid == "expiry":
        doc.valid_until = timezone.now() - timedelta(seconds=1)
        doc.save(update_fields=["valid_until"])
    else:
        doc.pdf_generated_at = timezone.now() + timedelta(days=1)
        doc.save(update_fields=["pdf_generated_at"])
    opened = Mock(side_effect=AssertionError("unexpected private read"))
    monkeypatch.setattr(type(default_storage._wrapped), "open", opened)
    with pytest.raises(PaperScanReviewError):
        inspect_current_paper_scan(**args)
    opened.assert_not_called()
