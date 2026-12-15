"""Real PostgreSQL qualification for migration 0005 & least-privilege runtime provisioning."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_migration_0005_and_least_privilege_provisioning_postgresql():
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
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings

schema = 'ts_prov_' + uuid4().hex
role = 'ts_rt_' + uuid4().hex
settings.configure(
    INSTALLED_APPS=['apps.signatures'],
    TITANSIGN_SCHEMA=schema,
    DATABASES={
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': 'titansign_ci_schema',
            'USER': 'titansign_ci',
            'PASSWORD': 'titansign_ci',
            'HOST': 'localhost',
            'PORT': os.environ['POSTGRES_PORT'],
        }
    },
    USE_TZ=True,
)
import django
django.setup()

from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor

from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
)
from apps.signatures.operational_finalization import (
    ProjectionStatus,
    consume_operational_outbox_event_atomic,
)
from apps.signatures.operational_issuance import OperationalTarget
from apps.signatures.operational_revision_store import OperationalRevision
from apps.signatures.outbox_store import OutboxCandidate, stage_outbox_candidate
from apps.signatures.provisioning import (
    operational_runtime_grant_statements,
    require_operational_runtime_ready,
)

ORIG_PDF = b'%PDF-1.7\nprov-original\n%%EOF\n'
SIGNED_PDF = b'%PDF-1.7\nprov-signed\n%%EOF\n'

with connection.cursor() as cursor:
    cursor.execute(f'CREATE SCHEMA "{schema}"')
try:
    with connection.cursor() as cursor:
        cursor.execute(f'SET search_path TO "{schema}"')
        cursor.execute('SET statement_timeout TO 5000')

    executor = MigrationExecutor(connection)
    executor.migrate([('signatures', '0005_projection_and_offline_replay')])
    call_command('makemigrations', 'signatures', check=True, dry_run=True, verbosity=2)
    assert MigrationExecutor(connection).migration_plan(
        [('signatures', '0005_projection_and_offline_replay')]
    ) == []

    # 0005 must be irreversible
    try:
        MigrationExecutor(connection).migrate(
            [('signatures', '0004_operational_document_revision')]
        )
    except IrreversibleError:
        pass
    else:
        raise AssertionError('Migration 0005 unexpectedly allowed destructive rollback')

    # Provision restricted non-superuser runtime role
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER')
        for stmt in operational_runtime_grant_statements(schema, role):
            cursor.execute(stmt)

    try:
        with connection.cursor() as cursor:
            cursor.execute(f'SET ROLE "{role}"')
            require_operational_runtime_ready(cursor, schema=schema)

        # Exercise outbox + projection + offline replay AS restricted runtime role
        tenant_id = uuid4()
        dossier_id = uuid4()
        document_id = uuid4()
        revision_id = uuid4()
        request_id = uuid4()
        event_id = uuid4()
        application_id = uuid4()
        orig_sha = sha256(ORIG_PDF).hexdigest()
        signed_sha = sha256(SIGNED_PDF).hexdigest()
        policy_sha = 'a' * 64
        target = OperationalTarget(
            tenant_id=tenant_id,
            activity='titan',
            dossier_id=dossier_id,
            document_id=document_id,
            revision_id=revision_id,
            event_id=event_id,
        )
        revision = OperationalRevision(
            target=target,
            template_key='titan.delivery_note.v1',
            application_id=application_id,
            pdf_sha256=orig_sha,
            pdf_bytes=ORIG_PDF,
        )
        binding = FinalizationBinding(
            tenant_id=tenant_id,
            request_id=request_id,
            revision_id=revision_id,
            original_sha256=orig_sha,
            policy_sha256=policy_sha,
            final_sha256=signed_sha,
            roles=(
                ExpectedRoleEvidence(
                    participant_id=uuid4(),
                    role='client',
                    evidence_id=uuid4(),
                    manifest_sha256='b' * 64,
                    key_ref='ergon-v1',
                ),
            ),
        )
        candidate = OutboxCandidate(
            event_id=uuid4(),
            tenant_id=tenant_id,
            request_id=request_id,
            revision_id=revision_id,
            original_sha256=orig_sha,
            final_sha256=signed_sha,
            manifest_sha256=finalization_manifest(binding),
        )
        with transaction.atomic():
            stage_outbox_candidate(candidate, schema=schema)

        projected_events = []
        state, receipt = consume_operational_outbox_event_atomic(
            schema=schema,
            resolve_operational_inputs=lambda c, a: (revision, binding, SIGNED_PDF),
            verify_signed_pdf=lambda o, s, r, b: None,
            apply_erp_projection=lambda rec, alias: projected_events.append(rec.outbox_event_id),
        )
        assert state == 'delivered' and receipt is not None
        assert receipt.projection_status is ProjectionStatus.PROJECTED
        assert projected_events == [candidate.event_id]

        # Offline ticket single-use consumption as restricted runtime role
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from apps.signatures.sync.offline_replay_store import consume_offline_ticket_once
            from apps.signatures.sync.offline_ticket import OfflineScope, issue_offline_ticket
        except ImportError:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    f'INSERT INTO "{schema}"."titansign_offline_ticket_consumption" ('
                    'tenant_id, ticket_id, request_id, revision_id, participant_id, '
                    'device_id, provider, document_sha256, policy_sha256, '
                    'consent_sha256, envelope_sha256, key_id'
                    ') VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    [
                        tenant_id, uuid4(), request_id, revision_id, uuid4(), uuid4(),
                        'native_web', orig_sha, policy_sha, 'c' * 64, 'd' * 64, 'ergon-off-1',
                    ],
                )
        else:
            now = datetime.now(UTC)
            priv = Ed25519PrivateKey.generate()
            expected_ticket_id = uuid4()
            scope = OfflineScope(
                tenant_id=tenant_id,
                request_id=request_id,
                revision_id=revision_id,
                participant_id=uuid4(),
                device_id=uuid4(),
                provider='native_web',
                document_sha256=orig_sha,
                policy_sha256=policy_sha,
                consent_sha256='c' * 64,
                capabilities_sha256='e' * 64,
            )
            signed_ticket = issue_offline_ticket(
                ticket_id=expected_ticket_id,
                scope=scope,
                key_id='ergon-off-1',
                signing_key=priv,
                now=now,
                request_expires_at=now + timedelta(hours=2),
                ttl_seconds=600,
            )
            with transaction.atomic():
                consumed = consume_offline_ticket_once(
                    schema=schema,
                    signed_ticket=signed_ticket,
                    expected_scope=scope,
                    expected_key_id='ergon-off-1',
                    pinned_key=priv.public_key(),
                    envelope_sha256='d' * 64,
                    now=now + timedelta(seconds=5),
                    request_expires_at=now + timedelta(hours=2),
                )
                assert consumed.ticket_id == expected_ticket_id

        # Restricted role MUST fail with 42501 on every forbidden privilege
        proj_tbl = f'"{schema}"."titansign_operational_projection_receipt"'
        off_tbl = f'"{schema}"."titansign_offline_ticket_consumption"'
        for forbidden_sql in (
            f'DELETE FROM {proj_tbl}',
            f'TRUNCATE {proj_tbl}',
            f"UPDATE {proj_tbl} SET manifest_sha256 = repeat('f', 64)",
            f'DELETE FROM {off_tbl}',
            f"UPDATE {off_tbl} SET key_id = 'x'",
            f'TRUNCATE {off_tbl}',
            f'DELETE FROM "{schema}"."titansign_finalization_outbox"',
            f'ALTER TABLE {off_tbl} DISABLE TRIGGER ts_offline_replay_append_only',
            f'CREATE TABLE "{schema}"."unauthorized_table" (id int)',
        ):
            try:
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(forbidden_sql)
            except DatabaseError as exc:
                assert exc.__cause__.sqlstate == '42501', (forbidden_sql, exc.__cause__.sqlstate)
            else:
                raise AssertionError('Restricted role exceeded privileges: ' + forbidden_sql)
    finally:
        with connection.cursor() as cursor:
            cursor.execute('RESET ROLE')
            cursor.execute(f'DROP OWNED BY "{role}"')
            cursor.execute(f'DROP ROLE "{role}"')
finally:
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO public')
        cursor.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path.cwd(),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
