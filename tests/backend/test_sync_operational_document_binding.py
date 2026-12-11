from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from apps.documents import contract_workflow


def _document(scope="titan", document_type="invoice"):
    owner = uuid4()
    return SimpleNamespace(
        effective_contract_application_id=uuid4(),
        document_type=document_type,
        business_scope=scope,
        reservation_draft_id=owner if scope == "titan" else None,
        hahitantsoa_event_draft_id=owner if scope == "hahitantsoa" else None,
    )


@pytest.mark.parametrize("scope", ["titan", "hahitantsoa"])
@pytest.mark.parametrize("document_type", ["invoice", "credit_note", "delivery_note"])
def test_binding_and_cache(scope, document_type, monkeypatch):
    doc = _document(scope, document_type)
    first, second = doc.effective_contract_application_id, uuid4()
    manager = Mock()
    manager.filter.return_value.values_list.return_value = [(first, 1), (second, 3)]
    monkeypatch.setattr(
        contract_workflow, "ContractRevisionApplication", SimpleNamespace(objects=manager)
    )
    cache = {}
    assert contract_workflow.operational_document_binding(doc, cache) == {
        "application_id": str(first),
        "revision": 1,
    }
    doc.effective_contract_application_id = second
    assert contract_workflow.operational_document_binding(doc, cache) == {
        "application_id": str(second),
        "revision": 3,
    }
    doc.effective_contract_application_id = uuid4()
    assert contract_workflow.operational_document_binding(doc, cache) is None
    expected = (
        {
            "reservation_draft_id": doc.reservation_draft_id,
            "hahitantsoa_event_draft_id__isnull": True,
        }
        if scope == "titan"
        else {
            "hahitantsoa_event_draft_id": doc.hahitantsoa_event_draft_id,
            "reservation_draft_id__isnull": True,
        }
    )
    manager.filter.assert_called_once_with(**expected)
    manager.filter.return_value.values_list.assert_called_once_with("pk", "revision_number")


@pytest.mark.parametrize(
    "case",
    ["unbound", "wrong_type", "wrong_scope", "missing_owner", "dual_owner", "opposite_owner"],
)
def test_invalid_binding_skips_query(case, monkeypatch):
    manager = Mock()
    monkeypatch.setattr(
        contract_workflow, "ContractRevisionApplication", SimpleNamespace(objects=manager)
    )
    doc = _document()
    if case == "unbound":
        doc.effective_contract_application_id = None
    elif case == "wrong_type":
        doc.document_type = "contract"
    elif case == "wrong_scope":
        doc.business_scope = "unknown"
    elif case == "missing_owner":
        doc.reservation_draft_id = None
    elif case == "dual_owner":
        doc.hahitantsoa_event_draft_id = uuid4()
    elif case == "opposite_owner":
        doc.reservation_draft_id, doc.hahitantsoa_event_draft_id = None, uuid4()
    assert contract_workflow.operational_document_binding(doc, {}) is None
    manager.filter.assert_not_called()


def test_cache_isolates_dossiers_and_scopes(monkeypatch):
    doc = _document()
    owner, receipt = doc.reservation_draft_id, doc.effective_contract_application_id
    manager = Mock()
    manager.filter.return_value.values_list.side_effect = [[(receipt, 2)], [], []]
    monkeypatch.setattr(
        contract_workflow, "ContractRevisionApplication", SimpleNamespace(objects=manager)
    )
    cache = {}
    assert contract_workflow.operational_document_binding(doc, cache)["revision"] == 2
    doc.reservation_draft_id = uuid4()
    assert contract_workflow.operational_document_binding(doc, cache) is None
    doc.business_scope = "hahitantsoa"
    doc.reservation_draft_id = None
    doc.hahitantsoa_event_draft_id = owner
    assert contract_workflow.operational_document_binding(doc, cache) is None
    assert manager.filter.call_count == 3
