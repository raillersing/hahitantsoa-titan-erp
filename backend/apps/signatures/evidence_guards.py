"""Candidate PostgreSQL append-only guards, not installed in the ERP.

These statements protect three evidence tables against ordinary mutation.
They are not a defense against database owners or privileged DDL. A reviewed
migration, distinct runtime role and controlled retention/rotation are required.
"""

import re

_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_TABLES = (
    "signatures_signatureconsumptionreceipt",
    "signatures_signaturerecord",
    "signatures_signatureevidenceenvelope",
)


def evidence_guard_statements(schema: str) -> tuple[str, ...]:
    """Return schema-qualified DDL for a reviewed migration or isolated test.

    No SQL is executed here. The caller must install the entire set atomically.
    Only fixed table names and a validated, quoted schema identifier are used.
    """
    if not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise ValueError("Invalid evidence schema")
    namespace = f'"{schema}"'
    function = f'{namespace}."ts_reject_evidence_mutation"'
    statements = [
        f"CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "BEGIN RAISE EXCEPTION 'TitanSign evidence is append-only' "
        "USING ERRCODE = '55000'; END; $$"
    ]
    for table in _TABLES:
        statements.append(
            "CREATE TRIGGER ts_evidence_append_only BEFORE UPDATE OR DELETE OR TRUNCATE "
            f'ON {namespace}."{table}" FOR EACH STATEMENT EXECUTE FUNCTION {function}()'
        )
    return tuple(statements)
