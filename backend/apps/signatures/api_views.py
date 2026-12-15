"""Fail-closed DRF API views for TitanSign ERP integration (OFF by default).

Every endpoint requires Django session authentication (`SessionAuthentication`
+ `IsAuthenticated`), sets `Cache-Control: no-store, private`, validates
bounded payloads, never trusts client-supplied PDF hashes, and returns
`503 signature_unavailable` unless `settings.TITANSIGN_ENABLED is True` and a
deployment-owned gateway is mounted.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from typing import Protocol
from uuid import UUID

from django.core.exceptions import RequestDataTooBig
from django.http import HttpResponse, RawPostDataException
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.signatures.config import (
    is_paper_scan_enabled,
    is_titansign_enabled,
    titansign_runtime_flags,
)
from apps.signatures.employee_capture_http import (
    RawStreamSessionAuthentication,
    WireError,
    _bounded_body,
    _unique,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.pdf_limits import has_basic_pdf_envelope

_HEX = re.compile(r"[0-9a-f]{64}")
_LENGTH = re.compile(r"[0-9]{1,8}")
_MAX_CONTROL_JSON_BYTES = 16 * 1024
MAX_PAPER_SCAN_PDF_BYTES = 10 * 1024 * 1024


def _valid_uuid(value: object) -> bool:
    return isinstance(value, UUID) and bool(value.int)


def _parse_uuid(value: object) -> UUID:
    if not isinstance(value, str) or len(value) != 36:
        raise WireError(400, "signature_invalid_request")
    try:
        parsed = UUID(value)
    except ValueError:
        raise WireError(400, "signature_invalid_request") from None
    if not parsed.int or str(parsed) != value:
        raise WireError(400, "signature_invalid_request")
    return parsed


def _parse_json_object(body: bytes) -> dict:
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    except ValueError, RecursionError:
        raise WireError(400, "signature_invalid_request") from None
    if type(payload) is not dict:
        raise WireError(400, "signature_invalid_request")
    return payload


def _bounded_pdf_body(request, *, maximum: int) -> bytes:
    """Read and validate raw `application/pdf` upload bytes server-side."""
    if request.query_params:
        raise WireError(400, "signature_invalid_request")
    if request.content_type.lower().split(";", 1)[0].strip() != "application/pdf":
        raise WireError(415, "signature_unsupported_media")
    if request.META.get("HTTP_CONTENT_ENCODING", "identity").lower() != "identity":
        raise WireError(415, "signature_unsupported_media")
    length = request.META.get("CONTENT_LENGTH", "")
    if not isinstance(length, str) or not _LENGTH.fullmatch(length):
        raise WireError(400, "signature_invalid_request")
    size = int(length)
    if size > maximum:
        raise WireError(413, "signature_body_too_large")
    if size == 0:
        raise WireError(400, "signature_invalid_request")
    try:
        stream = request.stream
        raw = stream.read(size + 1) if stream is not None else b""
    except OSError, ValueError, RequestDataTooBig, RawPostDataException:
        raise WireError(400, "signature_invalid_request") from None
    if type(raw) is not bytes or len(raw) != size:
        raise WireError(400, "signature_invalid_request")
    if not has_basic_pdf_envelope(raw):
        raise WireError(400, "signature_invalid_pdf")
    return raw


@dataclass(frozen=True, slots=True)
class IssuedRequestDTO:
    request_id: UUID
    revision_id: UUID
    document_sha256: str
    policy_sha256: str
    state: str
    expires_at_iso: str


@dataclass(frozen=True, slots=True)
class UploadedPaperScanDTO:
    scan_id: UUID
    scan_sha256: str
    scan_size_bytes: int
    status: str = "pending_review"


@dataclass(frozen=True, slots=True)
class PaperScanReviewDTO:
    request_id: UUID
    review_id: UUID
    decision: str
    projection_status: str


@dataclass(frozen=True, slots=True)
class VerifiedPDFMetadataDTO:
    request_id: UUID
    revision_id: UUID
    original_pdf_sha256: str
    signed_pdf_sha256: str
    pades_verified: bool
    pades_reason: str


@dataclass(frozen=True, slots=True)
class AuthorizedPDFDownloadDTO:
    pdf_bytes: bytes
    sha256_hex: str
    filename: str


@dataclass(frozen=True, slots=True)
class FinalizeRequestDTO:
    request_id: UUID
    revision_id: UUID
    original_pdf_sha256: str
    signed_pdf_sha256: str
    manifest_sha256: str
    outbox_event_id: UUID
    projection_status: str
    signature_mode: str = "internal_visual"


class CommercialSignatureGateway(Protocol):
    """Deployment-owned gateway bridging authenticated API actors to ERP-SYNC + TitanSign."""

    def issue_request(
        self,
        *,
        actor: object,
        activity: str,
        dossier_id: UUID,
        document_id: UUID,
        revision_id: UUID | None,
        event_id: UUID | None,
    ) -> IssuedRequestDTO: ...

    def invalidate_obsolete(
        self,
        *,
        actor: object,
        activity: str,
        dossier_id: UUID,
        current_revision_id: UUID,
        superseded_revision_ids: tuple[UUID, ...],
    ) -> tuple[UUID, ...]: ...

    def upload_paper_scan(
        self,
        *,
        actor: object,
        request_id: UUID,
        pdf_bytes: bytes,
        scan_sha256: str,
        scan_size_bytes: int,
    ) -> UploadedPaperScanDTO: ...

    def review_paper_scan(
        self,
        *,
        actor: object,
        request_id: UUID,
        scan_id: UUID,
        decision: str,
        note: str,
    ) -> PaperScanReviewDTO: ...

    def dossier_history(
        self, *, actor: object, activity: str, dossier_id: UUID
    ) -> list[dict[str, object]]: ...

    def dossier_context(
        self, *, actor: object, activity: str, dossier_id: UUID
    ) -> dict[str, object]: ...

    def verified_pdf_metadata(
        self, *, actor: object, request_id: UUID
    ) -> VerifiedPDFMetadataDTO: ...

    def verification_report(self, *, actor: object, request_id: UUID) -> dict[str, object]: ...

    def read_authorized_pdf(
        self, *, actor: object, request_id: UUID, kind: str
    ) -> AuthorizedPDFDownloadDTO: ...

    def finalize_request(self, *, actor: object, request_id: UUID) -> FinalizeRequestDTO: ...


class _TitanSignAPIView(APIView):
    authentication_classes = [RawStreamSessionAuthentication]
    permission_classes = [IsAuthenticated]
    renderer_classes = [JSONRenderer]
    parser_classes = []
    gateway: CommercialSignatureGateway | None = None

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store, private"
        response["Pragma"] = "no-cache"
        return response

    def _require_enabled(self) -> None:
        if not is_titansign_enabled():
            raise WireError(503, "signature_unavailable")

    def _require_gateway(self) -> CommercialSignatureGateway:
        self._require_enabled()
        if self.gateway is None:
            raise WireError(503, "signature_unavailable")
        return self.gateway

    def handle_exception(self, exc):
        if isinstance(exc, WireError):
            return Response({"code": exc.code}, status=exc.status_code)
        if isinstance(exc, SignatureLifecycleError):
            if exc.code in {
                "signature_employee_access_denied",
                "signature_challenge_invalid",
                "signature_paper_scan_self_review_forbidden",
            }:
                return Response({"code": "signature_access_denied"}, status=403)
            if exc.code in {
                "signature_erp_sync_provenance_unavailable",
                "signature_amendment_service_required",
                "signature_pades_signer_unavailable",
                "signature_pades_key_separation_violation",
            }:
                return Response({"code": "signature_unavailable"}, status=503)
            if exc.code in {
                "signature_revision_obsolete",
                "signature_request_not_open",
                "signature_request_already_active",
                "signature_paper_scan_already_reviewed",
                "signature_finalization_incomplete",
                "signature_pades_already_signed",
                "signature_pades_seal_failed",
            }:
                return Response({"code": exc.code}, status=409)
            return Response({"code": "signature_operation_refused"}, status=409)
        return super().handle_exception(exc)


class TitanSignStatusView(_TitanSignAPIView):
    http_method_names = ["get", "options"]

    def get(self, request):
        self._require_enabled()
        return Response({"flags": titansign_runtime_flags()}, status=200)


class IssueOperationalSignatureRequestView(_TitanSignAPIView):
    http_method_names = ["post", "options"]

    def post(self, request):
        gateway = self._require_gateway()
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_CONTROL_JSON_BYTES))
        allowed_keys = {"activity", "dossier_id", "document_id", "revision_id", "event_id"}
        if not set(payload).issubset(allowed_keys) or not {
            "activity",
            "dossier_id",
            "document_id",
        }.issubset(payload):
            raise WireError(400, "signature_invalid_request")
        activity = payload["activity"]
        if activity not in {"titan", "hahitantsoa"}:
            raise WireError(400, "signature_invalid_request")
        dossier_id = _parse_uuid(payload["dossier_id"])
        document_id = _parse_uuid(payload["document_id"])
        raw_revision = payload.get("revision_id")
        revision_id = None if raw_revision is None else _parse_uuid(raw_revision)
        raw_event = payload.get("event_id")
        event_id = None if raw_event is None else _parse_uuid(raw_event)
        issued = gateway.issue_request(
            actor=request.user,
            activity=activity,
            dossier_id=dossier_id,
            document_id=document_id,
            revision_id=revision_id,
            event_id=event_id,
        )
        return Response(
            {
                "request_id": str(issued.request_id),
                "revision_id": str(issued.revision_id),
                "document_sha256": issued.document_sha256,
                "policy_sha256": issued.policy_sha256,
                "state": issued.state,
                "expires_at": issued.expires_at_iso,
            },
            status=201,
        )


class InvalidateObsoleteRequestsView(_TitanSignAPIView):
    http_method_names = ["post", "options"]

    def post(self, request):
        gateway = self._require_gateway()
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_CONTROL_JSON_BYTES))
        if set(payload) != {
            "activity",
            "dossier_id",
            "current_revision_id",
            "superseded_revision_ids",
        }:
            raise WireError(400, "signature_invalid_request")
        activity = payload["activity"]
        if activity not in {"titan", "hahitantsoa"}:
            raise WireError(400, "signature_invalid_request")
        dossier_id = _parse_uuid(payload["dossier_id"])
        current_revision_id = _parse_uuid(payload["current_revision_id"])
        raw_superseded = payload["superseded_revision_ids"]
        if type(raw_superseded) is not list or len(raw_superseded) > 100:
            raise WireError(400, "signature_invalid_request")
        superseded = tuple(_parse_uuid(item) for item in raw_superseded)
        cancelled = gateway.invalidate_obsolete(
            actor=request.user,
            activity=activity,
            dossier_id=dossier_id,
            current_revision_id=current_revision_id,
            superseded_revision_ids=superseded,
        )
        return Response({"cancelled_request_ids": [str(rid) for rid in cancelled]}, status=200)


class PaperScanUploadView(_TitanSignAPIView):
    """Upload real signed-paper PDF bytes; server verifies PDF envelope and computes SHA-256."""

    http_method_names = ["post", "options"]

    def post(self, request, request_id: UUID):
        gateway = self._require_gateway()
        if not is_paper_scan_enabled():
            raise WireError(503, "signature_unavailable")
        if not _valid_uuid(request_id):
            raise WireError(400, "signature_invalid_request")
        pdf_bytes = _bounded_pdf_body(request, maximum=MAX_PAPER_SCAN_PDF_BYTES)
        computed_sha256 = sha256(pdf_bytes).hexdigest()
        uploaded = gateway.upload_paper_scan(
            actor=request.user,
            request_id=request_id,
            pdf_bytes=pdf_bytes,
            scan_sha256=computed_sha256,
            scan_size_bytes=len(pdf_bytes),
        )
        if not isinstance(uploaded, UploadedPaperScanDTO) or not compare_digest(
            uploaded.scan_sha256, computed_sha256
        ):
            raise WireError(503, "signature_unavailable")
        return Response(
            {
                "scan_id": str(uploaded.scan_id),
                "scan_sha256": uploaded.scan_sha256,
                "scan_size_bytes": uploaded.scan_size_bytes,
                "status": uploaded.status,
            },
            status=201,
        )


class PaperScanReviewView(_TitanSignAPIView):
    http_method_names = ["post", "options"]

    def post(self, request, request_id: UUID):
        gateway = self._require_gateway()
        if not is_paper_scan_enabled():
            raise WireError(503, "signature_unavailable")
        if not _valid_uuid(request_id):
            raise WireError(400, "signature_invalid_request")
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_CONTROL_JSON_BYTES))
        if set(payload) != {"scan_id", "decision", "note"}:
            raise WireError(400, "signature_invalid_request")
        scan_id = _parse_uuid(payload["scan_id"])
        decision = payload["decision"]
        note = payload["note"]
        if decision not in {"approved", "rejected"} or type(note) is not str or len(note) > 500:
            raise WireError(400, "signature_invalid_request")
        reviewed = gateway.review_paper_scan(
            actor=request.user,
            request_id=request_id,
            scan_id=scan_id,
            decision=decision,
            note=note,
        )
        return Response(
            {
                "request_id": str(reviewed.request_id),
                "review_id": str(reviewed.review_id),
                "decision": reviewed.decision,
                "projection_status": reviewed.projection_status,
            },
            status=200,
        )


class DossierSignatureContextView(_TitanSignAPIView):
    """Server-authoritative signature context for a Titan or Hahitantsoa dossier."""

    http_method_names = ["get", "options"]

    def get(self, request, activity: str, dossier_id: UUID):
        gateway = self._require_gateway()
        if activity not in {"titan", "hahitantsoa"} or not _valid_uuid(dossier_id):
            raise WireError(400, "signature_invalid_request")
        context = gateway.dossier_context(
            actor=request.user,
            activity=activity,
            dossier_id=dossier_id,
        )
        return Response(context, status=200)


class DossierEvidenceHistoryView(_TitanSignAPIView):
    http_method_names = ["get", "options"]

    def get(self, request, activity: str, dossier_id: UUID):
        gateway = self._require_gateway()
        if activity not in {"titan", "hahitantsoa"} or not _valid_uuid(dossier_id):
            raise WireError(400, "signature_invalid_request")
        entries = gateway.dossier_history(
            actor=request.user,
            activity=activity,
            dossier_id=dossier_id,
        )
        return Response({"entries": entries}, status=200)


class FinalizeSignatureRequestView(_TitanSignAPIView):
    """Idempotent explicit finalization endpoint for complete internal visual requests."""

    http_method_names = ["post", "options"]

    def post(self, request, request_id: UUID):
        gateway = self._require_gateway()
        if request.query_params or not _valid_uuid(request_id):
            raise WireError(400, "signature_invalid_request")
        finalized = gateway.finalize_request(actor=request.user, request_id=request_id)
        return Response(
            {
                "request_id": str(finalized.request_id),
                "revision_id": str(finalized.revision_id),
                "original_pdf_sha256": finalized.original_pdf_sha256,
                "signed_pdf_sha256": finalized.signed_pdf_sha256,
                "manifest_sha256": finalized.manifest_sha256,
                "outbox_event_id": str(finalized.outbox_event_id),
                "projection_status": finalized.projection_status,
                "signature_mode": finalized.signature_mode,
            },
            status=200,
        )


class VerifiedSignedPDFMetadataView(_TitanSignAPIView):
    http_method_names = ["get", "options"]

    def get(self, request, request_id: UUID):
        gateway = self._require_gateway()
        if not _valid_uuid(request_id):
            raise WireError(400, "signature_invalid_request")
        meta = gateway.verified_pdf_metadata(actor=request.user, request_id=request_id)
        return Response(
            {
                "request_id": str(meta.request_id),
                "revision_id": str(meta.revision_id),
                "original_pdf_sha256": meta.original_pdf_sha256,
                "signed_pdf_sha256": meta.signed_pdf_sha256,
                "pades_verified": meta.pades_verified,
                "pades_reason": meta.pades_reason,
            },
            status=200,
        )


class VerificationReportView(_TitanSignAPIView):
    """Independent multi-dimensional PDF & TitanSign verification report (LOT F)."""

    http_method_names = ["get", "options"]

    def get(self, request, request_id: UUID):
        gateway = self._require_gateway()
        if not _valid_uuid(request_id):
            raise WireError(400, "signature_invalid_request")
        report = gateway.verification_report(actor=request.user, request_id=request_id)
        return Response(report, status=200)


class _PDFBinaryRenderer(BaseRenderer):
    media_type = "application/pdf"
    format = "pdf"
    charset = None
    render_style = "binary"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        if isinstance(data, (bytes, bytearray)):
            return bytes(data)
        response = (renderer_context or {}).get("response")
        if response is not None:
            response["Content-Type"] = "application/json"
        return json.dumps(data if data is not None else {}).encode("utf-8")


class AuthorizedPDFDownloadView(_TitanSignAPIView):
    """Serve verified private original or signed PDF bytes to an authorized authenticated actor."""

    http_method_names = ["get", "options"]
    renderer_classes = [_PDFBinaryRenderer, JSONRenderer]

    def get(self, request, request_id: UUID, kind: str):
        gateway = self._require_gateway()
        if not _valid_uuid(request_id) or kind not in {"original", "signed"}:
            raise WireError(400, "signature_invalid_request")
        downloaded = gateway.read_authorized_pdf(
            actor=request.user, request_id=request_id, kind=kind
        )
        if (
            not isinstance(downloaded, AuthorizedPDFDownloadDTO)
            or type(downloaded.pdf_bytes) is not bytes
            or not downloaded.pdf_bytes
            or not _HEX.fullmatch(downloaded.sha256_hex)
            or not compare_digest(sha256(downloaded.pdf_bytes).hexdigest(), downloaded.sha256_hex)
            or not has_basic_pdf_envelope(downloaded.pdf_bytes)
        ):
            raise WireError(503, "signature_unavailable")
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", downloaded.filename or f"titansign-{kind}.pdf")
        response = HttpResponse(downloaded.pdf_bytes, content_type="application/pdf", status=200)
        response["Content-Disposition"] = f'attachment; filename="{safe_name}"'
        response["X-Content-Type-Options"] = "nosniff"
        response["X-TitanSign-PDF-SHA256"] = downloaded.sha256_hex
        return response
