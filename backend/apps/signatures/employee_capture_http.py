"""Unmounted TS-011 candidate REST transport.

Only deployment-owned gateway implementations may be injected. No route is
registered here. The gateway must authenticate object authority, resolve the
frozen revision/consent/provider server-side, and return only after commit.
Production still needs request limits at the proxy/ASGI layer and rate limits.
"""

import inspect
import json
import re
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from django.core.exceptions import RequestDataTooBig
from django.http import RawPostDataException
from rest_framework.authentication import CSRFCheck, SessionAuthentication
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.signatures.config import is_employee_capture_enabled
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.native_visual_submission import MAX_BODY_BYTES

_HEX = re.compile(r"[0-9a-f]{64}")
_LENGTH = re.compile(r"[0-9]{1,7}")
ALLOWED_CLIENT_SIGNER_CAPACITIES = frozenset(
    {"client_signatory", "authorized_representative", "legal_representative"}
)


@dataclass(frozen=True, slots=True)
class CaptureChallengeResponse:
    session_id: UUID
    document_sha256: str
    challenge: str = field(repr=False)
    consent_text: str | None = None
    consent_version: str | None = None
    consent_sha256: str | None = None
    participant_role: str | None = None
    signer_ref: str | None = None


@dataclass(frozen=True, slots=True)
class VisualSubmissionFinalizationSummary:
    request_id: UUID
    original_pdf_sha256: str
    signed_pdf_sha256: str
    manifest_sha256: str
    outbox_event_id: UUID
    projection_status: str
    signature_mode: str = "internal_visual"


@dataclass(frozen=True, slots=True)
class VisualSubmissionOutcome:
    evidence_id: UUID
    state: str = "staged"
    finalization: VisualSubmissionFinalizationSummary | None = None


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
    ) -> UUID | VisualSubmissionOutcome: ...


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


def _issue_payload(body: bytes) -> tuple[str, dict[str, str] | None]:
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    except ValueError, RecursionError:
        raise WireError(400, "signature_invalid_request") from None
    if type(payload) is not dict or "document_sha256" not in payload:
        raise WireError(400, "signature_invalid_request")
    if not set(payload).issubset({"document_sha256", "client_confirmation"}):
        raise WireError(400, "signature_invalid_request")
    if not _digest(payload["document_sha256"]):
        raise WireError(400, "signature_invalid_request")
    raw_client = payload.get("client_confirmation")
    if raw_client is None:
        if "client_confirmation" in payload:
            raise WireError(400, "signature_invalid_request")
        return payload["document_sha256"], None
    if type(raw_client) is not dict or set(raw_client) != {
        "customer_id",
        "signer_name",
        "signer_capacity",
    }:
        raise WireError(400, "signature_invalid_request")
    raw_customer_id = raw_client["customer_id"]
    if not isinstance(raw_customer_id, str) or len(raw_customer_id) != 36:
        raise WireError(400, "signature_invalid_request")
    try:
        parsed_customer_id = UUID(raw_customer_id)
    except ValueError:
        raise WireError(400, "signature_invalid_request") from None
    if not parsed_customer_id.int or str(parsed_customer_id) != raw_customer_id:
        raise WireError(400, "signature_invalid_request")
    signer_name = raw_client["signer_name"]
    if not isinstance(signer_name, str) or not 2 <= len(signer_name.strip()) <= 160:
        raise WireError(400, "signature_invalid_request")
    signer_capacity = raw_client["signer_capacity"]
    if signer_capacity not in ALLOWED_CLIENT_SIGNER_CAPACITIES:
        raise WireError(400, "signature_invalid_request")
    return payload["document_sha256"], {
        "customer_id": raw_customer_id,
        "signer_name": signer_name.strip(),
        "signer_capacity": signer_capacity,
    }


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


class RawStreamSessionAuthentication(SessionAuthentication):
    """SessionAuthentication that validates CSRF on the raw Django HttpRequest.

    TitanSign views deliberately set ``parser_classes = []`` so every POST body is
    read through bounded raw-stream helpers. DRF's default ``enforce_csrf`` passes
    the DRF ``Request`` wrapper to ``CsrfViewMiddleware``, whose ``request.POST``
    lookup triggers DRF's empty parser list and raises HTTP 415 even when a valid
    ``X-CSRFToken`` header is present. Validating against ``request._request`` keeps
    full Django CSRF enforcement while leaving JSON/PDF streams unread.
    """

    def enforce_csrf(self, request):
        def dummy_get_response(_req):
            return None

        raw_request = getattr(request, "_request", request)
        if raw_request.method == "POST" and raw_request.content_type in {
            "multipart/form-data",
            "application/x-www-form-urlencoded",
        }:
            raise WireError(415, "signature_unsupported_media")
        check = CSRFCheck(dummy_get_response)
        check.process_request(raw_request)
        reason = check.process_view(raw_request, None, (), {})
        if reason:
            raise PermissionDenied(f"CSRF Failed: {reason}")


class _EmployeeCaptureView(APIView):
    authentication_classes = [RawStreamSessionAuthentication]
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
        document, client_confirmation = _issue_payload(_bounded_body(request, maximum=2048))
        issue_kwargs: dict[str, object] = {
            "actor": request.user,
            "request_id": request_id,
            "participant_id": participant_id,
            "document_sha256": document,
        }
        if client_confirmation is not None:
            sig = inspect.signature(gateway.issue)
            if "client_confirmation" not in sig.parameters and not any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                raise WireError(400, "signature_invalid_request")
            issue_kwargs["client_confirmation"] = client_confirmation
        issued = gateway.issue(**issue_kwargs)
        if (
            not isinstance(issued, CaptureChallengeResponse)
            or not _uuid(issued.session_id)
            or issued.document_sha256 != document
            or not _digest(issued.challenge)
        ):
            raise WireError(503, "signature_unavailable")
        response_payload: dict[str, object] = {
            "session_id": str(issued.session_id),
            "document_sha256": issued.document_sha256,
            "challenge": issued.challenge,
        }
        if issued.consent_text is not None:
            response_payload["consent_text"] = issued.consent_text
            response_payload["consent_version"] = issued.consent_version
            response_payload["consent_sha256"] = issued.consent_sha256
        if issued.participant_role is not None:
            response_payload["participant_role"] = issued.participant_role
        if issued.signer_ref is not None:
            response_payload["signer_ref"] = issued.signer_ref
        return Response(response_payload, status=201)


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
        result = gateway.submit(
            actor=request.user,
            session_id=session_id,
            body=body,
            token=token,
            idempotency_key=key,
            consent_sha256=consent_sha256,
        )
        if isinstance(result, VisualSubmissionOutcome):
            if not _uuid(result.evidence_id):
                raise WireError(503, "signature_unavailable")
            payload: dict[str, object] = {
                "evidence_id": str(result.evidence_id),
                "state": result.state,
            }
            if result.finalization is not None:
                fin = result.finalization
                payload["finalization"] = {
                    "request_id": str(fin.request_id),
                    "original_pdf_sha256": fin.original_pdf_sha256,
                    "signed_pdf_sha256": fin.signed_pdf_sha256,
                    "manifest_sha256": fin.manifest_sha256,
                    "outbox_event_id": str(fin.outbox_event_id),
                    "projection_status": fin.projection_status,
                    "signature_mode": fin.signature_mode,
                }
            return Response(payload, status=200)
        if not _uuid(result):
            raise WireError(503, "signature_unavailable")
        # A staged receipt is not an accepted or legally verified signature.
        return Response({"evidence_id": str(result), "state": "staged"}, status=200)
