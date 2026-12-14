"""Unmounted TS-011 candidate REST transport.

Only deployment-owned gateway implementations may be injected. No route is
registered here. The gateway must authenticate object authority, resolve the
frozen revision/consent/provider server-side, and return only after commit.
Production still needs request limits at the proxy/ASGI layer and rate limits.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from django.core.exceptions import RequestDataTooBig
from django.http import RawPostDataException
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.signatures.config import is_employee_capture_enabled
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.native_visual_submission import MAX_BODY_BYTES

_HEX = re.compile(r"[0-9a-f]{64}")
_LENGTH = re.compile(r"[0-9]{1,7}")


@dataclass(frozen=True, slots=True)
class CaptureChallengeResponse:
    session_id: UUID
    document_sha256: str
    challenge: str = field(repr=False)
    consent_text: str | None = None
    consent_version: str | None = None
    consent_sha256: str | None = None


class EmployeeCaptureGateway(Protocol):
    def issue(
        self, *, actor: object, request_id: UUID, participant_id: UUID, document_sha256: str
    ) -> CaptureChallengeResponse: ...

    def submit(
        self,
        *,
        actor: object,
        session_id: UUID,
        body: bytes,
        token: str,
        idempotency_key: UUID,
        consent_sha256: str,
    ) -> UUID: ...


class WireError(ValueError):
    def __init__(self, status_code: int, code: str):
        self.status_code = status_code
        self.code = code
        super().__init__(code)


def _uuid(value: object) -> bool:
    return isinstance(value, UUID) and bool(value.int)


def _digest(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX.fullmatch(value))


def _bounded_body(request, *, maximum: int) -> bytes:
    if request.query_params:
        raise WireError(400, "signature_invalid_request")
    if request.content_type.lower().split(";", 1)[0].strip() != "application/json":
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
    return raw


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate")
        result[key] = value
    return result


def _issue_document(body: bytes) -> str:
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    except ValueError, RecursionError:
        raise WireError(400, "signature_invalid_request") from None
    if (
        type(payload) is not dict
        or set(payload) != {"document_sha256"}
        or not _digest(payload["document_sha256"])
    ):
        raise WireError(400, "signature_invalid_request")
    return payload["document_sha256"]


def _submission_headers(request) -> tuple[str, UUID]:
    token = request.META.get("HTTP_X_TITANSIGN_CHALLENGE")
    raw = request.META.get("HTTP_IDEMPOTENCY_KEY")
    if not _digest(token) or not isinstance(raw, str) or len(raw) != 36:
        raise WireError(400, "signature_invalid_request")
    try:
        key = UUID(raw)
    except ValueError:
        raise WireError(400, "signature_invalid_request") from None
    if not key.int or str(key) != raw:
        raise WireError(400, "signature_invalid_request")
    return token, key


class _EmployeeCaptureView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]
    renderer_classes = [JSONRenderer]
    parser_classes = []
    http_method_names = ["post", "options"]
    gateway: EmployeeCaptureGateway | None = None

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store, private"
        response["Pragma"] = "no-cache"
        return response

    def _require_gateway(self) -> EmployeeCaptureGateway:
        if not is_employee_capture_enabled():
            raise WireError(503, "signature_unavailable")
        if self.gateway is None:
            raise WireError(503, "signature_unavailable")
        return self.gateway

    def handle_exception(self, exc):
        if isinstance(exc, WireError):
            return Response({"code": exc.code}, status=exc.status_code)
        if isinstance(exc, SignatureLifecycleError):
            if exc.code in ("signature_employee_access_denied", "signature_challenge_invalid"):
                return Response({"code": "signature_access_denied"}, status=403)
            if exc.code == "signature_evidence_key_unavailable":
                return Response({"code": "signature_unavailable"}, status=503)
            if exc.code in ("signature_capture_invalid", "signature_consent_required"):
                return Response({"code": "signature_invalid_submission"}, status=400)
            return Response({"code": "signature_operation_refused"}, status=409)
        return super().handle_exception(exc)


class EmployeeSessionIssueView(_EmployeeCaptureView):
    def post(self, request, request_id: UUID, participant_id: UUID):
        gateway = self._require_gateway()
        if not _uuid(request_id) or not _uuid(participant_id):
            raise WireError(400, "signature_invalid_request")
        document = _issue_document(_bounded_body(request, maximum=1024))
        issued = gateway.issue(
            actor=request.user,
            request_id=request_id,
            participant_id=participant_id,
            document_sha256=document,
        )
        if (
            not isinstance(issued, CaptureChallengeResponse)
            or not _uuid(issued.session_id)
            or issued.document_sha256 != document
            or not _digest(issued.challenge)
        ):
            raise WireError(503, "signature_unavailable")
        return Response(
            {
                "session_id": str(issued.session_id),
                "document_sha256": issued.document_sha256,
                "challenge": issued.challenge,
                **(
                    {
                        "consent_text": issued.consent_text,
                        "consent_version": issued.consent_version,
                        "consent_sha256": issued.consent_sha256,
                    }
                    if issued.consent_text is not None
                    else {}
                ),
            },
            status=201,
        )


class EmployeeVisualSubmitView(_EmployeeCaptureView):
    def post(self, request, session_id: UUID):
        gateway = self._require_gateway()
        if not _uuid(session_id):
            raise WireError(400, "signature_invalid_request")
        token, key = _submission_headers(request)
        consent_sha256 = request.META.get("HTTP_X_TITANSIGN_CONSENT_SHA256")
        if not _digest(consent_sha256):
            raise WireError(400, "signature_invalid_submission")
        body = _bounded_body(request, maximum=MAX_BODY_BYTES)
        evidence_id = gateway.submit(
            actor=request.user,
            session_id=session_id,
            body=body,
            token=token,
            idempotency_key=key,
            consent_sha256=consent_sha256,
        )
        if not _uuid(evidence_id):
            raise WireError(503, "signature_unavailable")
        # A staged receipt is not an accepted or legally verified signature.
        return Response({"evidence_id": str(evidence_id), "state": "staged"}, status=200)
