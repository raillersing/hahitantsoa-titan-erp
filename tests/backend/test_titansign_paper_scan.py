"""Synthetic metadata and streams only; no database writes or real signatures."""

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

import pytest

from apps.documents.models import DocumentInstance, UploadedAttachment
from apps.signatures.paper_scan import (
    MAX_SCAN_BYTES,
    PaperScanReviewError,
    prepare_paper_scan_review,
)

NOW = datetime(2026, 12, 8, 8, tzinfo=UTC)
ORIGINAL = b"%PDF-1.4\nsynthetic original\n%%EOF\n"
SCAN = b"%PDF-1.4\nsynthetic different scan\n%%EOF\n"


def digest(data):
    return sha256(data).hexdigest()


def fixture(scope="titan"):
    dossier_id = uuid4()
    customer_id = uuid4()
    if scope == "titan":
        key, kind = "titan.material_contract.v1", "material_contract"
        links = {"reservation_draft_id": dossier_id}
    else:
        key, kind = "hahitantsoa.contract.v1", "contract"
        links = {"hahitantsoa_event_draft_id": dossier_id}
    document = DocumentInstance(
        customer_id=customer_id,
        business_scope=scope,
        template_key=key,
        document_type=kind,
        status="issued",
        pdf_generated_at=NOW - timedelta(days=1),
        valid_until=NOW + timedelta(days=1),
        pdf_storage_path="synthetic/original.pdf",
        pdf_content_checksum=digest(ORIGINAL),
        **links,
    )
    attachment = UploadedAttachment(
        customer_id=customer_id,
        category="Autre",
        content_type="application/pdf",
        file="synthetic/scan.pdf",
        size_bytes=len(SCAN),
        sha256=digest(SCAN),
        **links,
    )
    return {
        "document": document,
        "attachment": attachment,
        "expected_document_id": document.pk,
        "expected_pdf_sha256": digest(ORIGINAL),
        "now": NOW,
        "original_stream": BytesIO(ORIGINAL),
        "scan_stream": BytesIO(SCAN),
    }


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_review_candidate_binds_exact_scope_and_bytes_without_writes(scope):
    args = fixture(scope)
    candidate = prepare_paper_scan_review(**args)
    assert candidate.business_scope == scope
    assert candidate.customer_id == args["document"].customer_id
    assert candidate.document_id == args["document"].pk
    assert candidate.attachment_id == args["attachment"].pk
    assert candidate.original.sha256_hex == digest(ORIGINAL)
    assert candidate.scan.sha256_hex == digest(SCAN)
    assert candidate.scan.size_bytes == len(SCAN)
    with pytest.raises(FrozenInstanceError):
        candidate.scan = candidate.original
    # pytest-django denies DB access without a marker; this must not write/read rows.
    assert args["document"]._state.adding
    assert args["attachment"]._state.adding


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", "voided"),
        ("status", "prepared"),
        ("valid_until", NOW),
        ("valid_until", NOW - timedelta(seconds=1)),
        ("valid_until", None),
        ("valid_until", NOW.replace(tzinfo=None)),
        ("pdf_storage_path", ""),
        ("pdf_generated_at", None),
        ("pdf_generated_at", NOW.replace(tzinfo=None)),
        ("pdf_generated_at", NOW + timedelta(seconds=1)),
        ("pdf_content_checksum", "0" * 64),
        ("template_key", "titan.proforma.v1"),
        ("document_type", "proforma"),
        ("customer_id", None),
        ("hahitantsoa_event_draft_id", uuid4()),
        ("reservation_draft_id", None),
    ],
)
def test_invalid_contract(field, value):
    args = fixture()
    setattr(args["document"], field, value)
    with pytest.raises(PaperScanReviewError):
        prepare_paper_scan_review(**args)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("is_deleted", True),
        ("deleted_at", NOW),
        ("category", "Justificatif paiement"),
        ("content_type", "image/jpeg"),
        ("file", ""),
        ("sha256", "0" * 64),
        ("size_bytes", 0),
        ("size_bytes", True),
        ("size_bytes", MAX_SCAN_BYTES + 1),
        ("size_bytes", len(SCAN) + 1),
        ("customer_id", uuid4()),
        ("reservation_draft_id", uuid4()),
        ("reservation_draft_id", None),
        ("hahitantsoa_event_draft_id", uuid4()),
    ],
)
def test_invalid_attachment(field, value):
    args = fixture()
    setattr(args["attachment"], field, value)
    with pytest.raises(PaperScanReviewError):
        prepare_paper_scan_review(**args)


def test_hahitantsoa_rejects_titan_attachment():
    args = fixture("hahitantsoa")
    args["attachment"] = fixture("titan")["attachment"]
    with pytest.raises(PaperScanReviewError):
        prepare_paper_scan_review(**args)


def test_wrong_expected_document():
    args = fixture()
    args["expected_document_id"] = uuid4()
    with pytest.raises(PaperScanReviewError):
        prepare_paper_scan_review(**args)


def test_naive_review_clock():
    args = fixture()
    args["now"] = NOW.replace(tzinfo=None)
    with pytest.raises(PaperScanReviewError):
        prepare_paper_scan_review(**args)


@pytest.mark.parametrize("stream", ["original_stream", "scan_stream"])
@pytest.mark.parametrize("contents", [b"", b"not a PDF", b"%PDF-1.4\nmodified"])
def test_rejects_unverified_bytes(stream, contents):
    args = fixture()
    args[stream] = BytesIO(contents)
    with pytest.raises(PaperScanReviewError):
        prepare_paper_scan_review(**args)


def test_rejects_unchanged_original_as_scan():
    args = fixture()
    args["attachment"].sha256 = digest(ORIGINAL)
    args["attachment"].size_bytes = len(ORIGINAL)
    args["scan_stream"] = BytesIO(ORIGINAL)
    with pytest.raises(PaperScanReviewError):
        prepare_paper_scan_review(**args)


def test_accepts_dossier_attachment_without_redundant_customer_link():
    args = fixture()
    args["attachment"].customer_id = None
    assert prepare_paper_scan_review(**args).customer_id == args["document"].customer_id
