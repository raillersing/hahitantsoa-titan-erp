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
from django.db import connection, transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, UploadedAttachment
from apps.documents.pdf import build_pdf_artifact_storage_path
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.reservations.models import ReservationDraft
from apps.signatures.paper_scan import PaperScanReviewError
from apps.signatures.paper_scan_review import (
    PaperReviewChecks,
    paper_review_fingerprint,
    record_paper_review_observation,
)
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


def review_fixture(settings, tmp_path, actor, scope="titan"):
    dossier, doc, attachment, args = fixture(settings, tmp_path, actor, scope)
    reviewer = get_user_model().objects.create_user(
        username="paper-review-second-operator", is_staff=True
    )
    args["actor"] = reviewer
    candidate = inspect_current_paper_scan(**args)
    args.update(
        operation_id=uuid4(),
        reviewed_fingerprint=paper_review_fingerprint(candidate),
        checks=PaperReviewChecks(True, True, True, True),
        outcome="reviewed",
    )
    return dossier, doc, attachment, args


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_review_observation_is_idempotent_without_business_projection(
    settings, tmp_path, actor, scope
):
    dossier, doc, attachment, args = review_fixture(settings, tmp_path, actor, scope)
    event_id = record_paper_review_observation(**args)
    assert event_id == record_paper_review_observation(**args)
    event = AuditEvent.objects.get(pk=event_id)
    assert event.actor_id == args["actor"].pk
    assert event.target_id == str(doc.pk)
    assert event.metadata["attachment_id"] == str(attachment.pk)
    assert event.metadata["scan_sha256"] == digest(SCAN)
    assert event.metadata["outcome"] == "reviewed"
    dossier.refresh_from_db()
    assert dossier.contract_signed_at is None
    assert dossier.required_deposit_received_at is None
    assert dossier.status == "draft"


def test_reviewer_must_differ_from_uploader(settings, tmp_path, actor):
    _, _, _, args = review_fixture(settings, tmp_path, actor)
    args["actor"] = actor
    with pytest.raises(PermissionDenied, match="paper_scan_independent_reviewer_required"):
        record_paper_review_observation(**args)
    assert not AuditEvent.objects.filter(pk=args["operation_id"]).exists()


def test_review_rejects_missing_uploader_attribution(settings, tmp_path, actor):
    _, _, attachment, args = review_fixture(settings, tmp_path, actor)
    attachment.created_by = None
    attachment.save(update_fields=["created_by"])
    with pytest.raises(PermissionDenied):
        record_paper_review_observation(**args)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("reviewed_fingerprint", "0" * 64),
        ("checks", PaperReviewChecks(True, False, True, True)),
        ("checks", PaperReviewChecks(1, True, True, True)),
        ("outcome", "approved"),
        ("outcome", "rejected"),
        ("rejection_reason", "unreadable"),
        ("operation_id", None),
    ],
)
def test_review_rejects_invalid_observations(settings, tmp_path, actor, field, value):
    _, _, _, args = review_fixture(settings, tmp_path, actor)
    args[field] = value
    with pytest.raises(PaperScanReviewError):
        record_paper_review_observation(**args)
    assert not AuditEvent.objects.filter(action="titansign.paper_scan_review_observed").exists()


def test_rejection_is_observed_but_cannot_be_replaced_by_retry(settings, tmp_path, actor):
    _, _, _, args = review_fixture(settings, tmp_path, actor)
    args.update(
        checks=PaperReviewChecks(True, True, False, True),
        outcome="rejected",
        rejection_reason="signature_missing",
    )
    event_id = record_paper_review_observation(**args)
    assert AuditEvent.objects.get(pk=event_id).metadata["outcome"] == "rejected"
    args.update(
        checks=PaperReviewChecks(True, True, True, True),
        outcome="reviewed",
        rejection_reason="",
    )
    with pytest.raises(PaperScanReviewError):
        record_paper_review_observation(**args)
    assert AuditEvent.objects.get(pk=event_id).metadata["outcome"] == "rejected"


def test_review_journal_rolls_back_with_outer_transaction(settings, tmp_path, actor):
    _, _, _, args = review_fixture(settings, tmp_path, actor)
    with pytest.raises(RuntimeError, match="rollback"):
        with transaction.atomic():
            record_paper_review_observation(**args)
            raise RuntimeError("rollback")
    assert not AuditEvent.objects.filter(pk=args["operation_id"]).exists()


def test_review_rechecks_expiration_after_preview(settings, tmp_path, actor):
    _, doc, _, args = review_fixture(settings, tmp_path, actor)
    doc.valid_until = timezone.now() - timedelta(seconds=1)
    doc.save(update_fields=["valid_until"])
    with pytest.raises(PaperScanReviewError):
        record_paper_review_observation(**args)
    assert not AuditEvent.objects.filter(pk=args["operation_id"]).exists()


@pytest.mark.parametrize("field", ["valid_until", "pdf_generated_at", "uploader"])
def test_review_rejects_changed_metadata_after_preview(settings, tmp_path, actor, field):
    _, doc, attachment, args = review_fixture(settings, tmp_path, actor)
    if field == "uploader":
        attachment.created_by = get_user_model().objects.create_user(username="new-uploader")
        attachment.save(update_fields=["created_by"])
    else:
        setattr(doc, field, getattr(doc, field) - timedelta(minutes=1))
        doc.save(update_fields=[field])
    with pytest.raises(PaperScanReviewError):
        record_paper_review_observation(**args)
    assert not AuditEvent.objects.filter(pk=args["operation_id"]).exists()


@pytest.mark.parametrize(
    ("reason", "checks"),
    [
        ("unreadable", PaperReviewChecks(True, True, True, True)),
        ("missing_pages", PaperReviewChecks(True, False, True, True)),
        ("content_mismatch", PaperReviewChecks(False, True, True, True)),
        ("signature_missing", PaperReviewChecks(False, True, True, True)),
        ("identity_uncertain", PaperReviewChecks(False, True, True, True)),
    ],
)
def test_rejection_reason_must_match_declared_checks(settings, tmp_path, actor, reason, checks):
    _, _, _, args = review_fixture(settings, tmp_path, actor)
    args.update(outcome="rejected", rejection_reason=reason, checks=checks)
    with pytest.raises(PaperScanReviewError):
        record_paper_review_observation(**args)
    assert not AuditEvent.objects.filter(pk=args["operation_id"]).exists()


def test_review_rejects_non_user_actor(settings, tmp_path, actor):
    _, _, _, args = review_fixture(settings, tmp_path, actor)
    args["actor"] = object()
    with pytest.raises(PermissionDenied):
        record_paper_review_observation(**args)
