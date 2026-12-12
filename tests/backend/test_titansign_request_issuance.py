"""Test the candidate request service in the isolated PostgreSQL harness."""

import os
import subprocess
import sys

import pytest


def test_request_issuer_postgresql():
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
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings
settings.configure(
    INSTALLED_APPS=['apps.signatures'],
    DATABASES={'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'titansign_ci_schema', 'USER': 'titansign_ci',
        'PASSWORD': 'titansign_ci', 'HOST': 'localhost', 'PORT': os.environ['POSTGRES_PORT'],
    }},
    USE_TZ=True,
)
import django
django.setup()
from django.db import IntegrityError, connection, connections, transaction
from apps.signatures.erp_issuance import AuthorizedRevision, ERPDocumentRevision, issue_erp_request
from apps.signatures.fields import SignatureField
from apps.signatures.frozen_policy_binding import frozen_policy_digest
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import SignatureRequest, SignatureParticipant, SignatureRequestPolicy
from apps.signatures.policy_repository import store_request_policy
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule
from apps.signatures.request_issuance import (
    ParticipantIdentity, issue_signature_request, request_uniqueness_statement,
)

schema = 'ts_issue_' + uuid4().hex
with connection.cursor() as cursor:
    cursor.execute('CREATE SCHEMA ' + schema)
try:
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO ' + schema)
        cursor.execute('SET statement_timeout TO 5000')
    with connection.schema_editor() as editor:
        editor.create_model(SignatureRequest)
        editor.create_model(SignatureParticipant)
        editor.create_model(SignatureRequestPolicy)
    with connection.cursor() as cursor:
        cursor.execute(request_uniqueness_statement(schema))
    policy = SignaturePolicySnapshot(
        'contract', 1, 'v1', 300,
        (SignatureRoleRule('client', frozenset({'native'})),
         SignatureRoleRule('operator', frozenset({'native'}))),
        (SignatureField(1, 100, 100, 200, 200, 'client'),
         SignatureField(1, 400, 100, 200, 200, 'operator')),
    )
    identities = (ParticipantIdentity('client', 'person-a'),
                  ParticipantIdentity('operator', 'person-b'))
    args = dict(
        tenant_id=uuid4(), revision_id=uuid4(), document_sha256='a' * 64,
        frozen_policy=policy, page_count=1, identities=identities,
    )
    try:
        issue_signature_request(**args)
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_transaction_required'
    else:
        raise AssertionError('No outer transaction')
    with transaction.atomic():
        for changes in (
            {'tenant_id': UUID(int=0)},
            {'revision_id': UUID(int=0)},
            {'document_sha256': 'wrong'},
            {'page_count': 0},
            {'identities': identities[:1]},
            {'identities': tuple(reversed(identities))},
            {'identities': (replace(identities[0], signer_ref='../bad'), identities[1])},
            {'frozen_policy': replace(policy, ttl_seconds=2**62)},
        ):
            try:
                issue_signature_request(**(args | changes))
            except SignatureLifecycleError:
                pass
            else:
                raise AssertionError('Invalid request accepted')
            assert SignatureRequest.objects.count() == 0
            assert SignatureParticipant.objects.count() == 0
        request = issue_signature_request(**args)
        assert request.state == 'ready'
        assert request.expires_at - request.created_at == timedelta(seconds=300)
        assert request.policy_sha256 == frozen_policy_digest(policy, page_count=1)
        assert list(
            SignatureParticipant.objects.filter(request=request).order_by('position')
            .values_list('role', 'position', 'signer_ref')
        ) == [('client', 1, 'person-a'), ('operator', 2, 'person-b')]
        transaction.set_rollback(True)
    assert SignatureRequest.objects.count() == 0
    assert SignatureParticipant.objects.count() == 0
    target = ERPDocumentRevision(args['tenant_id'], 'titan', uuid4(), args['revision_id'])
    actor_id = uuid4()

    def resolve(actor, revision, alias):
        assert (actor, revision, alias) == (actor_id, target, 'default')
        assert connection.in_atomic_block
        return AuthorizedRevision(
            target, 'contract', 'a' * 64, 1, identities, frozenset({'native'})
        )

    def fail_snapshot(request, snapshot, *, page_count, using):
        assert (snapshot, using) == (policy, 'default')
        assert connection.in_atomic_block
        assert request.policy_sha256 == frozen_policy_digest(snapshot, page_count=1)
        assert SignatureParticipant.objects.filter(request=request).count() == 2

        store_request_policy(request, snapshot, page_count=page_count, using=using)
        raise RuntimeError('synthetic snapshot writer failure')

    envelope = dict(
        actor_id=actor_id, target=target,
        resolve_authorized_revision=resolve,
        policies={(target.tenant_id, target.activity, 'contract'): policy},
    )
    try:
        with patch('apps.signatures.policy_repository.store_request_policy', fail_snapshot):
            issue_erp_request(**envelope)
    except RuntimeError as error:
        assert str(error) == 'synthetic snapshot writer failure'
    else:
        raise AssertionError('Failed snapshot write did not abort issuance')
    assert SignatureRequest.objects.count() == 0
    assert SignatureParticipant.objects.count() == 0
    assert not SignatureRequestPolicy.objects.exists()
    request = issue_erp_request(**envelope)
    assert SignatureRequestPolicy.objects.filter(pk=request.pk).exists()
    assert SignatureRequest.objects.get(pk=request.pk).state == 'ready'
    assert SignatureParticipant.objects.count() == 2
    with transaction.atomic():
        try:
            issue_signature_request(**args)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_request_already_active'
        else:
            raise AssertionError('Duplicate request accepted')
        try:
            with transaction.atomic():
                SignatureRequest.objects.create(
                    tenant_id=request.tenant_id, revision_id=request.revision_id,
                    document_sha256=request.document_sha256, policy_sha256=request.policy_sha256,
                    created_at=request.created_at, expires_at=request.expires_at, state='ready',
                )
        except IntegrityError as exc:
            assert exc.__cause__.diag.constraint_name == 'ts_one_live_request_per_revision'
        else:
            raise AssertionError('Direct duplicate row accepted')
    assert SignatureRequest.objects.count() == 1

    # Independent connections: both attempt the same new revision concurrently.
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    barrier = Barrier(2)
    race_args = args | {'revision_id': uuid4()}
    def worker():
        try:
            with connections['default'].cursor() as cursor:
                cursor.execute('SET search_path TO ' + schema)
                cursor.execute('SET statement_timeout TO 5000')
            barrier.wait(timeout=10)
            try:
                with transaction.atomic():
                    issue_signature_request(**race_args)
                return 'created'
            except SignatureLifecycleError as exc:
                return exc.code
        finally:
            connections.close_all()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker) for _ in range(2)]
        outcomes = [future.result(timeout=15) for future in futures]
    assert sorted(outcomes) == ['created', 'signature_request_already_active']
    assert SignatureRequest.objects.filter(revision_id=race_args['revision_id']).count() == 1
    assert SignatureParticipant.objects.filter(
        request__revision_id=race_args['revision_id']
    ).count() == 2
    # A separate tenant with the same revision UUID has independent scope.
    with transaction.atomic():
        issue_signature_request(**(args | {'tenant_id': uuid4()}))
    assert SignatureRequest.objects.filter(revision_id=request.revision_id).count() == 2
finally:
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO public')
        cursor.execute('DROP SCHEMA ' + schema + ' CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=90, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
