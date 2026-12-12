"""Dedicated PostgreSQL qualification; isolated generated schema only."""

import os
import subprocess
import sys

import pytest


def test_access_gate_postgresql():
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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4
sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings
settings.configure(INSTALLED_APPS=[], USE_TZ=True, DATABASES={'default': {
    'ENGINE': 'django.db.backends.postgresql', 'NAME': 'titansign_ci_schema',
    'USER': 'titansign_ci', 'PASSWORD': 'titansign_ci', 'HOST': 'localhost',
    'PORT': os.environ['POSTGRES_PORT'],
}})
import django
django.setup()
from django.db import connection, connections, transaction
from apps.signatures.remote import access_gate as gate
from apps.signatures.remote.invitation import InvitationError
schema = 'ts_remote_rate_' + uuid4().hex
with connection.cursor() as cursor:
    cursor.execute(f'CREATE SCHEMA "{schema}"')
try:
    with connection.cursor() as cursor:
        for statement in gate.attempt_schema_statements(schema):
            cursor.execute(statement)
        current = gate._window(cursor)
        assert current > 0 and current % 60 == 0
    # Pin this fixture window to make the concurrent threshold test deterministic.
    # Production uses the database clock, checked above.
    gate._window = lambda cursor: current
    args = dict(peer='192.0.2.1', tenant_id=uuid4(), invitation_id=uuid4(),
                key=b'k'*32, schema=schema)
    def worker(_):
        try:
            return gate.charge_attempt(**args)
        finally:
            connections.close_all()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(16)))
    assert sum(results) == 5, results
    table = gate._table(schema)
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT hits FROM {table} ORDER BY hits')
        assert cursor.fetchall() == [(5,), (16,)]
    # Unknown token / failed Core exchange never refunds the committed charge.
    other = dict(args, invitation_id=uuid4())
    def reject(**kwargs):
        assert connection.in_atomic_block
        raise InvitationError('remote_invitation_unavailable')
    gate.exchange_invitation = reject
    for _ in range(6):
        try:
            gate.throttled_exchange(**other, token='invalid', resolve_current_access=None,
                                    create_capture_session=None)
        except InvitationError:
            pass
        else:
            raise AssertionError('Rejected exchange accepted')
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT hits FROM {table} ORDER BY hits')
        assert cursor.fetchall() == [(5,), (5,), (22,)]
    try:
        with transaction.atomic():
            gate.charge_attempt(**args)
    except InvitationError:
        pass
    else:
        raise AssertionError('Nested transaction accepted')
    gate._window = lambda cursor: current + 180
    assert gate.charge_attempt(**args)
    assert gate.purge_old_attempts(schema=schema, batch_size=2) == 2
    assert gate.purge_old_attempts(schema=schema) == 1
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT DISTINCT window_start FROM {table}')
        assert cursor.fetchall() == [(current + 180,)]
finally:
    with connection.cursor() as cursor:
        cursor.execute(f'DROP SCHEMA "{schema}" CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=90, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
