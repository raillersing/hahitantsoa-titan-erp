"""Isolated draft schema tests; never install the app in the ERP database."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("engine", ["sqlite", "postgresql"])
def test_titansign_draft_schema(engine):
    if engine == "postgresql" and (
        os.environ.get("POSTGRES_DB") != "titansign_ci_schema"
        or os.environ.get("POSTGRES_USER") != "titansign_ci"
        or os.environ.get("POSTGRES_HOST") != "localhost"
        or os.environ.get("POSTGRES_PORT") != "5432"
    ):
        pytest.skip("Requires the dedicated TitanSign CI PostgreSQL service")
    # Do not register the draft application or create its tables in the ERP database.
    script = """
import sys
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings
engine = sys.argv[1]
if engine == 'postgresql':
    database = {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'titansign_ci_schema', 'USER': 'titansign_ci',
        'PASSWORD': 'titansign_ci', 'HOST': 'localhost', 'PORT': '5432',
    }
else:
    assert engine == 'sqlite'
    database = {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}
settings.configure(
    INSTALLED_APPS=['apps.signatures'], DATABASES={'default': database}, USE_TZ=True,
)
import django
django.setup()
from django.core.checks import run_checks
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from apps.signatures.models import SignatureParticipant, SignatureRequest, SignatureSession

def run_cases():
    assert not run_checks()
    with connection.schema_editor() as editor:
        for model in (SignatureRequest, SignatureParticipant, SignatureSession):
            editor.create_model(model)


    def rejected(action):
        try:
            with transaction.atomic():
                action()
        except IntegrityError:
            return
        raise AssertionError('Database accepted invalid draft signature data')


    now = timezone.now()
    end = now + timedelta(minutes=5)
    request_data = dict(tenant_id=uuid4(), revision_id=uuid4(), document_sha256='a' * 64,
                        policy_sha256='b' * 64, created_at=now, expires_at=end)
    request = SignatureRequest.objects.create(**request_data)
    rejected(lambda: SignatureRequest.objects.create(**(request_data | {'state': 'bogus'})))
    rejected(lambda: SignatureRequest.objects.create(**(request_data | {'expires_at': now})))
    rejected(lambda: SignatureRequest.objects.create(**(request_data | {'policy_sha256': 'x'})))
    participant = SignatureParticipant.objects.create(request=request, role='client',
                                                      position=1, signer_ref='person-1')
    rejected(lambda: SignatureParticipant.objects.create(request=request, role='client',
                                                          position=2, signer_ref='person-2'))
    rejected(lambda: SignatureParticipant.objects.create(request=request, role='operator',
                                                          position=1, signer_ref='person-2'))
    rejected(lambda: SignatureParticipant.objects.create(request=request, role='operator',
                                                          position=0, signer_ref='person-2'))
    other = SignatureParticipant.objects.create(request=request, role='operator',
                                                position=2, signer_ref='person-2')
    session_data = dict(participant=participant, provider='web', capabilities_sha256='c' * 64,
                        challenge_digest='d' * 64, created_at=now, expires_at=end)
    session = SignatureSession.objects.create(**session_data)
    rejected(lambda: SignatureSession.objects.create(
        **(session_data | {'challenge_digest': 'e' * 64})))
    rejected(lambda: SignatureSession.objects.create(**(session_data | {'participant': other})))
    rejected(lambda: SignatureSession.objects.create(**(session_data | {
        'participant': other, 'challenge_digest': 'e' * 64, 'state': 'consumed'})))
    rejected(lambda: SignatureSession.objects.create(**(session_data | {
        'participant': other, 'challenge_digest': 'e' * 64, 'consumed_at': now})))
    rejected(lambda: SignatureSession.objects.create(**(session_data | {
        'participant': other, 'challenge_digest': 'e' * 64,
        'state': 'consumed', 'consumed_at': end})))
    SignatureSession.objects.filter(pk=session.pk).update(state='cancelled')
    replacement = SignatureSession.objects.create(**(session_data | {'challenge_digest': 'e' * 64}))
    SignatureSession.objects.filter(pk=replacement.pk).update(state='active')
    try:
        with transaction.atomic():
            SignatureSession.objects.filter(pk=replacement.pk).update(
                state='consumed', consumed_at=now)
            raise RuntimeError('synthetic rollback')
    except RuntimeError as exc:
        assert str(exc) == 'synthetic rollback'
    replacement.refresh_from_db()
    assert replacement.state == 'active' and replacement.consumed_at is None
    SignatureSession.objects.filter(pk=replacement.pk).update(state='consumed', consumed_at=now)
    rejected(lambda: SignatureSession.objects.create(
        **(session_data | {'challenge_digest': 'f' * 64})))
    assert SignatureSession.objects.filter(participant=participant).count() == 2
    assert not SignatureSession.objects.filter(participant=other).exists()


if engine == 'postgresql':
    assert connection.vendor == 'postgresql'
    # A new schema and all test writes live in one rolled-back transaction.
    # The schema name contains only a locally generated hexadecimal UUID.
    schema = 'ts_test_' + uuid4().hex
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute('CREATE SCHEMA ' + schema)
            cursor.execute('SET LOCAL search_path TO ' + schema)
        run_cases()
        transaction.set_rollback(True)
    with connection.cursor() as cursor:
        cursor.execute('SELECT to_regnamespace(%s)', [schema])
        assert cursor.fetchone()[0] is None
else:
    assert connection.vendor == 'sqlite'
    run_cases()
"""
    result = subprocess.run(
        [sys.executable, "-c", script, engine],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
