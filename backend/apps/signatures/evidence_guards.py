"""Candidate PostgreSQL append-only guards, not installed in the ERP.

These statements protect three evidence tables against ordinary mutation.
They are not a defense against database owners or privileged DDL. A reviewed
migration, distinct runtime role and controlled retention/rotation are required.
"""

import re

_AUDIT_TABLE = "signatures_signatureevidenceaccessevent"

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


class EvidencePrivilegeError(ValueError):
    """The candidate evidence runtime role does not meet the restricted profile."""


def require_evidence_runtime_privileges(cursor, *, schema: str, runtime_role: str) -> None:
    """Read-only PostgreSQL 18 preflight for the three evidence tables.

    Requires a dedicated role with no explicit role memberships, elevated
    attributes, schema ownership or database ownership. The caller must run
    against trusted catalog state and prevent concurrent privilege changes.
    This is not a general database security audit or actor authorization check.
    """
    _require_runtime_privileges(cursor, schema, runtime_role, _TABLES, allow_read=True)


def _require_runtime_privileges(cursor, schema, runtime_role, tables, *, allow_read):
    # Validate identifiers without executing generated grants.
    evidence_runtime_grant_statements(schema, runtime_role)
    cursor.execute(
        """
        SELECT r.oid,
               r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
               OR r.rolreplication OR r.rolbypassrls,
               EXISTS (
                   SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member = r.oid
               ),
               d.datdba = r.oid
        FROM pg_catalog.pg_roles r
        CROSS JOIN pg_catalog.pg_database d
        WHERE r.rolname = %s AND d.datname = pg_catalog.current_database()
        """,
        [runtime_role],
    )
    role = cursor.fetchone()
    if role is None or any(role[1:]):
        raise EvidencePrivilegeError("evidence_runtime_role_unsafe")
    role_oid = role[0]

    cursor.execute(
        """
        SELECT n.oid, n.nspowner = %s,
               pg_catalog.has_schema_privilege(%s, n.oid, 'USAGE'),
               pg_catalog.has_schema_privilege(%s, n.oid, 'CREATE'),
               pg_catalog.has_schema_privilege(%s, n.oid, 'USAGE WITH GRANT OPTION')
        FROM pg_catalog.pg_namespace n WHERE n.nspname = %s
        """,
        [role_oid, role_oid, role_oid, role_oid, schema],
    )
    namespace = cursor.fetchone()
    if namespace is None or namespace[1] or not namespace[2] or any(namespace[3:]):
        raise EvidencePrivilegeError("evidence_runtime_schema_unsafe")

    for table in tables:
        cursor.execute(
            """
            SELECT c.oid, c.relowner = %s
            FROM pg_catalog.pg_class c
            WHERE c.relnamespace = %s AND c.relname = %s AND c.relkind = 'r'
            """,
            [role_oid, namespace[0], table],
        )
        target = cursor.fetchone()
        if target is None or target[1]:
            raise EvidencePrivilegeError("evidence_runtime_table_unsafe")

        cursor.execute(
            """
            SELECT pg_catalog.has_table_privilege(%s, %s, 'SELECT'),
                   pg_catalog.has_table_privilege(%s, %s, 'INSERT'),
                   pg_catalog.has_table_privilege(
                       %s, %s, 'UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER, MAINTAIN'
                   ),
                   pg_catalog.has_any_column_privilege(%s, %s, 'UPDATE, REFERENCES'),
                   pg_catalog.has_any_column_privilege(
                       %s, %s, 'SELECT WITH GRANT OPTION, INSERT WITH GRANT OPTION'
                   ),
                   pg_catalog.has_any_column_privilege(%s, %s, 'SELECT')
            """,
            [role_oid, target[0]] * 6,
        )
        privileges = cursor.fetchone()
        if (
            privileges is None
            or privileges[0] != allow_read
            or not privileges[1]
            or any(privileges[2:5])
            or privileges[5] != allow_read
        ):
            raise EvidencePrivilegeError("evidence_runtime_table_unsafe")


def audit_guard_statements(schema: str) -> tuple[str, ...]:
    """Candidate statement-level guards for the separate access audit table."""
    if not isinstance(schema, str) or not _SCHEMA.fullmatch(schema):
        raise ValueError("Invalid evidence schema")
    namespace = f'"{schema}"'
    function = f'{namespace}."ts_reject_audit_mutation"'
    return (
        f"CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "BEGIN RAISE EXCEPTION 'TitanSign audit is append-only' "
        "USING ERRCODE = '55000'; END; $$",
        "CREATE TRIGGER ts_audit_append_only BEFORE UPDATE OR DELETE OR TRUNCATE "
        f'ON {namespace}."{_AUDIT_TABLE}" FOR EACH STATEMENT EXECUTE FUNCTION {function}()',
    )


def audit_writer_grant_statements(schema: str, writer_role: str) -> tuple[str, ...]:
    """Prepare explicit INSERT-only privileges; never execute DDL automatically."""
    schema_grants = evidence_runtime_grant_statements(schema, writer_role)[:2]
    target = f'"{schema}"."{_AUDIT_TABLE}"'
    role = f'"{writer_role}"'
    return (
        *schema_grants,
        f"REVOKE ALL PRIVILEGES ON TABLE {target} FROM PUBLIC, {role}",
        f"GRANT INSERT ON TABLE {target} TO {role}",
    )


def require_audit_writer_privileges(cursor, *, schema: str, writer_role: str) -> None:
    """Reject unsafe effective privileges on the audit table, including column reads."""
    _require_runtime_privileges(cursor, schema, writer_role, (_AUDIT_TABLE,), allow_read=False)


def require_evidence_append_only_guards(cursor, *, schema: str) -> None:
    """Check the installed definitions, independently of the effective role grants."""
    evidence_ddl = evidence_guard_statements(schema)
    audit_ddl = audit_guard_statements(schema)
    for tables, trigger_name, function_name, ddl in (
        (_TABLES, "ts_evidence_append_only", "ts_reject_evidence_mutation", evidence_ddl),
        ((_AUDIT_TABLE,), "ts_audit_append_only", "ts_reject_audit_mutation", audit_ddl),
    ):
        # Statement-level BEFORE UPDATE (16), DELETE (8), TRUNCATE (32), BEFORE (2).
        cursor.execute(
            """
            SELECT c.relname, t.tgenabled, t.tgtype, t.tgqual IS NULL, t.tgnargs,
                   fn.nspname, p.proname, l.lanname, p.prosecdef, p.prosrc,
                   p.proconfig IS NULL, t.tgisinternal
            FROM pg_catalog.pg_trigger t
            JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
            JOIN pg_catalog.pg_namespace fn ON fn.oid = p.pronamespace
            JOIN pg_catalog.pg_language l ON l.oid = p.prolang
            WHERE n.nspname = %s AND t.tgname = %s AND c.relname = ANY(%s)
              AND c.relkind = 'r' AND t.tgattr = ''::pg_catalog.int2vector
            """,
            (schema, trigger_name, list(tables)),
        )
        expected = {
            (
                table,
                "O",
                58,
                True,
                0,
                schema,
                function_name,
                "plpgsql",
                False,
                ddl[0].split("$$")[1],
                True,
                False,
            )
            for table in tables
        }
        if set(cursor.fetchall()) != expected:
            raise EvidencePrivilegeError("Evidence append-only guard attestation failed")
