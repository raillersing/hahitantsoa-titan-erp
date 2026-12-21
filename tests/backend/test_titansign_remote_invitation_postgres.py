"""Dedicated PostgreSQL qualification; never run against ERP data."""

import os
import subprocess
import sys

import pytest


def test_invitation_postgresql():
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
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings
settings.configure(
    INSTALLED_APPS=[], USE_TZ=True,
    DATABASES={'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'titansign_ci_schema', 'USER': 'titansign_ci',
        'PASSWORD': 'titansign_ci', 'HOST': 'localhost', 'PORT': os.environ['POSTGRES_PORT'],
    }},
)
import django
django.setup()
from django.db import connection, connections, DatabaseError, transaction
from django.utils import timezone
from apps.signatures.remote.invitation import (
    CurrentAccess,
    InvitationError,
    InvitationScope,
    issue_invitation,
)
from apps.signatures.remote.invitation_store import (
    exchange_invitation, invitation_schema_statements, revoke_invitation, stage_invitation,
)
schema = 'ts_remote_' + uuid4().hex
invitations = f'"{schema}"."titansign_remote_invitation"'
sessions = f'"{schema}"."fixture_session"'
with connection.cursor() as cursor:
    cursor.execute(f'CREATE SCHEMA "{schema}"')
try:
    with connection.cursor() as cursor:
        for statement in invitation_schema_statements(schema):
            cursor.execute(statement)
        cursor.execute(f'CREATE TABLE {sessions} (id uuid PRIMARY KEY)')
    now = timezone.now()
    deadline = now + timedelta(minutes=5)
    scope = InvitationScope(uuid4(), uuid4(), uuid4(), uuid4(), uuid4(),
                            'a'*64, 'b'*64, 'c'*64, 'fixture-person')
    issued = issue_invitation(scope, now=now, request_expires_at=deadline)
    expired = issue_invitation(
        replace(scope, invitation_id=uuid4()),
        now=now - timedelta(minutes=10),
        request_expires_at=now - timedelta(minutes=5),
    )
    with transaction.atomic():
        stage_invitation(expired.invitation, schema=schema)
    def resolve(current, alias):
        assert current == scope
        # Fixture lock models the required request-before-invitation ordering.
        lock_key = int.from_bytes(scope.request_id.bytes[:8], 'big', signed=True)
        with connections[alias].cursor() as cursor:
            cursor.execute('SELECT pg_catalog.pg_advisory_xact_lock(%s)', [lock_key])
        return CurrentAccess(
            scope, scope.recipient_ref, True, True, True, True, scope.consent_sha256, deadline
        )
    def create(current, alias):
        assert current == scope
        session = uuid4()
        with connections[alias].cursor() as cursor:
            cursor.execute(f'INSERT INTO {sessions} (id) VALUES (%s)', [session])
        return session
    with transaction.atomic():
        stage_invitation(issued.invitation, schema=schema)
        with connection.cursor() as cursor:
            cursor.execute(
                f'SELECT state FROM {invitations} WHERE invitation_id = %s',
                [expired.invitation.scope.invitation_id],
            )
            assert cursor.fetchone() == ('expired',)
        try:
            stage_invitation(issued.invitation, schema=schema)
        except InvitationError:
            pass
        else:
            raise AssertionError('Duplicate invitation accepted')
    for tenant, request, revision in (
        (uuid4(), scope.request_id, scope.revision_id),
        (scope.tenant_id, uuid4(), scope.revision_id),
        (scope.tenant_id, scope.request_id, uuid4()),
    ):
        try:
            with transaction.atomic():
                revoke_invitation(
                    tenant_id=tenant, request_id=request, revision_id=revision,
                    invitation_id=scope.invitation_id, schema=schema,
                )
        except InvitationError:
            pass
        else:
            raise AssertionError('Invitation revoked outside its scope')
    args = dict(tenant_id=scope.tenant_id, invitation_id=scope.invitation_id,
                token=issued.token, schema=schema, resolve_current_access=resolve,
                create_capture_session=create)
    def broken(current, alias):
        create(current, alias)
        raise RuntimeError('fixture rollback')
    try:
        with transaction.atomic():
            exchange_invitation(**{**args, 'create_capture_session': broken})
    except RuntimeError:
        pass
    else:
        raise AssertionError('Failed session creation accepted')
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT count(*) FROM {sessions}')
        assert cursor.fetchone() == (0,)
        cursor.execute(
            f'SELECT state FROM {invitations} WHERE invitation_id = %s',
            [scope.invitation_id],
        )
        assert cursor.fetchone() == ('issued',)
    def worker(_):
        try:
            with transaction.atomic():
                return exchange_invitation(**args)
        except InvitationError:
            return None
        finally:
            connections.close_all()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))
    winners = [result for result in results if result is not None]
    assert len(winners) == 1, results
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT id FROM {sessions}')
        assert cursor.fetchall() == [(winners[0],)]
        cursor.execute(
            f'SELECT state, session_id FROM {invitations} WHERE invitation_id = %s',
            [scope.invitation_id],
        )
        assert cursor.fetchone() == ('redeemed', winners[0])
    for statement in (
        f"UPDATE {invitations} SET state = 'issued', closed_at = NULL, session_id = NULL",
        f"UPDATE {invitations} SET document_sha256 = repeat('d', 64)",
        f'DELETE FROM {invitations}', f'TRUNCATE {invitations}',
    ):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(statement)
        except DatabaseError as exc:
            assert exc.__cause__.sqlstate == '55000'
        else:
            raise AssertionError('Terminal mutation accepted')
finally:
    with connection.cursor() as cursor:
        cursor.execute(f'DROP SCHEMA "{schema}" CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=90, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
