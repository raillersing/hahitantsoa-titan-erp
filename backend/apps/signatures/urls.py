"""Unmounted TitanSign URL router (mount under `/api/v1/signatures/` via Codex ERP wiring).

Every view fails closed with `503 signature_unavailable` unless
`settings.TITANSIGN_ENABLED is True` and a deployment-owned gateway is bound.
"""

from __future__ import annotations

from django.urls import path

from apps.signatures.api_views import (
    AuthorizedPDFDownloadView,
    CommercialSignatureGateway,
    DossierEvidenceHistoryView,
    DossierSignatureContextView,
    FinalizeSignatureRequestView,
    InvalidateObsoleteRequestsView,
    IssueOperationalSignatureRequestView,
    PaperScanReviewView,
    PaperScanUploadView,
    TitanSignStatusView,
    VerificationReportView,
    VerifiedSignedPDFMetadataView,
)
from apps.signatures.employee_capture_http import (
    EmployeeCaptureGateway,
    EmployeeSessionIssueView,
    EmployeeVisualSubmitView,
)


def build_signature_urlpatterns(
    *,
    commercial_gateway: CommercialSignatureGateway | None = None,
    capture_gateway: EmployeeCaptureGateway | None = None,
) -> list:
    """Build explicit URL patterns bound to deployment-owned gateways (default unmounted/503)."""
    return [
        path("status/", TitanSignStatusView.as_view(), name="titansign-status"),
        path(
            "requests/issue/",
            IssueOperationalSignatureRequestView.as_view(gateway=commercial_gateway),
            name="titansign-issue-request",
        ),
        path(
            "requests/invalidate-obsolete/",
            InvalidateObsoleteRequestsView.as_view(gateway=commercial_gateway),
            name="titansign-invalidate-obsolete",
        ),
        path(
            "requests/<uuid:request_id>/participants/<uuid:participant_id>/capture/challenge/",
            EmployeeSessionIssueView.as_view(gateway=capture_gateway),
            name="titansign-capture-challenge",
        ),
        path(
            "sessions/<uuid:session_id>/capture/submit/",
            EmployeeVisualSubmitView.as_view(gateway=capture_gateway),
            name="titansign-capture-submit",
        ),
        path(
            "requests/<uuid:request_id>/finalize/",
            FinalizeSignatureRequestView.as_view(gateway=commercial_gateway),
            name="titansign-finalize-request",
        ),
        path(
            "requests/<uuid:request_id>/paper-scan/upload/",
            PaperScanUploadView.as_view(gateway=commercial_gateway),
            name="titansign-paper-scan-upload",
        ),
        path(
            "requests/<uuid:request_id>/paper-scan/review/",
            PaperScanReviewView.as_view(gateway=commercial_gateway),
            name="titansign-paper-scan-review",
        ),
        path(
            "dossiers/<str:activity>/<uuid:dossier_id>/context/",
            DossierSignatureContextView.as_view(gateway=commercial_gateway),
            name="titansign-dossier-context",
        ),
        path(
            "dossiers/<str:activity>/<uuid:dossier_id>/history/",
            DossierEvidenceHistoryView.as_view(gateway=commercial_gateway),
            name="titansign-dossier-history",
        ),
        path(
            "requests/<uuid:request_id>/verified-pdf/",
            VerifiedSignedPDFMetadataView.as_view(gateway=commercial_gateway),
            name="titansign-verified-pdf",
        ),
        path(
            "requests/<uuid:request_id>/verification-report/",
            VerificationReportView.as_view(gateway=commercial_gateway),
            name="titansign-verification-report",
        ),
        path(
            "requests/<uuid:request_id>/pdf/<str:kind>/",
            AuthorizedPDFDownloadView.as_view(gateway=commercial_gateway),
            name="titansign-authorized-pdf-download",
        ),
    ]


def build_erp_runtime_urlpatterns() -> list:
    """Build URL patterns wired to the real lazy ERP-SYNC & capture gateways (OFF by default)."""
    from apps.signatures.erp_runtime_gateway import (
        LazyERPCommercialSignatureGateway,
        LazyERPEmployeeCaptureGateway,
    )
    from apps.signatures.remote.reception_urls import build_remote_reception_urlpatterns

    return (
        build_signature_urlpatterns(
            commercial_gateway=LazyERPCommercialSignatureGateway(),
            capture_gateway=LazyERPEmployeeCaptureGateway(),
        )
        + build_remote_reception_urlpatterns()
    )


urlpatterns = build_signature_urlpatterns()
