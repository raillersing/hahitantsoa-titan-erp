"""Qualify employee capture on migrated storage with persisted ERP identities."""

import os
import subprocess
import sys

import pytest


def test_employee_capture_on_migrated_postgresql():
    if (
        os.environ.get("POSTGRES_DB") != "titansign_ci_schema"
        or os.environ.get("POSTGRES_USER") != "titansign_ci"
        or os.environ.get("POSTGRES_HOST") != "localhost"
        or os.environ.get("POSTGRES_PORT") != "5432"
    ):
        pytest.skip("Requires dedicated TitanSign CI PostgreSQL")
    script = r"""
import json
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings
schema = 'ts_employee_' + uuid4().hex
identity_schema = 'ts_identity_' + uuid4().hex
tenant = uuid4()
database = {
    'ENGINE': 'django.db.backends.postgresql',
    'NAME': 'titansign_ci_schema', 'USER': 'titansign_ci',
    'PASSWORD': 'titansign_ci', 'HOST': 'localhost', 'PORT': '5432',
}
settings.configure(
    INSTALLED_APPS=[
        'django.contrib.contenttypes', 'django.contrib.auth', 'apps.identity', 'apps.signatures',
    ],
    MIGRATION_MODULES={'identity': None, 'auth': None, 'contenttypes': None},
    TITANSIGN_SCHEMA=schema,
    TITANSIGN_SINGLE_TENANT_ID=str(tenant),
    DATABASES={'default': dict(database), 'signatures': dict(database)},
    USE_TZ=True,
    DEFAULT_AUTO_FIELD='django.db.models.BigAutoField',
)
import django
django.setup()
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.signatures.consent import ConsentAcceptance
from apps.signatures.challenge import ChallengeScope
from apps.signatures.employee_capture_gateway import (
    EmployeeIssueFacts, EmployeeSubmitFacts, TransactionalEmployeeCaptureGateway,
)
from apps.signatures.employee_capture_http import EmployeeSessionIssueView, EmployeeVisualSubmitView
from apps.signatures.employee_capture_service import (
    issue_employee_session, stage_employee_visual_record,
)
from apps.signatures.evidence_guards import evidence_runtime_grant_statements
from apps.signatures.evidence_keys import KeyState, ScopedWrappingKey
from apps.signatures.fields import SignatureField
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import (
    SignatureRequest, SignatureParticipant, SignatureSession,
    SignatureRecord, SignatureEvidenceEnvelope, SignatureConsumptionReceipt,
)
from apps.signatures.native_visual_submission import VERSION, parse_visual_submission
from apps.signatures.outbox_store import outbox_runtime_grant_statements
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule
from apps.signatures.request_issuance import ParticipantIdentity, issue_signature_request

identity = connections['default']
db = connections['signatures']
alias = 'signatures'
with identity.cursor() as cursor:
    cursor.execute('CREATE SCHEMA ' + schema)
    cursor.execute('CREATE SCHEMA ' + identity_schema)
try:
    with identity.cursor() as cursor:
        cursor.execute('SET search_path TO ' + identity_schema)
    User = get_user_model()
    with identity.schema_editor() as editor:
        for model in (ContentType, Permission, Group, User, ApplicationRole, UserRoleAssignment):
            editor.create_model(model)
    actor = User.objects.create_user(username='operator', is_staff=True, password=None)
    outsider = User.objects.create_user(username='outsider', is_staff=True, password=None)
    employee_ref = f'employee-{actor.pk}'
    with db.cursor() as cursor:
        cursor.execute('SET search_path TO ' + schema)
        cursor.execute('SET statement_timeout TO 5000')
    MigrationExecutor(db).migrate([('signatures', '0002_candidate_guards')])
    role = 'ts_runtime_' + uuid4().hex

    class Keys:
        def active_key(self, tenant_id):
            return ScopedWrappingKey(tenant_id, 'test-v1', KeyState.ACTIVE, b'k' * 32)
        def historical_key(self, tenant_id, key_ref):
            assert key_ref == 'test-v1'
            return self.active_key(tenant_id)

    with transaction.atomic(using=alias):
        with db.cursor() as cursor:
            cursor.execute(
                f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                'NOINHERIT NOREPLICATION NOBYPASSRLS'
            )
            for statement in (
                *evidence_runtime_grant_statements(schema, role),
                *outbox_runtime_grant_statements(schema, role),
            ):
                cursor.execute(statement)
            for model in (SignatureRequest, SignatureParticipant, SignatureSession):
                table = db.ops.quote_name(model._meta.db_table)
                cursor.execute(f'GRANT SELECT, INSERT, UPDATE ON {table} TO "{role}"')
            cursor.execute(f'SET LOCAL ROLE "{role}"')

        def create_request(role_name):
            policy = SignaturePolicySnapshot(
                'contract', 1, 'v1', 300,
                (SignatureRoleRule(role_name, frozenset({'native'})),),
                (SignatureField(1, 100, 100, 200, 200, role_name),),
            )
            request = issue_signature_request(
                tenant_id=tenant, revision_id=uuid4(), document_sha256='a' * 64,
                frozen_policy=policy, page_count=1,
                identities=(ParticipantIdentity(role_name, employee_ref),), using=alias,
            )
            participant = SignatureParticipant.objects.using(alias).get(request=request)
            return request, dict(
                actor=actor, tenant_id=tenant, request_id=request.pk,
                revision_id=request.revision_id, participant_id=participant.pk,
                document_sha256=request.document_sha256, capabilities_sha256='c' * 64,
                frozen_policy=policy, page_count=1, schema=schema, using=alias,
            )

        def denied(call, facts):
            try:
                call(**facts)
            except SignatureLifecycleError as exc:
                assert exc.code == 'signature_employee_access_denied', exc.code
            else:
                raise AssertionError('Unauthorized employee capture accepted')

        _, client_args = create_request('client')
        denied(issue_employee_session, client_args)
        request, args = create_request('operator')
        denied(issue_employee_session, args | {'actor': outsider})
        assert not SignatureSession.objects.using(alias).exists()
        issued = issue_employee_session(**args)
        scope = issued.scope
        body = json.dumps({
            'version': VERSION, 'session_id': str(scope.session_id),
            'document_sha256': scope.document_sha256,
            'strokes': [[{'x': 0.1, 'y': 0.2}, {'x': 0.8, 'y': 0.9}]],
        }).encode()
        consent = ConsentAcceptance(
            scope, request.policy_sha256, 'v1', 'e' * 64, 'fr',
            employee_ref, employee_ref, timezone.now(), True,
        )
        facts = dict(
            actor=actor, body=body, expected_scope=scope,
            expected_policy_sha256=request.policy_sha256,
            token=issued.token, idempotency_key=uuid4(), frozen_policy=args['frozen_policy'],
            page_count=1, acceptance=consent, consent_text_sha256='e' * 64,
            consent_locale='fr', key_provider=Keys(), schema=schema, using=alias,
        )
        denied(stage_employee_visual_record, facts | {'actor': outsider})
        denied(stage_employee_visual_record, facts | {
            'acceptance': replace(consent, actor_ref=f'employee-{outsider.pk}'),
        })
        User.objects.filter(pk=actor.pk).update(is_staff=False)
        denied(stage_employee_visual_record, facts)
        assert SignatureSession.objects.using(alias).get(pk=scope.session_id).state == 'active'
        assert not SignatureRecord.objects.using(alias).exists()
        User.objects.filter(pk=actor.pk).update(is_staff=True)
        reference = stage_employee_visual_record(**facts)
        record = SignatureRecord.objects.using(alias).get(pk=scope.session_id)
        assert record.evidence_id == reference.evidence_id
        envelope = SignatureEvidenceEnvelope.objects.using(alias).get(pk=scope.session_id)
        canonical = parse_visual_submission(body, scope=scope).canonical_bytes
        assert bytes(envelope.ciphertext) != canonical
        assert SignatureSession.objects.using(alias).get(pk=scope.session_id).state == 'consumed'
        # A matching retry returns the original metadata, not a new proof.
        assert stage_employee_visual_record(**facts) == reference
        assert SignatureRecord.objects.using(alias).count() == 1
        assert SignatureConsumptionReceipt.objects.using(alias).count() == 1
        changed = json.loads(body)
        changed['strokes'][0][1]['x'] = 0.7
        for changes, error in (
            ({'body': json.dumps(changed).encode()}, 'signature_idempotency_conflict'),
            ({'idempotency_key': uuid4()}, 'signature_idempotency_conflict'),
            ({'token': '0' * 64}, 'signature_challenge_invalid'),
            ({'acceptance': replace(consent, accepted=False)}, 'signature_consent_required'),
        ):
            try:
                stage_employee_visual_record(**(facts | changes))
            except SignatureLifecycleError as exc:
                assert exc.code == error, exc.code
            else:
                raise AssertionError('Conflicting replay accepted')
        denied(stage_employee_visual_record, facts | {'actor': outsider})
        User.objects.filter(pk=actor.pk).update(is_staff=False)
        denied(stage_employee_visual_record, facts)
        User.objects.filter(pk=actor.pk).update(is_staff=True)
        with transaction.atomic(using=alias):
            SignatureRequest.objects.using(alias).filter(pk=request.pk).update(state='cancelled')
            try:
                stage_employee_visual_record(**facts)
            except SignatureLifecycleError as exc:
                assert exc.code == 'signature_idempotency_conflict'
            else:
                raise AssertionError('Closed request replay accepted')
            transaction.set_rollback(True, using=alias)
        assert SignatureRecord.objects.using(alias).count() == 1
        with db.cursor() as cursor:
            cursor.execute('RESET ROLE')
        transaction.set_rollback(True, using=alias)
    assert SignatureRequest.objects.using(alias).count() == 0
    assert SignatureRecord.objects.using(alias).count() == 0

    # The first fixture rolled back the temporary role. Provision a committed
    # role solely for the real durable gateway/transport test below.
    with db.cursor() as cursor:
        cursor.execute(
            f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
            'NOINHERIT NOREPLICATION NOBYPASSRLS'
        )
        for statement in (
            *evidence_runtime_grant_statements(schema, role),
            *outbox_runtime_grant_statements(schema, role),
        ):
            cursor.execute(statement)
        for model in (SignatureRequest, SignatureParticipant, SignatureSession):
            table = db.ops.quote_name(model._meta.db_table)
            cursor.execute(f'GRANT SELECT, INSERT, UPDATE ON {table} TO "{role}"')
        cursor.execute(f'SET ROLE "{role}"')
    with transaction.atomic(using=alias):
        request, args = create_request('operator')

    issue_facts = EmployeeIssueFacts(
        tenant, request.pk, request.revision_id, args['participant_id'],
        request.document_sha256, args['capabilities_sha256'], args['frozen_policy'], 1,
    )
    submitted = None

    def resolve_issue(user, request_id, participant_id):
        assert identity.in_atomic_block and not db.in_atomic_block
        assert user.pk in (actor.pk, outsider.pk)
        assert request_id == request.pk and participant_id == args['participant_id']
        return issue_facts

    def resolve_submit(user, session_id):
        assert identity.in_atomic_block and not db.in_atomic_block
        assert user.pk in (actor.pk, outsider.pk)
        assert submitted is not None and submitted.scope.session_id == session_id
        return submitted

    gateway = TransactionalEmployeeCaptureGateway(schema, alias, resolve_issue, resolve_submit)
    # Even a legitimate request cannot return a challenge inside an outer tx.
    issue_args = dict(
        actor=actor, request_id=request.pk, participant_id=args['participant_id'],
        document_sha256=request.document_sha256,
    )
    with transaction.atomic(using=alias):
        try:
            gateway.issue(**issue_args)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_transaction_required'
        else:
            raise AssertionError('Gateway allowed a non-durable challenge')
    assert not SignatureSession.objects.using(alias).exists()

    from rest_framework.test import APIRequestFactory, force_authenticate
    settings.TITANSIGN_ENABLED = True
    settings.TITANSIGN_EMPLOYEE_CAPTURE_ENABLED = True
    factory = APIRequestFactory()
    issue_view = EmployeeSessionIssueView.as_view(gateway=gateway)
    submit_view = EmployeeVisualSubmitView.as_view(gateway=gateway)

    def issue_http(user, digest):
        http = factory.post('/candidate', {'document_sha256': digest}, format='json')
        force_authenticate(http, user=user)
        return issue_view(http, request_id=request.pk, participant_id=args['participant_id'])

    assert issue_http(outsider, request.document_sha256).status_code == 403
    assert issue_http(actor, '0' * 64).status_code == 403
    assert not SignatureSession.objects.using(alias).exists()
    response = issue_http(actor, request.document_sha256)
    assert response.status_code == 201, response.data
    from uuid import UUID
    session_id = UUID(response.data['session_id'])
    token = response.data['challenge']
    scope = ChallengeScope(
        session_id, str(tenant), str(request.pk), str(request.revision_id),
        str(args['participant_id']), 'native_web', args['capabilities_sha256'],
        request.document_sha256,
    )
    with identity.cursor() as cursor:
        cursor.execute(
            f'SELECT state FROM "{schema}".signatures_signaturesession WHERE id = %s',
            [session_id],
        )
        assert cursor.fetchone() == ('active',)
    consent = ConsentAcceptance(
        scope, request.policy_sha256, 'v1', 'e' * 64, 'fr',
        employee_ref, employee_ref, timezone.now(), True,
    )
    submitted = EmployeeSubmitFacts(
        scope, request.policy_sha256, args['frozen_policy'], 1, consent, 'e' * 64, 'fr', Keys(),
    )
    body = json.dumps({
        'version': VERSION, 'session_id': str(session_id),
        'document_sha256': scope.document_sha256,
        'strokes': [[{'x': 0.1, 'y': 0.2}, {'x': 0.8, 'y': 0.9}]],
    }).encode()
    key = str(uuid4())

    def submit_http(user, payload):
        http = factory.post(
            '/candidate', payload, content_type='application/json',
            HTTP_X_TITANSIGN_CHALLENGE=token, HTTP_IDEMPOTENCY_KEY=key,
            HTTP_X_TITANSIGN_CONSENT_SHA256='e' * 64,
        )
        force_authenticate(http, user=user)
        return submit_view(http, session_id=session_id)

    assert submit_http(outsider, body).status_code == 403
    response = submit_http(actor, body)
    assert response.status_code == 200, response.data
    assert response.data['state'] == 'staged'
    receipt_id = response.data['evidence_id']
    assert submit_http(actor, body).data == response.data
    with identity.cursor() as cursor:
        cursor.execute(
            f'SELECT evidence_id FROM "{schema}".signatures_signaturerecord'
        )
        assert cursor.fetchall() == [(UUID(receipt_id),)]
    assert not db.in_atomic_block and not identity.in_atomic_block
finally:
    db.close()
    with identity.cursor() as cursor:
        cursor.execute('SET search_path TO public')
        cursor.execute('DROP SCHEMA ' + schema + ' CASCADE')
        cursor.execute('DROP SCHEMA ' + identity_schema + ' CASCADE')
        if 'role' in locals():
            cursor.execute(f'DROP ROLE IF EXISTS "{role}"')
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=90, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
