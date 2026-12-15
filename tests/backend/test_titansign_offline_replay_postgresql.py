"""Real PostgreSQL qualification for TS-025 persistent offline ticket anti-replay."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_offline_replay_store_postgresql_concurrency_rollback_and_immutability():
    port = os.environ.get("TITANSIGN_TEST_POSTGRES_PORT", "5432")
    if (
        os.environ.get("POSTGRES_DB") != "titansign_ci_schema"
        or os.environ.get("POSTGRES_USER") != "titansign_ci"
        or os.environ.get("POSTGRES_HOST") != "localhost"
        or os.environ.get("POSTGRES_PORT") != port
    ):
        pytest.skip("Requires dedicated TitanSign CI PostgreSQL")

    script = r"""
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings

settings.configure(
    INSTALLED_APPS=[],
    USE_TZ=True,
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
)
import django
django.setup()

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.db import DatabaseError, connection, connections, transaction
from apps.signatures.sync.offline_replay_store import (
    consume_offline_ticket_once,
    offline_replay_schema_statements,
)
from apps.signatures.sync.offline_ticket import (
    OfflineScope,
    OfflineTicketError,
    issue_offline_ticket,
)

schema = 'ts_offrep_' + uuid4().hex
table = f'"{schema}"."titansign_offline_ticket_consumption"'
private_key = Ed25519PrivateKey.generate()
public_key = private_key.public_key()
now = datetime.now(UTC)
req_exp = now + timedelta(hours=2)

scope = OfflineScope(
    tenant_id=uuid4(),
    request_id=uuid4(),
    revision_id=uuid4(),
    participant_id=uuid4(),
    device_id=uuid4(),
    provider='native_web',
    document_sha256='a' * 64,
    policy_sha256='b' * 64,
    consent_sha256='c' * 64,
    capabilities_sha256='d' * 64,
)
signed = issue_offline_ticket(
    scope=scope,
    ticket_id=uuid4(),
    key_id='offline-v1',
    signing_key=private_key,
    now=now,
    request_expires_at=req_exp,
    ttl_seconds=600,
)
envelope_sha = 'e' * 64

with connection.cursor() as cursor:
    cursor.execute(f'CREATE SCHEMA "{schema}"')

try:
    with connection.cursor() as cursor:
        for stmt in offline_replay_schema_statements(schema):
            cursor.execute(stmt)

    # 1. Revoked device is refused without consuming ticket.
    try:
        with transaction.atomic():
            consume_offline_ticket_once(
                schema=schema,
                signed_ticket=signed,
                expected_scope=scope,
                expected_key_id='offline-v1',
                pinned_key=public_key,
                envelope_sha256=envelope_sha,
                now=now,
                request_expires_at=req_exp,
                revoked_device_ids=frozenset({scope.device_id}),
            )
    except OfflineTicketError as exc:
        assert str(exc) == 'offline_device_revoked', str(exc)
    else:
        raise AssertionError('Revoked device was accepted')

    # 2. Rollback releases uncommitted consumption so clean retry succeeds.
    try:
        with transaction.atomic():
            consume_offline_ticket_once(
                schema=schema,
                signed_ticket=signed,
                expected_scope=scope,
                expected_key_id='offline-v1',
                pinned_key=public_key,
                envelope_sha256=envelope_sha,
                now=now,
                request_expires_at=req_exp,
            )
            raise RuntimeError('simulated staging crash')
    except RuntimeError:
        pass
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT count(*) FROM {table}')
        assert cursor.fetchone() == (0,)

    # 3. 8 concurrent uploads of the exact same ticket -> strictly 1 winner, 7 replays rejected.
    def worker(_):
        try:
            with transaction.atomic():
                return consume_offline_ticket_once(
                    schema=schema,
                    signed_ticket=signed,
                    expected_scope=scope,
                    expected_key_id='offline-v1',
                    pinned_key=public_key,
                    envelope_sha256=envelope_sha,
                    now=now,
                    request_expires_at=req_exp,
                )
        except OfflineTicketError as exc:
            assert str(exc) == 'offline_ticket_replayed', str(exc)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))
    winners = [r for r in results if r is not None]
    assert len(winners) == 1, results
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT count(*) FROM {table}')
        assert cursor.fetchone() == (1,)

    # 4. Append-only trigger blocks UPDATE, DELETE, TRUNCATE.
    for sql in (
        f"UPDATE {table} SET envelope_sha256 = repeat('f', 64)",
        f"DELETE FROM {table}",
        f"TRUNCATE TABLE {table}",
    ):
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(sql)
        except DatabaseError:
            pass
        else:
            raise AssertionError(f'Forbidden offline replay mutation succeeded: {sql}')
finally:
    connections.close_all()
    with connection.cursor() as cursor:
        cursor.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path.cwd(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
