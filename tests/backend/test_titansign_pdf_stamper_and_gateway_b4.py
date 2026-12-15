"""Focused unit tests for LOT D visual PDF stamper and LOT B4 secondary gateway alignment."""

from __future__ import annotations

import io
import json
from hashlib import sha256
from uuid import uuid4

import pytest
from pypdf import PdfReader, PdfWriter

from apps.signatures.employee_capture_gateway import EmployeeIssueFacts
from apps.signatures.fields import SignatureField
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.pdf_visual_stamper import RoleVisualCapture, render_visual_signed_pdf
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule


def _blank_pdf(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _policy() -> SignaturePolicySnapshot:
    methods = frozenset({"native", "paper_scan"})
    return SignaturePolicySnapshot(
        policy_key="erp_test_visual_v1",
        version=1,
        consent_version="v1",
        ttl_seconds=3600,
        ordered_roles=(
            SignatureRoleRule(role="operator", allowed_methods=methods),
            SignatureRoleRule(role="client", allowed_methods=methods),
        ),
        fields=(
            SignatureField(1, 80_000, 760_000, 360_000, 120_000, "operator"),
            SignatureField(1, 540_000, 760_000, 360_000, 120_000, "client"),
        ),
    )


def _visual_payload(session_id: str, doc_sha: str) -> bytes:
    return json.dumps(
        {
            "version": "titansign-visual-v1",
            "session_id": session_id,
            "document_sha256": doc_sha,
            "strokes": [[{"x": 0.1, "y": 0.2}, {"x": 0.8, "y": 0.7}]],
        }
    ).encode("ascii")


def test_render_visual_signed_pdf_preserves_pages_and_stamps_both_roles():
    orig = _blank_pdf(pages=2)
    orig_sha = sha256(orig).hexdigest()
    pol = _policy()
    final = render_visual_signed_pdf(
        original_pdf_bytes=orig,
        frozen_policy=pol,
        role_captures=(
            RoleVisualCapture(
                role="operator",
                signer_label="employee-1",
                signed_at_iso="2026-12-14T20:00:00+00:00",
                visual_payload_bytes=_visual_payload(str(uuid4()), orig_sha),
            ),
            RoleVisualCapture(
                role="client",
                signer_label="Élodie Rasoamanana-Andria (Représentant autorisé)",
                caption_detail=(
                    "Pour Société Ergon SARL (customer-1) - Assisté au comptoir (employee-1)"
                ),
                signed_at_iso="2026-12-14T20:01:00+00:00",
                visual_payload_bytes=_visual_payload(str(uuid4()), orig_sha),
            ),
        ),
    )
    assert sha256(final).hexdigest() != orig_sha
    reader = PdfReader(io.BytesIO(final))
    assert len(reader.pages) == 2
    extracted = reader.pages[0].extract_text()
    assert "Signature visuelle interne" in extracted
    assert "Élodie Rasoamanana-Andria (Représentant autorisé)" in extracted
    assert "Société Ergon SARL" in extracted
    assert "Assisté au comptoir" in extracted
    assert "QES" not in extracted and "PAdES" not in extracted


def test_render_visual_signed_pdf_refuses_incomplete_roles():
    orig = _blank_pdf(pages=1)
    orig_sha = sha256(orig).hexdigest()
    with pytest.raises(SignatureLifecycleError, match="signature_finalization_incomplete"):
        render_visual_signed_pdf(
            original_pdf_bytes=orig,
            frozen_policy=_policy(),
            role_captures=(
                RoleVisualCapture(
                    role="operator",
                    signer_label="employee-1",
                    signed_at_iso="2026-12-14T20:00:00+00:00",
                    visual_payload_bytes=_visual_payload(str(uuid4()), orig_sha),
                ),
            ),
        )


def test_secondary_gateway_issue_facts_supports_consent_fields():
    text = "Consentement explicite secondaire v1"
    digest = sha256(text.encode("utf-8")).hexdigest()
    facts = EmployeeIssueFacts(
        tenant_id=uuid4(),
        request_id=uuid4(),
        revision_id=uuid4(),
        participant_id=uuid4(),
        document_sha256="a" * 64,
        capabilities_sha256="b" * 64,
        frozen_policy=_policy(),
        page_count=1,
        consent_text=text,
        consent_text_sha256=digest,
    )
    assert facts.consent_text == text
    assert facts.consent_text_sha256 == digest


def test_raw_stream_session_auth_enforces_csrf_without_415_on_json():
    from types import SimpleNamespace

    from django.middleware.csrf import _get_new_csrf_string, _mask_cipher_secret
    from django.test import RequestFactory
    from rest_framework.exceptions import PermissionDenied
    from rest_framework.request import Request

    from apps.signatures.employee_capture_http import (
        RawStreamSessionAuthentication,
        WireError,
    )

    auth = RawStreamSessionAuthentication()
    factory = RequestFactory()
    csrf_secret = _get_new_csrf_string()
    csrf_token = _mask_cipher_secret(csrf_secret)

    # 1. Valid X-CSRFToken + application/json passes without triggering empty parser_classes 415
    req_ok = factory.post(
        "/api/v1/signatures/requests/issue/",
        data=b'{"activity":"titan"}',
        content_type="application/json",
        HTTP_X_CSRFTOKEN=csrf_token,
    )
    req_ok.COOKIES["csrftoken"] = csrf_secret
    req_ok.user = SimpleNamespace(is_authenticated=True, is_active=True)
    drf_ok = Request(req_ok, parsers=[])
    auth.enforce_csrf(drf_ok)
    assert req_ok._read_started is False

    # 2. Missing X-CSRFToken is strictly rejected with 403 PermissionDenied
    req_bad = factory.post(
        "/api/v1/signatures/requests/issue/",
        data=b'{"activity":"titan"}',
        content_type="application/json",
    )
    req_bad.COOKIES["csrftoken"] = csrf_secret
    with pytest.raises(PermissionDenied):
        auth.enforce_csrf(Request(req_bad, parsers=[]))

    # 3. Unsupported form content type fails fast with 415 without body parsing
    req_form = factory.post(
        "/api/v1/signatures/requests/issue/",
        data="csrfmiddlewaretoken=abc",
        content_type="application/x-www-form-urlencoded",
    )
    with pytest.raises(WireError) as exc:
        auth.enforce_csrf(Request(req_form, parsers=[]))
    assert exc.value.status_code == 415


def test_authorized_pdf_download_accepts_application_pdf_header():
    from types import SimpleNamespace

    from django.test import RequestFactory, override_settings

    from apps.signatures.api_views import AuthorizedPDFDownloadDTO, AuthorizedPDFDownloadView

    pdf_bytes = _blank_pdf(1)
    pdf_sha = sha256(pdf_bytes).hexdigest()

    class _StubGateway:
        def read_authorized_pdf(self, *, actor, request_id, kind):
            return AuthorizedPDFDownloadDTO(
                pdf_bytes=pdf_bytes,
                sha256_hex=pdf_sha,
                filename=f"doc-{kind}.pdf",
            )

    factory = RequestFactory()
    django_req = factory.get(
        f"/api/v1/signatures/requests/{uuid4()}/pdf/original/",
        HTTP_ACCEPT="application/pdf",
    )
    django_req.user = SimpleNamespace(is_authenticated=True, is_active=True)
    view = AuthorizedPDFDownloadView.as_view(
        authentication_classes=[],
        permission_classes=[],
        gateway=_StubGateway(),
    )
    with override_settings(TITANSIGN_ENABLED=True):
        resp = view(django_req, request_id=uuid4(), kind="original")
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/pdf"
    assert resp["X-TitanSign-PDF-SHA256"] == pdf_sha
    assert resp.content == pdf_bytes
