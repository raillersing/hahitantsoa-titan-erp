"""Read-only schema baseline for TitanSign TS-000 / TS-004A."""

import json

import pytest
from django.apps import apps
from django.db import connection


@pytest.mark.django_db
def test_titansign_schema_inventory(capsys):
    """Inventory the migrated test schema without reading any business rows."""
    registered = sorted(
        (
            m
            for m in apps.get_models(include_auto_created=True)
            if m._meta.app_label != "signatures"
        ),
        key=lambda m: m._meta.label,
    )
    managed_tables = {
        model._meta.db_table
        for model in registered
        if model._meta.managed and not model._meta.proxy
    }
    report = []
    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))
        assert not any(t.startswith("signatures_") for t in tables), (
            "TitanSign tables must stay isolated in TITANSIGN_SCHEMA, never public"
        )
        missing = sorted(managed_tables - tables)
        assert not missing, f"Registered managed tables missing: {missing}"
        for model in registered:
            meta = model._meta
            if meta.proxy or not meta.managed:
                continue
            constraints = connection.introspection.get_constraints(cursor, meta.db_table)
            report.append(
                {
                    "model": meta.label,
                    "table": meta.db_table,
                    "auto_created": bool(meta.auto_created),
                    "fields": [field.name for field in meta.concrete_fields],
                    "unique_fields": [field.name for field in meta.concrete_fields if field.unique],
                    "relations": [
                        {
                            "field": field.name,
                            "target": field.related_model._meta.label,
                            "db_constraint": getattr(field, "db_constraint", None),
                        }
                        for field in meta.concrete_fields
                        if field.is_relation and field.related_model is not None
                    ],
                    "declared_constraints": sorted(c.name for c in meta.constraints),
                    "db_constraints": {
                        name: {
                            "columns": details.get("columns"),
                            "unique": bool(details.get("unique")),
                            "primary_key": bool(details.get("primary_key")),
                            "foreign_key": details.get("foreign_key"),
                            "check": bool(details.get("check")),
                            "index": bool(details.get("index")),
                        }
                        for name, details in sorted(constraints.items())
                    },
                }
            )

    labels = {entry["model"].lower() for entry in report}
    assert {"documents.documentinstance", "identity.userroleassignment"} <= labels
    with capsys.disabled():
        print(
            "TITANSIGN_SCHEMA_SUMMARY "
            + json.dumps(
                {
                    "vendor": connection.vendor,
                    "registered_models": len(registered),
                    "managed_tables": len(managed_tables),
                    "physical_tables": len(tables),
                    "other_tables": sorted(tables - managed_tables),
                },
                sort_keys=True,
            )
        )
        for entry in report:
            print("TITANSIGN_SCHEMA_MODEL " + json.dumps(entry, sort_keys=True))


@pytest.mark.django_db
def test_titansign_postgresql_security_catalog(capsys):
    """Capture actual SQL definitions and RLS state in the synthetic test database."""
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL catalog required")

    managed_tables = {
        model._meta.db_table
        for model in apps.get_models(include_auto_created=True)
        if model._meta.managed and not model._meta.proxy and model._meta.app_label != "signatures"
    }
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT rolsuper, rolbypassrls
            FROM pg_roles
            WHERE rolname = current_user
            """
        )
        is_superuser, bypass_rls = cursor.fetchone()
        cursor.execute(
            """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                   c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p')
            ORDER BY c.relname
            """
        )
        tables = {
            name: {"rls": rls, "force_rls": force_rls, "current_role_is_owner": owner}
            for name, rls, force_rls, owner in cursor.fetchall()
            if name in managed_tables
        }
        assert set(tables) == managed_tables
        cursor.execute(
            """
            SELECT c.relname, i.relname, pg_get_indexdef(i.oid)
            FROM pg_index x
            JOIN pg_class c ON c.oid = x.indrelid
            JOIN pg_class i ON i.oid = x.indexrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema() AND x.indisunique AND NOT x.indisprimary
            ORDER BY c.relname, i.relname
            """
        )
        indexes = [row for row in cursor.fetchall() if row[0] in managed_tables]
        cursor.execute(
            """
            SELECT c.relname, x.conname, pg_get_constraintdef(x.oid)
            FROM pg_constraint x
            JOIN pg_class c ON c.oid = x.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema()
            ORDER BY c.relname, x.conname
            """
        )
        constraints = [row for row in cursor.fetchall() if row[0] in managed_tables]
        cursor.execute(
            """
            SELECT tablename, policyname, permissive, cmd, qual, with_check
            FROM pg_policies
            WHERE schemaname = current_schema()
            ORDER BY tablename, policyname
            """
        )
        policies = [row for row in cursor.fetchall() if row[0] in managed_tables]

    summary = {
        "current_role_superuser": is_superuser,
        "current_role_bypass_rls": bypass_rls,
        "managed_tables": len(tables),
        "rls_enabled": sum(table["rls"] for table in tables.values()),
        "force_rls_enabled": sum(table["force_rls"] for table in tables.values()),
        "unique_indexes": len(indexes),
        "sql_constraints": len(constraints),
        "policies": len(policies),
    }
    # This is a baseline, not an assertion that the current role or schema is tenant-safe.
    with capsys.disabled():
        print("TITANSIGN_PG_SUMMARY " + json.dumps(summary, sort_keys=True))
        for name, details in tables.items():
            print("TITANSIGN_PG_TABLE " + json.dumps({"table": name, **details}, sort_keys=True))
        for prefix, entries in (
            ("INDEX", indexes),
            ("CONSTRAINT", constraints),
            ("POLICY", policies),
        ):
            for entry in entries:
                print(f"TITANSIGN_PG_{prefix} " + json.dumps(entry))
