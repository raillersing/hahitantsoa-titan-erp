"""Exercise real PostgreSQL row contention against the unregistered draft schema."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_postgresql_session_contention():
    if (
        os.environ.get("POSTGRES_DB") != "titansign_ci_schema"
        or os.environ.get("POSTGRES_USER") != "titansign_ci"
        or os.environ.get("POSTGRES_HOST") != "localhost"
        or os.environ.get("POSTGRES_PORT") != "5432"
    ):
        pytest.skip("Requires the dedicated TitanSign CI PostgreSQL service")

    script = """
import sys
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings
database = {
    'ENGINE': 'django.db.backends.postgresql',
    'NAME': 'titansign_ci_schema', 'USER': 'titansign_ci',
    'PASSWORD': 'titansign_ci', 'HOST': 'localhost', 'PORT': '5432',
}
settings.configure(
    INSTALLED_APPS=['apps.signatures'],
    DATABASES={'default': dict(database), 'contender': dict(database)},
    USE_TZ=True,
)
import django
django.setup()
from django.db import DatabaseError, connections, transaction
from django.utils import timezone
from apps.signatures.models import SignatureParticipant, SignatureRequest, SignatureSession

primary = connections['default']
contender = connections['contender']
assert primary.vendor == contender.vendor == 'postgresql'
schema = 'ts_test_' + uuid4().hex

# Commit DDL before using the independent connection.
with primary.cursor() as cursor:
    cursor.execute('CREATE SCHEMA ' + schema)
try:
    backend_pids = []
    for db in (primary, contender):
        with db.cursor() as cursor:
            cursor.execute('SET search_path TO ' + schema)
            cursor.execute('SET statement_timeout TO 5000')
            cursor.execute('SELECT pg_backend_pid()')
            backend_pids.append(cursor.fetchone()[0])
    assert backend_pids[0] != backend_pids[1]

    with primary.schema_editor() as editor:
        for model in (SignatureRequest, SignatureParticipant, SignatureSession):
            editor.create_model(model)

    now = timezone.now()
    end = now + timedelta(minutes=5)
    request = SignatureRequest.objects.create(
        tenant_id=uuid4(), revision_id=uuid4(), document_sha256='a' * 64,
        policy_sha256='b' * 64, created_at=now, expires_at=end, state='in_progress',
    )
    participant = SignatureParticipant.objects.create(
        request=request, role='client', position=1, signer_ref='person-1',
    )
    session = SignatureSession.objects.create(
        participant=participant, provider='web', capabilities_sha256='c' * 64,
        challenge_digest='d' * 64, created_at=now, expires_at=end, state='active',
    )

    with transaction.atomic(using='default'):
        locked = SignatureSession.objects.select_for_update().get(pk=session.pk)
        assert locked.state == 'active'
        try:
            with transaction.atomic(using='contender'):
                SignatureSession.objects.using('contender').select_for_update(
                    nowait=True,
                ).get(pk=session.pk)
        except DatabaseError as exc:
            assert getattr(exc.__cause__, 'sqlstate', None) == '55P03', str(exc)
        else:
            raise AssertionError('Second connection unexpectedly acquired the row lock')

        updated = SignatureSession.objects.filter(pk=session.pk, state='active').update(
            state='consumed', consumed_at=now,
        )
        assert updated == 1

    # After the first commit, the contender sees the consumed state.
    with transaction.atomic(using='contender'):
        locked = SignatureSession.objects.using('contender').select_for_update().get(
            pk=session.pk,
        )
        assert locked.state == 'consumed'
        updated = SignatureSession.objects.using('contender').filter(
            pk=session.pk, state='active',
        ).update(state='consumed', consumed_at=now)
        assert updated == 0

    session.refresh_from_db()
    assert session.state == 'consumed' and session.consumed_at == now
finally:
    contender.close()
    with primary.cursor() as cursor:
        cursor.execute('RESET search_path')
        cursor.execute('DROP SCHEMA ' + schema + ' CASCADE')
        cursor.execute('SELECT to_regnamespace(%s)', [schema])
        assert cursor.fetchone()[0] is None
    primary.close()
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
