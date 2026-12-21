"""DRF views for isolated remote client signing (LOT G — OFF by default).

Two strictly separated surfaces:
1. Staff-authenticated endpoints (`/api/v1/signatures/requests/<uuid>/remote-invitations/...`):
   require Django session auth + CSRF + object-level dossier write/read RBAC.
2. Public isolated client endpoints (`/api/v1/signatures/remote/<tenant>/<invitation>/...`):
   `authentication_classes = []`, `permission_classes = []`, POST-only, `Cache-Control: no-store`,
   `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, non-atomic request boundary so
   PostgreSQL attempt rate-limiting commits BEFORE invitation lookup.
"""

from __future__ import annotations

import json
from uuid import UUID

from django.http import HttpResponse
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.signatures.api_views import (
    _MAX_CONTROL_JSON_BYTES,
    _parse_json_object,
    _parse_uuid,
    _PDFBinaryRenderer,
    _TitanSignAPIView,
    _valid_uuid,
)
from apps.signatures.config import is_remote_signing_enabled
from apps.signatures.employee_capture_http import WireError, _bounded_body
from apps.signatures.remote.invitation import InvitationError
from apps.signatures.remote.reception_gate import reception_ready
from apps.signatures.remote.service import (
    download_remote_final_pdf,
    get_request_remote_invitation_status,
    inspect_remote_invitation,
    issue_client_remote_invitation,
    preview_remote_original_pdf,
    redeem_and_sign_remote,
    request_remote_otp,
    revoke_client_remote_invitation,
    verify_remote_otp_public,
)

_MAX_REMOTE_SIGN_JSON_BYTES = 256 * 1024


def _client_peer_ip(request) -> str:
    # Use trusted WSGI REMOTE_ADDR (never spoofable client X-Forwarded-For unless ingress rewrites).
    raw = request.META.get("REMOTE_ADDR", "127.0.0.1")
    return str(raw or "127.0.0.1").strip()


class StaffRemoteInvitationsView(_TitanSignAPIView):
    """GET list / POST issue isolated remote client signing link for a signature request."""

    http_method_names = ["get", "post", "options"]
    permission_classes = [IsAuthenticated]

    def get(self, request, request_id: UUID):
        self._require_enabled()
        if not is_remote_signing_enabled() or not reception_ready() or not self.request.is_secure():
            raise WireError(503, "signature_remote_unavailable")
        if not _valid_uuid(request_id):
            raise WireError(400, "signature_invalid_request")
        items = get_request_remote_invitation_status(actor=request.user, request_id=request_id)
        return Response({"invitations": items}, status=200)

    def post(self, request, request_id: UUID):
        self._require_enabled()
        if not is_remote_signing_enabled() or not reception_ready() or not self.request.is_secure():
            raise WireError(503, "signature_remote_unavailable")
        if not _valid_uuid(request_id):
            raise WireError(400, "signature_invalid_request")
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_CONTROL_JSON_BYTES))
        signer_name = payload.get("signer_name")
        signer_capacity = payload.get("signer_capacity", "client_signatory")
        recipient_contact = payload.get("recipient_contact", "")
        lifetime_seconds = payload.get("lifetime_seconds", 3600)
        if not isinstance(recipient_contact, str) or len(recipient_contact) > 160:
            raise WireError(400, "signature_invalid_request")
        issued = issue_client_remote_invitation(
            actor=request.user,
            request_id=request_id,
            signer_name=signer_name,
            signer_capacity=signer_capacity,
            recipient_contact=recipient_contact,
            lifetime_seconds=lifetime_seconds,
        )
        return Response(
            {
                "invitation_id": str(issued.invitation_id),
                "tenant_id": str(issued.tenant_id),
                "request_id": str(issued.request_id),
                "participant_id": str(issued.participant_id),
                "state": issued.state,
                "expires_at": issued.expires_at_iso,
                "signing_path": issued.signing_path,
                "signing_url": issued.signing_url,
                "masked_recipient": issued.masked_recipient,
                "delivery_channel": issued.delivery_channel,
            },
            status=201,
        )


class StaffRevokeRemoteInvitationView(_TitanSignAPIView):
    """POST revoke an open remote client signing invitation."""

    http_method_names = ["post", "options"]

    def post(self, request, request_id: UUID, invitation_id: UUID):
        self._require_enabled()
        if not is_remote_signing_enabled() or not reception_ready() or not self.request.is_secure():
            raise WireError(503, "signature_remote_unavailable")
        if not _valid_uuid(request_id) or not _valid_uuid(invitation_id):
            raise WireError(400, "signature_invalid_request")
        new_state = revoke_client_remote_invitation(
            actor=request.user, request_id=request_id, invitation_id=invitation_id
        )
        return Response(
            {"invitation_id": str(invitation_id), "state": new_state},
            status=200,
        )


