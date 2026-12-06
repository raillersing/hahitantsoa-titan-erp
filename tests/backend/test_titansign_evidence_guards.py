import pytest

from apps.signatures.evidence_guards import evidence_runtime_grant_statements


def test_runtime_grants_are_scoped_and_read_insert_only():
    statements = evidence_runtime_grant_statements("ts_schema", "ts_runtime")
    assert len(statements) == 8
    assert statements[0] == 'REVOKE CREATE ON SCHEMA "ts_schema" FROM "ts_runtime"'
    assert statements[1] == 'GRANT USAGE ON SCHEMA "ts_schema" TO "ts_runtime"'
    assert sum(s.startswith("REVOKE ALL PRIVILEGES ON TABLE") for s in statements) == 3
    grants = [s for s in statements if s.startswith("GRANT SELECT, INSERT ON TABLE")]
    assert len(grants) == 3
    assert all(s.endswith('TO "ts_runtime"') for s in grants)
    assert all('"ts_schema".' in s for s in grants)


@pytest.mark.parametrize("role", ["public", "pg_read_all_data", "", "a;drop", "A", None, "a" * 64])
def test_invalid_runtime_role_rejected(role):
    with pytest.raises(ValueError, match="Invalid evidence runtime role"):
        evidence_runtime_grant_statements("ts_schema", role)


@pytest.mark.parametrize("schema", ["", "x.y", 'x"y', None])
def test_invalid_schema_rejected(schema):
    with pytest.raises(ValueError, match="Invalid evidence schema"):
        evidence_runtime_grant_statements(schema, "ts_runtime")
