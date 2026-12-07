import pytest

from apps.signatures.evidence_guards import (
    audit_guard_statements,
    audit_writer_grant_statements,
    evidence_runtime_grant_statements,
)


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


def test_audit_writer_grants_only_insert():
    statements = audit_writer_grant_statements("ts_schema", "ts_writer")
    assert len(statements) == 4
    assert statements[-1].startswith("GRANT INSERT ON TABLE")
    assert "signatureevidenceaccessevent" in statements[-1]
    assert "SELECT" not in statements[-1]


def test_audit_guard_covers_three_mutations():
    statements = audit_guard_statements("ts_schema")
    assert len(statements) == 2
    assert "BEFORE UPDATE OR DELETE OR TRUNCATE" in statements[1]
    assert "signatureevidenceaccessevent" in statements[1]


@pytest.mark.parametrize("schema", ["", "x.y", 'x"y', None])
def test_invalid_audit_schema_rejected(schema):
    with pytest.raises(ValueError, match="Invalid evidence schema"):
        audit_guard_statements(schema)
    with pytest.raises(ValueError, match="Invalid evidence schema"):
        audit_writer_grant_statements(schema, "ts_writer")


@pytest.mark.parametrize("role", ["public", "pg_read_all_data", "", "a;drop"])
def test_invalid_audit_writer_rejected(role):
    with pytest.raises(ValueError, match="Invalid evidence runtime role"):
        audit_writer_grant_statements("ts_schema", role)
