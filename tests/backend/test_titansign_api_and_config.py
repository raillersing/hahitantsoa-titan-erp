"""Tests for TitanSign fail-closed runtime config, AppConfig, and DRF API views."""

from __future__ import annotations

import json
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.test import override_settings
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.signatures.api_views import (
    AuthorizedPDFDownloadDTO,
    AuthorizedPDFDownloadView,
    DossierEvidenceHistoryView,
    DossierSignatureContextView,
    InvalidateObsoleteRequestsView,
    IssuedRequestDTO,
    IssueOperationalSignatureRequestView,
    PaperScanReviewDTO,
    PaperScanReviewView,
    PaperScanUploadView,
    TitanSignStatusView,
    UploadedPaperScanDTO,
    VerifiedPDFMetadataDTO,
    VerifiedSignedPDFMetadataView,
)
from apps.signatures.apps import SignaturesConfig
from apps.signatures.config import (
    is_employee_capture_enabled,
    is_experimental_biometrics_enabled,
    is_external_provider_enabled,
    is_paper_scan_enabled,
    is_physical_wacom_enabled,
    is_saas_enabled,
    is_titansign_enabled,
    titansign_runtime_flags,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.urls import build_signature_urlpatterns

_SAMPLE_ORIG_PDF = b"%PDF-1.7\noriginal-contract-bytes\n%%EOF\n"
_SAMPLE_SIGNED_PDF = b"%PDF-1.7\nsigned-paper-scan-bytes\n%%EOF\n"


def _auth_user(user_id: int = 42):
    return SimpleNamespace(id=user_id, pk=user_id, is_authenticated=True, is_active=True)


def _json_post(factory: APIRequestFactory, path: str, payload: dict, *, user):
    raw = json.dumps(payload).encode("utf-8")
    req = factory.post(
        path,
        data=raw,
        content_type="application/json",
        CONTENT_LENGTH=str(len(raw)),
    )
    force_authenticate(req, user=user)
    return req


def _pdf_post(factory: APIRequestFactory, path: str, pdf_bytes: bytes, *, user):
    req = factory.post(
        path,
        data=pdf_bytes,
        content_type="application/pdf",
        CONTENT_LENGTH=str(len(pdf_bytes)),
    )
    force_authenticate(req, user=user)
    return req


class _FakeCommercialGateway:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.fail_code: str | None = None

    def _maybe_fail(self):
        if self.fail_code is not None:
            raise SignatureLifecycleError(self.fail_code)

    def issue_request(
        self, *, actor, activity, dossier_id, document_id, revision_id, event_id
    ) -> IssuedRequestDTO:
        self._maybe_fail()
        self.calls.append(("issue_request", {"activity": activity, "revision_id": revision_id}))
        return IssuedRequestDTO(
            request_id=uuid4(),
            revision_id=revision_id,
            document_sha256=sha256(_SAMPLE_ORIG_PDF).hexdigest(),
            policy_sha256="b" * 64,
            state="ready",
            expires_at_iso="2026-12-31T23:59:59+00:00",
        )

    def invalidate_obsolete(
        self, *, actor, activity, dossier_id, current_revision_id, superseded_revision_ids
    ) -> tuple[UUID, ...]:
        self._maybe_fail()
        self.calls.append(("invalidate_obsolete", {"count": len(superseded_revision_ids)}))
        return (uuid4(),)

    def upload_paper_scan(
        self, *, actor, request_id, pdf_bytes, scan_sha256, scan_size_bytes
    ) -> UploadedPaperScanDTO:
        self._maybe_fail()
        assert sha256(pdf_bytes).hexdigest() == scan_sha256
        assert len(pdf_bytes) == scan_size_bytes
        self.calls.append(("upload_paper_scan", {"request_id": request_id, "sha": scan_sha256}))
        return UploadedPaperScanDTO(
            scan_id=uuid4(),
            scan_sha256=scan_sha256,
            scan_size_bytes=scan_size_bytes,
            status="pending_review",
        )

    def review_paper_scan(
        self, *, actor, request_id, scan_id, decision, note
    ) -> PaperScanReviewDTO:
        self._maybe_fail()
        self.calls.append(("review_paper_scan", {"decision": decision}))
        return PaperScanReviewDTO(
            request_id=request_id,
            review_id=uuid4(),
            decision=decision,
            projection_status="projected" if decision == "approved" else "unprojected",
        )

    def dossier_history(self, *, actor, activity, dossier_id) -> list[dict[str, object]]:
        self._maybe_fail()
        return [{"activity": activity, "dossier_id": str(dossier_id), "status": "projected"}]

    def dossier_context(self, *, actor, activity, dossier_id) -> dict[str, object]:
        self._maybe_fail()
        return {
            "activity": activity,
            "dossier_id": str(dossier_id),
            "document_id": None,
            "document_type": None,
            "template_key": None,
            "document_sha256": None,
            "revision_id": None,
            "event_id": None,
            "active_request": None,
            "participants": [],
            "latest_paper_scan": None,
            "history": [],
            "capabilities": {"can_issue": True, "can_review_scan": True, "can_capture": True},
        }

    def verified_pdf_metadata(self, *, actor, request_id) -> VerifiedPDFMetadataDTO:
        self._maybe_fail()
        return VerifiedPDFMetadataDTO(
            request_id=request_id,
            revision_id=uuid4(),
            original_pdf_sha256=sha256(_SAMPLE_ORIG_PDF).hexdigest(),
            signed_pdf_sha256=sha256(_SAMPLE_SIGNED_PDF).hexdigest(),
            pades_verified=True,
            pades_reason="ok",
        )

    def read_authorized_pdf(self, *, actor, request_id, kind) -> AuthorizedPDFDownloadDTO:
        self._maybe_fail()
        raw = _SAMPLE_ORIG_PDF if kind == "original" else _SAMPLE_SIGNED_PDF
        return AuthorizedPDFDownloadDTO(
            pdf_bytes=raw,
            sha256_hex=sha256(raw).hexdigest(),
            filename=f"titansign-{kind}.pdf",
        )


def test_config_flags_off_by_default_and_restricted_capabilities_hard_locked():
    assert SignaturesConfig.name == "apps.signatures"
    assert SignaturesConfig.label == "signatures"

    assert is_titansign_enabled() is False
    assert is_employee_capture_enabled() is False
    assert is_paper_scan_enabled() is False
    assert is_physical_wacom_enabled() is False
    assert is_external_provider_enabled() is False
    assert is_experimental_biometrics_enabled() is False
    assert is_saas_enabled() is False

    with override_settings(
        TITANSIGN_ENABLED=True,
        TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True,
        TITANSIGN_PAPER_SCAN_ENABLED=True,
    ):
        flags = titansign_runtime_flags()
        assert flags == {
            "titansign_enabled": True,
            "employee_capture_enabled": True,
            "paper_scan_enabled": True,
            "pades_seal_enabled": False,
            "pades_seal_required": False,
            "pades_is_test_pki": True,
            "remote_signing_enabled": False,
            "physical_wacom_enabled": False,
            "external_provider_enabled": False,
            "experimental_biometrics_enabled": False,
            "saas_enabled": False,
        }


def test_api_views_fail_closed_when_disabled_or_unauthenticated():
    factory = APIRequestFactory()
    user = _auth_user()
    gateway = _FakeCommercialGateway()

    unauth = factory.get("/api/v1/signatures/status/")
    res_unauth = TitanSignStatusView.as_view()(unauth)
    assert res_unauth.status_code == 403
    assert res_unauth["Cache-Control"] == "no-store, private"

    req_status = factory.get("/api/v1/signatures/status/")
    force_authenticate(req_status, user=user)
    res_status = TitanSignStatusView.as_view()(req_status)
    assert res_status.status_code == 503
    assert res_status.data == {"code": "signature_unavailable"}

    req_dl = factory.get(f"/api/v1/signatures/requests/{uuid4()}/pdf/signed/")
    force_authenticate(req_dl, user=user)
    res_dl = AuthorizedPDFDownloadView.as_view(gateway=gateway)(
        req_dl, request_id=uuid4(), kind="signed"
    )
    assert res_dl.status_code == 503
    assert gateway.calls == []


@override_settings(TITANSIGN_ENABLED=True, TITANSIGN_PAPER_SCAN_ENABLED=True)
def test_api_views_happy_paths_real_pdf_upload_and_error_mappings():
    factory = APIRequestFactory()
    user = _auth_user()
    gateway = _FakeCommercialGateway()

    # 1. Status
    req_status = factory.get("/api/v1/signatures/status/")
    force_authenticate(req_status, user=user)
    res_status = TitanSignStatusView.as_view()(req_status)
    assert res_status.status_code == 200
    assert res_status.data["flags"]["titansign_enabled"] is True
    assert res_status["Cache-Control"] == "no-store, private"

    # 2. Issue request
    rev_id = uuid4()
    req_issue = _json_post(
        factory,
        "/api/v1/signatures/requests/issue/",
        {
            "activity": "hahitantsoa",
            "dossier_id": str(uuid4()),
            "document_id": str(uuid4()),
            "revision_id": str(rev_id),
        },
        user=user,
    )
    res_issue = IssueOperationalSignatureRequestView.as_view(gateway=gateway)(req_issue)
    assert res_issue.status_code == 201
    assert res_issue.data["revision_id"] == str(rev_id)

    # 3. Invalidate obsolete
    req_inv = _json_post(
        factory,
        "/api/v1/signatures/requests/invalidate-obsolete/",
        {
            "activity": "titan",
            "dossier_id": str(uuid4()),
            "current_revision_id": str(uuid4()),
            "superseded_revision_ids": [str(uuid4())],
        },
        user=user,
    )
    res_inv = InvalidateObsoleteRequestsView.as_view(gateway=gateway)(req_inv)
    assert res_inv.status_code == 200
    assert len(res_inv.data["cancelled_request_ids"]) == 1

    # 4. Paper scan upload MUST reject client-sent JSON digest (415) & non-PDF bytes (400)
    request_id = uuid4()
    res_json_rejected = PaperScanUploadView.as_view(gateway=gateway)(
        _json_post(
            factory,
            f"/api/v1/signatures/requests/{request_id}/paper-scan/upload/",
            {"scan_sha256": "d" * 64, "scan_size_bytes": 1024},
            user=user,
        ),
        request_id=request_id,
    )
    assert res_json_rejected.status_code == 415

    res_corrupt_pdf = PaperScanUploadView.as_view(gateway=gateway)(
        _pdf_post(
            factory,
            f"/api/v1/signatures/requests/{request_id}/paper-scan/upload/",
            b"NOT-A-PDF-AT-ALL",
            user=user,
        ),
        request_id=request_id,
    )
    assert res_corrupt_pdf.status_code == 400
    assert res_corrupt_pdf.data == {"code": "signature_invalid_pdf"}

    # Real application/pdf upload -> server computes exact SHA-256
    res_upload = PaperScanUploadView.as_view(gateway=gateway)(
        _pdf_post(
            factory,
            f"/api/v1/signatures/requests/{request_id}/paper-scan/upload/",
            _SAMPLE_SIGNED_PDF,
            user=user,
        ),
        request_id=request_id,
    )
    assert res_upload.status_code == 201
    assert res_upload.data["status"] == "pending_review"
    assert res_upload.data["scan_sha256"] == sha256(_SAMPLE_SIGNED_PDF).hexdigest()
    assert res_upload.data["scan_size_bytes"] == len(_SAMPLE_SIGNED_PDF)

    # 5. Paper scan independent review
    req_review = _json_post(
        factory,
        f"/api/v1/signatures/requests/{request_id}/paper-scan/review/",
        {"scan_id": res_upload.data["scan_id"], "decision": "approved", "note": "Verified wet ink"},
        user=user,
    )
    res_review = PaperScanReviewView.as_view(gateway=gateway)(req_review, request_id=request_id)
    assert res_review.status_code == 200
    assert res_review.data["projection_status"] == "projected"

    # 6. Self-review forbidden -> 403; obsolete revision -> 409
    gateway.fail_code = "signature_paper_scan_self_review_forbidden"
    res_self = PaperScanReviewView.as_view(gateway=gateway)(
        _json_post(
            factory,
            f"/api/v1/signatures/requests/{request_id}/paper-scan/review/",
            {"scan_id": str(uuid4()), "decision": "approved", "note": "self"},
            user=user,
        ),
        request_id=request_id,
    )
    assert res_self.status_code == 403

    gateway.fail_code = "signature_revision_obsolete"
    res_obs = IssueOperationalSignatureRequestView.as_view(gateway=gateway)(
        _json_post(
            factory,
            "/api/v1/signatures/requests/issue/",
            {
                "activity": "titan",
                "dossier_id": str(uuid4()),
                "document_id": str(uuid4()),
                "revision_id": str(uuid4()),
            },
            user=user,
        )
    )
    assert res_obs.status_code == 409
    assert res_obs.data == {"code": "signature_revision_obsolete"}

    # 7. History, verified PDF metadata, and authorized private PDF download (original & signed)
    gateway.fail_code = None
    dossier_id = uuid4()
    req_hist = factory.get(f"/api/v1/signatures/dossiers/titan/{dossier_id}/history/")
    force_authenticate(req_hist, user=user)
    res_hist = DossierEvidenceHistoryView.as_view(gateway=gateway)(
        req_hist, activity="titan", dossier_id=dossier_id
    )
    assert res_hist.status_code == 200
    assert len(res_hist.data["entries"]) == 1

    req_pdf = factory.get(f"/api/v1/signatures/requests/{request_id}/verified-pdf/")
    force_authenticate(req_pdf, user=user)
    res_pdf = VerifiedSignedPDFMetadataView.as_view(gateway=gateway)(req_pdf, request_id=request_id)
    assert res_pdf.status_code == 200
    assert res_pdf.data["pades_verified"] is True

    for kind, expected_bytes in (("original", _SAMPLE_ORIG_PDF), ("signed", _SAMPLE_SIGNED_PDF)):
        req_dl = factory.get(f"/api/v1/signatures/requests/{request_id}/pdf/{kind}/")
        force_authenticate(req_dl, user=user)
        res_dl = AuthorizedPDFDownloadView.as_view(gateway=gateway)(
            req_dl, request_id=request_id, kind=kind
        )
        assert res_dl.status_code == 200
        assert res_dl["Content-Type"] == "application/pdf"
        assert res_dl["Cache-Control"] == "no-store, private"
        assert res_dl["X-Content-Type-Options"] == "nosniff"
        assert res_dl["X-TitanSign-PDF-SHA256"] == sha256(expected_bytes).hexdigest()
        assert res_dl.content == expected_bytes

    req_ctx = factory.get(f"/api/v1/signatures/dossiers/titan/{dossier_id}/context/")
    force_authenticate(req_ctx, user=user)
    res_ctx = DossierSignatureContextView.as_view(gateway=gateway)(
        req_ctx, activity="titan", dossier_id=dossier_id
    )
    assert res_ctx.status_code == 200
    assert res_ctx.data["activity"] == "titan"
    assert res_ctx.data["dossier_id"] == str(dossier_id)

    # 8. URL pattern builder exposes expected 13 routes (including verification report)
    patterns = build_signature_urlpatterns(commercial_gateway=gateway)
    assert len(patterns) == 13
    assert {p.name for p in patterns} == {
        "titansign-status",
        "titansign-issue-request",
        "titansign-invalidate-obsolete",
        "titansign-capture-challenge",
        "titansign-capture-submit",
        "titansign-finalize-request",
        "titansign-paper-scan-upload",
        "titansign-paper-scan-review",
        "titansign-dossier-context",
        "titansign-dossier-history",
        "titansign-verified-pdf",
        "titansign-verification-report",
        "titansign-authorized-pdf-download",
    }


@override_settings(TITANSIGN_ENABLED=True)
@pytest.mark.parametrize("activity", ["unknown", "venue", ""])
def test_api_rejects_invalid_activity_scope(activity):
    factory = APIRequestFactory()
    user = _auth_user()
    gateway = _FakeCommercialGateway()
    req = _json_post(
        factory,
        "/api/v1/signatures/requests/issue/",
        {
            "activity": activity,
            "dossier_id": str(uuid4()),
            "document_id": str(uuid4()),
            "revision_id": str(uuid4()),
        },
        user=user,
    )
    res = IssueOperationalSignatureRequestView.as_view(gateway=gateway)(req)
    assert res.status_code == 400