class _PublicRemoteSignAPIView(APIView):
    """Strictly unauthenticated, POST-only, no-store, no-referrer public remote surface."""

    authentication_classes = []
    permission_classes = []
    renderer_classes = [JSONRenderer]
    parser_classes = []
    http_method_names = ["post", "options"]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store, private"
        response["Pragma"] = "no-cache"
        response["Referrer-Policy"] = "no-referrer"
        response["X-Content-Type-Options"] = "nosniff"
        response["X-Frame-Options"] = "DENY"
        return response

    def _require_enabled(self) -> None:
        if not is_remote_signing_enabled() or not reception_ready() or not self.request.is_secure():
            raise WireError(503, "signature_remote_unavailable")

    def handle_exception(self, exc):
        if isinstance(exc, WireError):
            return Response({"code": exc.code}, status=exc.status_code)
        if isinstance(exc, InvitationError):
            return Response({"code": "remote_invitation_unavailable"}, status=403)
        return Response({"code": "remote_invitation_unavailable"}, status=403)


class PublicRemoteInspectView(_PublicRemoteSignAPIView):
    def post(self, request, tenant_id: UUID, invitation_id: UUID):
        self._require_enabled()
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_CONTROL_JSON_BYTES))
        token = payload.get("token", "")
        data = inspect_remote_invitation(
            peer=_client_peer_ip(request),
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            token=token,
        )
        return Response(data, status=200)


class PublicRemoteRequestOTPView(_PublicRemoteSignAPIView):
    def post(self, request, tenant_id: UUID, invitation_id: UUID):
        self._require_enabled()
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_CONTROL_JSON_BYTES))
        token = payload.get("token", "")
        data = request_remote_otp(
            peer=_client_peer_ip(request),
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            token=token,
        )
        return Response(data, status=200)


class PublicRemoteVerifyOTPView(_PublicRemoteSignAPIView):
    def post(self, request, tenant_id: UUID, invitation_id: UUID):
        self._require_enabled()
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_CONTROL_JSON_BYTES))
        token = payload.get("token", "")
        otp_id = _parse_uuid(payload.get("otp_id"))
        code = payload.get("code", "")
        data = verify_remote_otp_public(
            peer=_client_peer_ip(request),
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            token=token,
            otp_id=otp_id,
            code=code,
        )
        return Response(data, status=200)


class PublicRemoteOriginalPDFView(_PublicRemoteSignAPIView):
    renderer_classes = [_PDFBinaryRenderer, JSONRenderer]

    def post(self, request, tenant_id: UUID, invitation_id: UUID):
        self._require_enabled()
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_CONTROL_JSON_BYTES))
        token = payload.get("token", "")
        pdf_bytes, digest = preview_remote_original_pdf(
            peer=_client_peer_ip(request),
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            token=token,
            otp_id=_parse_uuid(payload.get("otp_id")),
            remote_session=payload.get("remote_session", ""),
        )
        resp = HttpResponse(pdf_bytes, content_type="application/pdf", status=200)
        resp["Content-Disposition"] = f'inline; filename="document-{str(invitation_id)[:8]}.pdf"'
        resp["X-TitanSign-PDF-SHA256"] = digest
        return resp


class PublicRemoteSignSubmitView(_PublicRemoteSignAPIView):
    def post(self, request, tenant_id: UUID, invitation_id: UUID):
        self._require_enabled()
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_REMOTE_SIGN_JSON_BYTES))
        token = payload.get("token", "")
        otp_id = _parse_uuid(payload.get("otp_id"))
        consent_sha256 = payload.get("consent_sha256", "")
        idempotency_key = _parse_uuid(payload.get("idempotency_key"))
        visual = payload.get("visual_payload")
        if not isinstance(visual, dict):
            raise WireError(400, "signature_invalid_request")
        visual_bytes = json.dumps(visual, separators=(",", ":")).encode("utf-8")
        res = redeem_and_sign_remote(
            peer=_client_peer_ip(request),
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            token=token,
            remote_session=payload.get("remote_session", ""),
            otp_id=otp_id,
            consent_sha256=consent_sha256,
            visual_payload_bytes=visual_bytes,
            idempotency_key=idempotency_key,
        )
        return Response(res, status=200)


class PublicRemoteFinalPDFView(_PublicRemoteSignAPIView):
    renderer_classes = [_PDFBinaryRenderer, JSONRenderer]

    def post(self, request, tenant_id: UUID, invitation_id: UUID):
        self._require_enabled()
        payload = _parse_json_object(_bounded_body(request, maximum=_MAX_CONTROL_JSON_BYTES))
        token = payload.get("token", "")
        pdf_bytes, digest = download_remote_final_pdf(
            peer=_client_peer_ip(request),
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            token=token,
            otp_id=_parse_uuid(payload.get("otp_id")),
            remote_session=payload.get("remote_session", ""),
        )
        resp = HttpResponse(pdf_bytes, content_type="application/pdf", status=200)
        resp["Content-Disposition"] = (
            f'attachment; filename="document-signe-{str(invitation_id)[:8]}.pdf"'
        )
        resp["X-TitanSign-PDF-SHA256"] = digest
        return resp
