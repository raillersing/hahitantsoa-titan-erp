"""Database router isolating TitanSign migrations to its dedicated PostgreSQL schema.

Normal ERP `migrate` runs on `public` (and pytest-django test DB setup) skip
`apps.signatures` safely without mutating `public` or triggering the dedicated
schema guard in `0001_initial.py`. Dedicated schema migrations run via
`manage.py migrate_titansign` (or explicit `SET search_path TO "<schema>"`).
"""

from __future__ import annotations

import re

from django.conf import settings
from django.db import connections

_SCHEMA_RE = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def _valid_titansign_schema() -> str | None:
    schema = getattr(settings, "TITANSIGN_SCHEMA", None)
    if (
        not isinstance(schema, str)
        or not _SCHEMA_RE.fullmatch(schema)
        or schema in {"public", "information_schema"}
        or schema.startswith("pg_")
    ):
        return None
    return schema


class TitanSignSchemaRouter:
    """Route `signatures` ORM queries to `default` and isolate migrations to `TITANSIGN_SCHEMA`."""

    app_label = "signatures"

    def db_for_read(self, model, **hints):
        return None

    def db_for_write(self, model, **hints):
        return None

    def allow_relation(self, obj1, obj2, **hints):
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if app_label != self.app_label:
            return None
        schema = _valid_titansign_schema()
        if schema is None:
            return False
        conn = connections[db]
        if conn.vendor != "postgresql":
            return False
        with conn.cursor() as cursor:
            cursor.execute("SELECT pg_catalog.current_schema()")
            row = cursor.fetchone()
        return row == (schema,)
