import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.signatures.employee_capture_http import (
    CaptureChallengeResponse,
    EmployeeSessionIssueView,
    EmployeeVisualSubmitView,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.native_visual_submission import MAX_BODY_BYTES


@pytest.fixture
def transport(settings):
    settings.TITANSIGN_ENABLED = True
    settings.TITANSIGN_EMPLOYEE_CAPTURE_ENABLED = True
    actor = SimpleNamespace(is_authenticated=True, is_active=True)
    calls = []
    session = uuid4()
    evidence = uuid4()

    class Gateway:
        def issue(self, **facts):
            calls.append(facts)
            return CaptureChallengeResponse(session, facts["document_sha256"], "c" * 64)

        def submit(self, **facts):
            calls.append(facts)
            return evidence

    return actor, Gateway(), calls, session, evidence


def issue(transport, payload=None, *, authenticate=True, path="/candidate", **headers):
    actor, gateway, _, _, _ = transport
    if payload is None:
        payload = json.dumps({"document_sha256": "a" * 64}).encode()
    request = APIRequestFactory().post(
        path, payload, content_type=headers.pop("content_type", "application/json"), **headers
    )
    if authenticate:
        force_authenticate(request, user=actor)
    return EmployeeSessionIssueView.as_view(gateway=gateway)(
        request, request_id=uuid4(), participant_id=uuid4()
    )


def submit(transport, body=b"{}", **headers):
    actor, gateway, _, session, _ = transport
    facts = {
        "HTTP_X_TITANSIGN_CHALLENGE": "c" * 64,
        "HTTP_IDEMPOTENCY_KEY": str(uuid4()),
        "HTTP_X_TITANSIGN_CONSENT_SHA256": "a" * 64,
    }
    facts.update(headers)
    request = APIRequestFactory().post("/candidate", body, content_type="application/json", **facts)
    force_authenticate(request, user=actor)
    return EmployeeVisualSubmitView.as_view(gateway=gateway)(request, session_id=session)


def test_issue_is_scoped_and_not_cached(transport):
    actor, _, calls, session, _ = transport
    response = issue(transport)
    assert response.status_code == 201
    assert response.data == {
        "session_id": str(session),
        "document_sha256": "a" * 64,
        "challenge": "c" * 64,
    }
    assert response["Cache-Control"] == "no-store, private"
    assert calls[0]["actor"] is actor
    assert set(calls[0]) == {"actor", "request_id", "participant_id", "document_sha256"}


@pytest.mark.parametrize(
    "payload",
    [
        b"{}",
        b'{"document_sha256":"bad"}',
        b'{"document_sha256":"a","document_sha256":"b"}',
        b"\xff",
        b"[" * 1025,
        json.dumps({"document_sha256": "a" * 64, "tenant_id": "other"}).encode(),
    ],
)
def test_invalid_issue_never_reaches_gateway(transport, payload):
    response = issue(transport, payload)
    assert response.status_code in (400, 413)
    assert transport[2] == []


def test_disabled_or_unauthenticated(transport, settings):
    assert issue(transport, authenticate=False).status_code == 403
    settings.TITANSIGN_EMPLOYEE_CAPTURE_ENABLED = False
    assert issue(transport).status_code == 503
    settings.TITANSIGN_EMPLOYEE_CAPTURE_ENABLED = True
    # Master kill switch TITANSIGN_ENABLED=False MUST close capture even if sub-flag is True
    settings.TITANSIGN_ENABLED = False
    assert issue(transport).status_code == 503
    assert transport[2] == []


def test_session_auth_enforces_csrf(transport):
    actor, gateway, calls, _, _ = transport
    request = APIRequestFactory(enforce_csrf_checks=True).post(
        "/candidate", {"document_sha256": "a" * 64}, format="json"
    )
    request.user = actor
    response = EmployeeSessionIssueView.as_view(gateway=gateway)(
        request, request_id=uuid4(), participant_id=uuid4()
    )
    assert response.status_code == 403
    assert calls == []


def test_submission_returns_only_staged_metadata(transport):
    actor, _, calls, session, evidence = transport
    key = uuid4()
    response = submit(transport, HTTP_IDEMPOTENCY_KEY=str(key))
    assert response.status_code == 200
    assert response.data == {"evidence_id": str(evidence), "state": "staged"}
    assert response["Cache-Control"] == "no-store, private"
    assert calls == [
        dict(
            actor=actor,
            session_id=session,
            body=b"{}",
            token="c" * 64,
            idempotency_key=key,
            consent_sha256="a" * 64,
        )
    ]


@pytest.mark.parametrize(
    "headers",
    [
        {"HTTP_X_TITANSIGN_CHALLENGE": "bad"},
        {"HTTP_IDEMPOTENCY_KEY": "bad"},
        {"HTTP_IDEMPOTENCY_KEY": "00000000-0000-0000-0000-000000000000"},
        {"HTTP_CONTENT_ENCODING": "gzip"},
        {"HTTP_X_TITANSIGN_CONSENT_SHA256": ""},
        {"HTTP_X_TITANSIGN_CONSENT_SHA256": "refused"},
    ],
)
def test_invalid_submission_headers_rejected(transport, headers):
    assert submit(transport, **headers).status_code in (400, 415)
    assert transport[2] == []


def test_body_size_content_type_and_query_rejected(transport):
    assert submit(transport, body=b"x" * (MAX_BODY_BYTES + 1)).status_code == 413
    assert issue(transport, content_type="text/plain").status_code == 415
    assert issue(transport, path="/candidate?token=secret").status_code == 400
    assert transport[2] == []


def test_domain_errors_are_not_leaked(transport, monkeypatch):
    def denied(**facts):
        raise SignatureLifecycleError("signature_employee_access_denied")

    monkeypatch.setattr(transport[1], "submit", denied)
    response = submit(transport)
    assert response.status_code == 403
    assert response.data == {"code": "signature_access_denied"}
    assert response["Cache-Control"] == "no-store, private"
