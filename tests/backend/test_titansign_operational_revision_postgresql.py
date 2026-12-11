"""Opt-in Django test database recipe; never targets a configured production DB.

Run with the project's authorized PostgreSQL pytest-django profile. No direct
DSN or automatic connection outside the test database harness.
"""

from hashlib import sha256
from importlib import import_module
from uuid import uuid4

import pytest

pytest.importorskip("django")
pytest.importorskip("pytest_django")

from django.db import DatabaseError, connection, transaction

from apps.signatures.operational_revision_store import revision_schema_statements


@pytest.mark.django_db(transaction=True)
def test_postgresql_snapshot_digest_and_append_only():
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL test database required")
    schema = "ts_oprev_test_" + uuid4().hex
    table = f'"{schema}"."titansign_operational_revision"'
    migration = import_module("apps.signatures.migrations.0004_operational_document_revision")
    assert migration.revision_schema_statements(schema) == revision_schema_statements(schema)
    data = b"%PDF-1.7\nfixture\n%%EOF\n"
    digest = sha256(data).hexdigest()
    row = [
        uuid4(),
        uuid4(),
        "titan",
        uuid4(),
        uuid4(),
        None,
        "titan.proforma.v1",
        None,
        digest,
        len(data),
        data,
    ]
    insert = (
        f"INSERT INTO {table} (revision_id, tenant_id, activity, dossier_id, document_id, "
        "event_id, template_key, application_id, pdf_sha256, pdf_size, pdf_bytes) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
    )
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE SCHEMA "{schema}"')
            cursor.execute(f'''CREATE FUNCTION "{schema}"."ts_reject_evidence_mutation"()
                RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
                RAISE EXCEPTION 'append only' USING ERRCODE = '55000'; END; $$''')
            for statement in migration.revision_schema_statements(schema):
                cursor.execute(statement)
            cursor.execute(insert, row)
            for statement in (
                f"UPDATE {table} SET pdf_bytes = pdf_bytes",
                f"DELETE FROM {table}",
                f"TRUNCATE {table}",
            ):
                with pytest.raises(DatabaseError), transaction.atomic():
                    cursor.execute(statement)
            bad = [uuid4(), row[1], row[2], row[3], uuid4(), *row[5:]]
            bad[8] = "0" * 64
            with pytest.raises(DatabaseError), transaction.atomic():
                cursor.execute(insert, bad)
            duplicate = [uuid4(), *row[1:]]
            with pytest.raises(DatabaseError), transaction.atomic():
                cursor.execute(insert, duplicate)
            cursor.execute(f"SELECT pdf_bytes, pdf_sha256 FROM {table}")
            got = cursor.fetchall()
            assert len(got) == 1 and bytes(got[0][0]) == data and got[0][1] == digest
        # The fixture schema and evidence vanish by transaction rollback, not a
        # destructive migration or cleanup operation against existing tables.
        transaction.set_rollback(True)
