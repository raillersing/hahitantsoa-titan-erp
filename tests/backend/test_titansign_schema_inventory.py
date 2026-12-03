"""Read-only schema baseline for TitanSign TS-000 / TS-004A."""

import json

import pytest
from django.apps import apps
from django.db import connection


@pytest.mark.django_db
def test_titansign_schema_inventory(capsys):
    """Inventory the migrated test schema without reading any business rows."""
    registered = sorted(apps.get_models(include_auto_created=True), key=lambda m: m._meta.label)
    managed_tables = {
        model._meta.db_table
        for model in registered
        if model._meta.managed and not model._meta.proxy
    }
    report = []
    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))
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
                    "unique_fields": [
                        field.name for field in meta.concrete_fields if field.unique
                    ],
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
