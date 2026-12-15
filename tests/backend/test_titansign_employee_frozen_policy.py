from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest


@pytest.mark.parametrize(
    ("consent_version", "matching_pdf", "pages", "error_code"),
    [
        ("v1", True, 2, None),
        ("v2", True, 2, "signature_policy_unavailable"),
        ("v1", False, 2, "signature_operational_target_invalid"),
        ("v1", True, 3, "signature_operational_target_invalid"),
    ],
)
def test_employee_capture_uses_issued_policy(
    settings, monkeypatch, consent_version, matching_pdf, pages, error_code
):
    if not any(app.split(".")[:2] == ["apps", "signatures"] for app in settings.INSTALLED_APPS):
        settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, "apps.signatures"]

    from apps.signatures import erp_runtime_gateway, erp_sync_adapter, policy_repository
    from apps.signatures.lifecycle import SignatureLifecycleError

    tenant_id = uuid4()
    request = SimpleNamespace(pk=uuid4(), revision_id=uuid4(), document_sha256="a" * 64)
    policy = SimpleNamespace(consent_version=consent_version)
    load_policy = Mock(return_value=(policy, 2))
    monkeypatch.setattr(policy_repository, "load_request_policy", load_policy)
    monkeypatch.setattr(
        erp_runtime_gateway,
        "build_default_erp_policies",
        Mock(side_effect=AssertionError("capture cannot consult the current policy catalogue")),
    )
    monkeypatch.setattr(
        erp_sync_adapter,
        "_load_operational_revision_with_bytes",
        Mock(
            return_value=SimpleNamespace(
                pdf_bytes=b"synthetic",
                pdf_sha256=request.document_sha256 if matching_pdf else "b" * 64,
            )
        ),
    )
    monkeypatch.setattr(erp_runtime_gateway, "read_pdf_page_count_pypdf", Mock(return_value=pages))

    resolve = erp_runtime_gateway.LazyERPEmployeeCaptureGateway()._resolve_request_policy_and_pages
    if error_code is None:
        assert resolve(schema="titansign_test", tenant_id=tenant_id, req=request) == (policy, 2)
    else:
        with pytest.raises(SignatureLifecycleError) as exc:
            resolve(schema="titansign_test", tenant_id=tenant_id, req=request)
        assert exc.value.code == error_code

    load_policy.assert_called_once_with(tenant_id=tenant_id, request_id=request.pk, using="default")
