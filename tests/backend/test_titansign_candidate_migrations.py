"""Exercise real Django migration history in a dedicated PostgreSQL schema."""

import os
import subprocess
import sys

import pytest


def test_candidate_migrations_postgresql():
    if (
        os.environ.get("POSTGRES_DB") != "titansign_ci_schema"
        or os.environ.get("POSTGRES_USER") != "titansign_ci"
        or os.environ.get("POSTGRES_HOST") != "localhost"
        or os.environ.get("POSTGRES_PORT") != "5432"
    ):
        pytest.skip("Requires dedicated TitanSign CI PostgreSQL")
    script = r"""
import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings
schema = 'ts_migrate_' + uuid4().hex
settings.configure(
    INSTALLED_APPS=['apps.signatures'],
    TITANSIGN_SCHEMA=schema,
    DATABASES={'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'titansign_ci_schema', 'USER': 'titansign_ci',
        'PASSWORD': 'titansign_ci', 'HOST': 'localhost', 'PORT': '5432',
    }},
    USE_TZ=True,
)
import django
django.setup()
from django.core.management import call_command
from django.db import connection, DatabaseError, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.exceptions import IrreversibleError
from apps.signatures.models import SignatureRequest

with connection.cursor() as cursor:
    cursor.execute('CREATE SCHEMA ' + schema)
try:
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO ' + schema)
        cursor.execute('SET statement_timeout TO 5000')
    target = [('signatures', '0002_candidate_guards')]
    MigrationExecutor(connection).migrate(target)
    call_command('makemigrations', 'signatures', check=True, dry_run=True, verbosity=0)
    executor = MigrationExecutor(connection)
    assert executor.migration_plan(target) == []
    assert SignatureRequest.objects.count() == 0
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = %s", [schema]
        )
        tables = {row[0] for row in cursor.fetchall()}
        assert len(tables) == 9, tables
        assert 'titansign_finalization_outbox' in tables
        cursor.execute(
            "SELECT indexname FROM pg_catalog.pg_indexes WHERE schemaname = %s", [schema]
        )
        assert 'ts_one_live_request_per_revision' in {row[0] for row in cursor.fetchall()}
    for table in (
        'signatures_signatureconsumptionreceipt',
        'signatures_signaturerecord',
        'signatures_signatureevidenceenvelope',
        'signatures_signatureevidenceaccessevent',
        'titansign_finalization_outbox',
    ):
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute('TRUNCATE ' + table)
        except DatabaseError as exc:
            # Foreign-key references may reject truncation before the trigger.
            assert exc.__cause__.sqlstate in ('55000', '0A000')
        else:
            raise AssertionError('Protected table truncated: ' + table)
    try:
        executor.migrate([('signatures', '0001_initial')])
    except IrreversibleError:
        pass
    else:
        raise AssertionError('Destructive reverse migration accepted')
finally:
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO public')
        cursor.execute('DROP SCHEMA ' + schema + ' CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=90, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
