import pytest

from apps.billing.commercial_ledger import document_binding_conflicts, invalid_correction_links


@pytest.mark.parametrize(
    "prefix,app_prefix",
    [
        ("document_instance", "contract_revision_application"),
        ("credit_notes__document_instance", "credit_notes__contract_revision_application"),
    ],
)
@pytest.mark.parametrize(
    "app,doc,expected",
    [
        (None, None, False),
        (None, "v1", False),
        ("v2", "v2", False),
        ("v2", "v1", True),
        ("v2", None, True),
    ],
)
def test_binding(prefix, app_prefix, app, doc, expected):
    row = {app_prefix + "_id": app, prefix + "__effective_contract_application_id": doc}
    assert document_binding_conflicts(row, prefix, app_prefix) is expected


@pytest.mark.parametrize(
    "parents,expected",
    [
        ({}, set()),
        ({"a": None}, set()),
        ({"a": "b", "b": None}, set()),
        ({"a": "x"}, {"a"}),
        ({"a": "a"}, {"a"}),
        ({"a": "b", "b": "a"}, {"a", "b"}),
        ({"x": "a", "a": "b", "b": "a"}, {"a", "b"}),
        ({"a": "b", "b": "c", "c": "a", "d": None}, {"a", "b", "c"}),
        ({"a": "b", "b": "missing", "c": "b"}, {"b"}),
        ({"a": "c", "b": "c", "c": None}, set()),
        ({"x": "y", "y": "x", "a": "b", "b": "a"}, {"x", "y", "a", "b"}),
        ({str(i): str(i + 1) if i < 5000 else None for i in range(5001)}, set()),
    ],
)
def test_graph(parents, expected):
    rows = {key: {"corrected_invoice_id": value} for key, value in parents.items()}
    assert invalid_correction_links(rows) == expected
    assert {key: row["corrected_invoice_id"] for key, row in rows.items()} == parents
