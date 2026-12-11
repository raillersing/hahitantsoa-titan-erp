from unittest.mock import Mock
from uuid import uuid4

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.billing import current_contract_finance_views as views


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
def test_current_finance_route_contract(scope, settings, monkeypatch):
    settings.CONTRACT_SCAN_REVIEW_API_ENABLED = True
    actor = Mock()
    actor.is_authenticated = True
    dossier_id = uuid4()
    payload = {
        "scope": scope,
        "dossier_id": str(dossier_id),
        "application_id": str(uuid4()),
        "revision": 3,
        "state": "available",
        "effective_contract_total": "100.00",
        "commercial_received": "120.00",
        "executed_commercial_refunds": "30.00",
        "pending_billing_refunds": "0.00",
        "commercial_net": "90.00",
        "remaining_due": "10.00",
        "overpayment": "0.00",
        "caution_received": "20.00",
        "night_security_received": "5.00",
        "accounting_ledger": {"requires_review": False, "invoices": []},
    }
    service = Mock(return_value=payload)
    monkeypatch.setattr(views, "get_current_contract_finance", service)
    # Transport contract only; real role checks belong to the integrated API tests.
    monkeypatch.setattr(views.CurrentContractFinanceAPIView, "permission_classes", [])
    request = APIRequestFactory().get("/")
    force_authenticate(request, user=actor)
    response = views.CurrentContractFinanceAPIView.as_view()(
        request, scope=scope, dossier_id=dossier_id
    )
    assert response.status_code == 200
    assert response.data == payload
    assert response["Cache-Control"] == "private, no-store"
    service.assert_called_once_with(scope=scope, dossier_id=dossier_id, actor=actor)


@pytest.mark.parametrize("scope, enabled", [("unknown", True), ("titan", False)])
def test_current_finance_feature_and_scope_guard(scope, enabled, settings, monkeypatch):
    settings.CONTRACT_SCAN_REVIEW_API_ENABLED = enabled
    service = Mock()
    monkeypatch.setattr(views, "get_current_contract_finance", service)
    monkeypatch.setattr(views.CurrentContractFinanceAPIView, "permission_classes", [])
    response = views.CurrentContractFinanceAPIView.as_view()(
        APIRequestFactory().get("/"), scope=scope, dossier_id=uuid4()
    )
    assert response.status_code == 404
    assert response["Cache-Control"] == "private, no-store"
    service.assert_not_called()
