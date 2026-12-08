"""Test the candidate request service in the isolated PostgreSQL harness."""

import os
import subprocess
import sys

import pytest


def test_request_issuer_postgresql():
    if (
        os.environ.get("POSTGRES_DB") != "titansign_ci_schema"
        or os.environ.get("POSTGRES_USER") != "titansign_ci"
        or os.environ.get("POSTGRES_HOST") != "localhost"
        or os.environ.get("POSTGRES_PORT") != "5432"
    ):
        pytest.skip("Requires dedicated TitanSign CI PostgreSQL")
    script = r"""
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings
settings.configure(
    INSTALLED_APPS=['apps.signatures'],
    DATABASES={'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'titansign_ci_schema', 'USER': 'titansign_ci',
        'PASSWORD': 'titansign_ci', 'HOST': 'localhost', 'PORT': '5432',
    }},
    USE_TZ=True,
)
import django
django.setup()
from django.db import connection, transaction
from apps.signatures.fields import SignatureField
from apps.signatures.frozen_policy_binding import frozen_policy_digest
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import SignatureRequest, SignatureParticipant
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule
from apps.signatures.request_issuance import ParticipantIdentity, issue_signature_request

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
    with transaction.atomic():
        request = issue_signature_request(**args)
    assert SignatureRequest.objects.get(pk=request.pk).state == 'ready'
    assert SignatureParticipant.objects.count() == 2
finally:
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO public')
        cursor.execute('DROP SCHEMA ' + schema + ' CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=90, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
