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


def evidence_runtime_grant_statements(schema: str, runtime_role: str) -> tuple[str, ...]:
    """Prepare restricted table grants for an existing non-owner runtime role.

    Requires an independently provisioned role without elevated attributes,
    ownership, inherited privileges or schema CREATE via other grants.
    This does not provision roles or enforce actor-level access to evidence.
    """
    if not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise ValueError("Invalid evidence schema")
    if (
        not isinstance(runtime_role, str)
        or not _SCHEMA.fullmatch(runtime_role)
        or runtime_role == "public"
        or runtime_role.startswith("pg_")
    ):
        raise ValueError("Invalid evidence runtime role")
    namespace = f'"{schema}"'
    role = f'"{runtime_role}"'
    statements = [
        f"REVOKE CREATE ON SCHEMA {namespace} FROM {role}",
        f"GRANT USAGE ON SCHEMA {namespace} TO {role}",
    ]
    for table in _TABLES:
        target = f'{namespace}."{table}"'
        statements.extend(
            [
                f"REVOKE ALL PRIVILEGES ON TABLE {target} FROM PUBLIC, {role}",
                f"GRANT SELECT, INSERT ON TABLE {target} TO {role}",
            ]
        )
    return tuple(statements)
