"""Exercise real Django migration history in a dedicated PostgreSQL schema."""

import os
import subprocess
import sys

import pytest


def test_candidate_migrations_postgresql():
    port = os.environ.get("TITANSIGN_TEST_POSTGRES_PORT", "5432")
    if (
        os.environ.get("POSTGRES_DB") != "titansign_ci_schema"
        or os.environ.get("POSTGRES_USER") != "titansign_ci"
        or os.environ.get("POSTGRES_HOST") != "localhost"
        or not port.isascii()
        or not port.isdecimal()
        or not 1 <= int(port) <= 65535
        or os.environ.get("POSTGRES_PORT") != port
    ):
        pytest.skip("Requires dedicated TitanSign CI PostgreSQL")
    script = r"""
import os
import sys
from datetime import timedelta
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
        'PASSWORD': 'titansign_ci', 'HOST': 'localhost', 'PORT': os.environ['POSTGRES_PORT'],
    }},
    USE_TZ=True,
)
import django
django.setup()
from django.core.management import call_command
from django.db import connection, DatabaseError, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.exceptions import IrreversibleError
from django.utils import timezone
from apps.signatures.erp_issuance import AuthorizedRevision, ERPDocumentRevision, issue_erp_request
from apps.signatures.evidence_guards import require_evidence_append_only_guards
from apps.signatures.fields import SignatureField
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import SignatureRequest, SignatureRequestPolicy
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule
from apps.signatures.policy_repository import load_request_policy
from apps.signatures.request_issuance import ParticipantIdentity

with connection.cursor() as cursor:
    cursor.execute('CREATE SCHEMA ' + schema)
try:
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO ' + schema)
        cursor.execute('SET statement_timeout TO 5000')
    target = [('signatures', '0002_candidate_guards')]
    MigrationExecutor(connection).migrate([('signatures', '0001_initial')])
    request = SignatureRequest.objects.create(
        tenant_id=uuid4(), revision_id=uuid4(), document_sha256='a' * 64,
        policy_sha256='b' * 64, expires_at=timezone.now() + timedelta(hours=1),
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE FUNCTION ts_reject_audit_mutation() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END; $$"
        )
    try:
        MigrationExecutor(connection).migrate(target)
    except DatabaseError as exc:
        assert exc.__cause__.sqlstate == '42723'
    else:
        raise AssertionError('Migration unexpectedly accepted a conflicting guard')
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT to_regclass('titansign_finalization_outbox'), "
            "to_regclass('ts_one_live_request_per_revision')"
        )
        assert cursor.fetchone() == (None, None)
        cursor.execute("DROP FUNCTION ts_reject_audit_mutation()")
    assert MigrationExecutor(connection).migration_plan(target)
    assert SignatureRequest.objects.get(pk=request.pk).policy_sha256 == 'b' * 64
    MigrationExecutor(connection).migrate(target)
    call_command('makemigrations', 'signatures', check=True, dry_run=True, verbosity=3)
    executor = MigrationExecutor(connection)
    assert executor.migration_plan(target) == []
    assert SignatureRequest.objects.get(pk=request.pk).policy_sha256 == 'b' * 64
    with connection.cursor() as cursor:
        require_evidence_append_only_guards(cursor, schema=schema)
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
    MigrationExecutor(connection).migrate([('signatures', '0003_signature_request_policy')])
    assert SignatureRequest.objects.get(pk=request.pk).policy_sha256 == 'b' * 64
    assert not SignatureRequestPolicy.objects.exists()
    target_revision = ERPDocumentRevision(request.tenant_id, 'titan', uuid4(), uuid4())
    methods = frozenset({'native'})
    policy = SignaturePolicySnapshot(
        'contract', 1, 'v1', 300, (SignatureRoleRule('client', methods),),
        (SignatureField(1, 0, 0, 100, 100, 'client'),),
    )
    options = dict(
        actor_id=uuid4(), target=target_revision,
        resolve_authorized_revision=lambda actor, target, alias: AuthorizedRevision(
            target, 'contract', 'a' * 64, 1, (ParticipantIdentity('client', 'person-a'),), methods
        ),
        policies={(request.tenant_id, 'titan', 'contract'): policy},
    )
    with transaction.atomic():
        issued = issue_erp_request(**options)
        assert SignatureRequestPolicy.objects.filter(pk=issued.pk).exists()
        transaction.set_rollback(True)
    assert not SignatureRequest.objects.filter(pk=issued.pk).exists()
    assert not SignatureRequestPolicy.objects.exists()
    role = 'ts_policy_app_' + uuid4().hex
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER')
        cursor.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"')
        cursor.execute(
            'GRANT SELECT, INSERT, UPDATE (state) ON signatures_signaturerequest '
            f'TO "{role}"'
        )
        cursor.execute(f'GRANT SELECT, INSERT ON signatures_signatureparticipant TO "{role}"')
        cursor.execute(f'GRANT SELECT, INSERT ON signatures_signaturerequestpolicy TO "{role}"')
    try:
        with connection.cursor() as cursor:
            cursor.execute(f'SET ROLE "{role}"')
        issued = issue_erp_request(**options)
        assert load_request_policy(tenant_id=request.tenant_id, request_id=issued.pk) == (policy, 1)
        for statement in (
            'UPDATE signatures_signaturerequestpolicy SET payload = payload',
            'DELETE FROM signatures_signaturerequestpolicy',
            'TRUNCATE signatures_signaturerequestpolicy',
            'ALTER TABLE signatures_signaturerequestpolicy DISABLE TRIGGER ts_policy_append_only',
            "UPDATE signatures_signaturerequest SET policy_sha256 = repeat('0', 64)",
        ):
            try:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(statement)
            except DatabaseError as exc:
                assert exc.__cause__.sqlstate == '42501'
            else:
                raise AssertionError('Restricted role exceeded snapshot privileges')
    finally:
        with connection.cursor() as cursor:
            cursor.execute('RESET ROLE')
            cursor.execute(f'DROP OWNED BY "{role}"')
            cursor.execute(f'DROP ROLE "{role}"')
    for tenant_id, request_id in ((uuid4(), issued.pk), (request.tenant_id, request.pk)):
        try:
            load_request_policy(tenant_id=tenant_id, request_id=request_id)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_policy_unavailable'
        else:
            raise AssertionError('Missing or foreign snapshot was accepted')
    try:
        with transaction.atomic():
            SignatureRequestPolicy.objects.create(request=request, payload='[]')
    except DatabaseError as exc:
        assert exc.__cause__.sqlstate == '23514'
    else:
        raise AssertionError('Payload with divergent digest was accepted')
    for statement in (
        'UPDATE signatures_signaturerequestpolicy SET payload = payload',
        'DELETE FROM signatures_signaturerequestpolicy',
        'TRUNCATE signatures_signaturerequestpolicy',
        "UPDATE signatures_signaturerequest SET policy_sha256 = repeat('0', 64)",
    ):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(statement)
        except DatabaseError as exc:
            assert exc.__cause__.sqlstate == '55000'
        else:
            raise AssertionError('Immutable snapshot was mutated')
finally:
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO public')
        cursor.execute('DROP SCHEMA ' + schema + ' CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=90, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
