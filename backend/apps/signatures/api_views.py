"""Fail-closed DRF API views for TitanSign ERP integration (OFF by default).

Every endpoint requires Django session authentication (`SessionAuthentication`
+ `IsAuthenticated`), sets `Cache-Control: no-store, private`, validates
bounded JSON payloads, and returns `503 signature_unavailable` unless
`settings.TITANSIGN_ENABLED is True` and a deployment-owned gateway is mounted.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.signatures.config import (
    is_paper_scan_enabled,
    is_titansign_enabled,
    titansign_runtime_flags,
)
from apps.signatures.employee_capture_http import WireError, _bounded_body, _unique
from apps.signatures.lifecycle import SignatureLifecycleError

_HEX = re.compile(r"[0-9a-f]{64}")
_MAX_CONTROL_JSON_BYTES = 16 * 1024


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


def _parse_digest(value: object) -> str:
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        raise WireError(400, "signature_invalid_request")
    return value


def _parse_json_object(body: bytes) -> dict:
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    except ValueError, RecursionError:
        raise WireError(400, "signature_invalid_request") from None
    if type(payload) is not dict:
        raise WireError(400, "signature_invalid_request")
    return payload


@dataclass(frozen=True, slots=True)
class IssuedRequestDTO:
    request_id: UUID
    revision_id: UUID
    document_sha256: str
    policy_sha256: str
    state: str
    expires_at_iso: str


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


class CommercialSignatureGateway(Protocol):
    """Deployment-owned gateway bridging authenticated API actors to ERP-SYNC + TitanSign."""

    def issue_request(
        self,
        *,
        actor: object,
        activity: str,
        dossier_id: UUID,
        document_id: UUID,
        revision_id: UUID,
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
        scan_sha256: str,
        scan_size_bytes: int,
    ) -> UUID: ...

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

    def verified_pdf_metadata(
        self, *, actor: object, request_id: UUID
    ) -> VerifiedPDFMetadataDTO: ...


class _TitanSignAPIView(APIView):
    authentication_classes = [SessionAuthentication]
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
            if exc.code in {"signature_revision_obsolete", "signature_request_not_open"}:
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
            "revision_id",
        }.issubset(payload):
            raise WireError(400, "signature_invalid_request")
        activity = payload["activity"]
        if activity not in {"titan", "hahitantsoa"}:
            raise WireError(400, "signature_invalid_request")
        dossier_id = _parse_uuid(payload["dossier_id"])
        document_id = _parse_uuid(payload["document_id"])
        revision_id = _parse_uuid(payload["revision_id"])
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
    http_method_names = ["post", "options"]

    def post(self, request, request_id: UUID):
        gateway = self._require_gateway()
        if not is_paper_scan_enabled():
            raise WireError(503, "signature_unavailable")
        if not _valid_uuid(request_id):
            raise WireError(400, "signature_invalid_request")
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_CONTROL_JSON_BYTES))
        if set(payload) != {"scan_sha256", "scan_size_bytes"}:
            raise WireError(400, "signature_invalid_request")
        scan_sha256 = _parse_digest(payload["scan_sha256"])
        size = payload["scan_size_bytes"]
        if type(size) is not int or size <= 0:
            raise WireError(400, "signature_invalid_request")
        scan_id = gateway.upload_paper_scan(
            actor=request.user,
            request_id=request_id,
            scan_sha256=scan_sha256,
            scan_size_bytes=size,
        )
        return Response({"scan_id": str(scan_id), "status": "pending_review"}, status=201)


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
