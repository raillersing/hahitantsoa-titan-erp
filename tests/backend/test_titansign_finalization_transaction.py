"""Isolated candidate Core/Vault/outbox integration, synthetic trust verifiers only."""

import os
import subprocess
import sys

import pytest


def test_candidate_finalization_transaction_on_postgresql():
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
import hashlib
import json
import os
import sys
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4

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
from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from apps.documents.revision_integrity import ArtifactFingerprint
from apps.signatures.challenge import verify_challenge
from apps.signatures.outbox_executor import OutboxBatchResult, run_finalization_batch
from apps.signatures.consent import ConsentAcceptance
from apps.signatures.evidence_guards import (
    evidence_guard_statements, evidence_runtime_grant_statements,
    require_evidence_runtime_privileges,
)
from apps.signatures.evidence_keys import KeyState, ScopedWrappingKey
from apps.signatures.final_document_readback import (
    PDFArtifactRef, PDFReadbackSource, pdf_artifact_key,
)
from apps.signatures.finalization_transaction import (
    ExpectedRoleEvidence, FinalizationBinding, finalize_candidate_in_transaction,
    finalization_manifest, consume_verified_finalization_candidate,
    require_finalization_vault_ready, _finalize_candidate_in_transaction,
    _consume_verified_finalization_candidate,
)
from apps.signatures.fields import SignatureField
from apps.signatures.frozen_policy_binding import frozen_policy_digest
from apps.signatures.lifecycle import RequestState, SignatureLifecycleError
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule
from apps.signatures.models import (
    SignatureRequest, SignatureParticipant, SignatureSession,
    SignatureConsumptionReceipt, SignatureRecord, SignatureEvidenceEnvelope,
)
from apps.signatures.outbox_store import (
    OutboxCandidate, OutboxError, outbox_schema_statement,
    outbox_guard_statements, outbox_runtime_grant_statements, stage_outbox_candidate,
)
from apps.signatures.native_visual_record import stage_native_visual_record
from apps.signatures.request_issuance import (
    ParticipantIdentity, close_signature_request, issue_signature_request,
    request_uniqueness_statement,
)
from apps.signatures.session_issuance import cancel_native_session, issue_native_session
from apps.signatures.native_visual_submission import VERSION, parse_visual_submission

schema = 'ts_finalize_' + uuid4().hex
with connection.cursor() as cursor:
    cursor.execute('CREATE SCHEMA ' + schema)
try:
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO ' + schema)
        cursor.execute('SET statement_timeout TO 5000')
        cursor.execute(outbox_schema_statement(schema))
        for statement in outbox_guard_statements(schema):
            cursor.execute(statement)
        cursor.execute('CREATE TABLE projection (event_id uuid PRIMARY KEY)')
    with connection.schema_editor() as editor:
        for model in (
            SignatureRequest, SignatureParticipant, SignatureSession,
            SignatureConsumptionReceipt, SignatureRecord, SignatureEvidenceEnvelope,
        ):
            editor.create_model(model)
    with connection.cursor() as cursor:
        cursor.execute(request_uniqueness_statement(schema))

    class Keys:
        def active_key(self, tenant_id):
            return ScopedWrappingKey(tenant_id, 'test-v1', KeyState.ACTIVE, b'k' * 32)
        def historical_key(self, tenant_id, key_ref):
            assert key_ref == 'test-v1'
            return self.active_key(tenant_id)

    original_pdf = b'%PDF-1.7\noriginal synthetic fixture\n%%EOF\n'
    final_pdf = b'%PDF-1.7\nfinal synthetic fixture\n%%EOF\n'
    now = timezone.now()
    policy = SignaturePolicySnapshot(
        'contract', 1, 'v1', 300,
        (
            SignatureRoleRule('client', frozenset({'native'})),
            SignatureRoleRule('operator', frozenset({'native'})),
        ),
        (
            SignatureField(1, 100000, 100000, 200000, 100000, 'client'),
            SignatureField(1, 400000, 100000, 200000, 100000, 'operator'),
        ),
    )
    policy_digest = frozen_policy_digest(policy, page_count=1)
    roles = ('client', 'operator')
    with transaction.atomic():
        request = issue_signature_request(
            tenant_id=uuid4(), revision_id=uuid4(),
            document_sha256=hashlib.sha256(original_pdf).hexdigest(),
            frozen_policy=policy, page_count=1,
            identities=tuple(ParticipantIdentity(role, role) for role in roles),
        )
    assert request.policy_sha256 == policy_digest
    assert request.state == 'ready'
    expected = []
    artifacts = {}
    participants = list(SignatureParticipant.objects.filter(request=request).order_by('position'))
    session_args = dict(
        tenant_id=request.tenant_id, request_id=request.pk, revision_id=request.revision_id,
        participant_id=participants[0].pk, document_sha256=request.document_sha256,
        capabilities_sha256='c' * 64, frozen_policy=policy, page_count=1,
    )
    with transaction.atomic():
        for changes in (
            {'tenant_id': uuid4()},
            {'participant_id': participants[1].pk},
            {'frozen_policy': replace(policy, version=2)},
            {'document_sha256': '0' * 64},
        ):
            try:
                issue_native_session(**(session_args | changes))
            except SignatureLifecycleError:
                pass
            else:
                raise AssertionError('Invalid session issued')
            assert not SignatureSession.objects.exists()
        issue_native_session(**session_args)
        transaction.set_rollback(True)
    request.refresh_from_db()
    assert request.state == 'ready'
    assert not SignatureSession.objects.exists()
    close_args = dict(
        tenant_id=request.tenant_id, request_id=request.pk, revision_id=request.revision_id,
        document_sha256=request.document_sha256, policy_sha256=request.policy_sha256,
    )
    # Closing a request cancels every live session, including across rollback.
    with transaction.atomic():
        issued = issue_native_session(**session_args)
        try:
            close_signature_request(**close_args, target=RequestState.EXPIRED)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_request_expiry_invalid'
        else:
            raise AssertionError('Unexpired request expired')
        close_signature_request(**close_args, target=RequestState.CANCELLED)
        request.refresh_from_db()
        assert request.state == 'cancelled'
        assert SignatureSession.objects.get(pk=issued.scope.session_id).state == 'cancelled'
        try:
            issue_native_session(**session_args)
        except SignatureLifecycleError:
            pass
        else:
            raise AssertionError('Session issued for closed request')
        transaction.set_rollback(True)
    request.refresh_from_db()
    assert request.state == 'ready'
    assert not SignatureSession.objects.exists()

    # Expiry uses the server clock and atomically closes the outstanding challenge.
    with transaction.atomic():
        issued = issue_native_session(**session_args)
        expired_at = timezone.now() - timedelta(seconds=1)
        SignatureRequest.objects.filter(pk=request.pk).update(
            created_at=expired_at - timedelta(seconds=1), expires_at=expired_at,
        )
        SignatureSession.objects.filter(pk=issued.scope.session_id).update(
            created_at=expired_at - timedelta(seconds=1), expires_at=expired_at,
        )
        try:
            close_signature_request(**close_args, target=RequestState.CANCELLED)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_request_expiry_invalid'
        else:
            raise AssertionError('Expired request accepted cancellation')
        close_signature_request(**close_args, target=RequestState.EXPIRED)
        request.refresh_from_db()
        assert request.state == 'expired'
        assert SignatureSession.objects.get(pk=issued.scope.session_id).state == 'expired'
        # Terminal requests no longer occupy the unique live slot.
        replacement = issue_signature_request(
            tenant_id=request.tenant_id, revision_id=request.revision_id,
            document_sha256=request.document_sha256, frozen_policy=policy, page_count=1,
            identities=tuple(ParticipantIdentity(role, role) for role in roles),
        )
        assert replacement.pk != request.pk and replacement.state == 'ready'
        transaction.set_rollback(True)
    request.refresh_from_db()
    assert request.state == 'ready'
    assert not SignatureSession.objects.exists()
    assert SignatureRequest.objects.count() == 1

    # Abandon a real issued session and require a different one on retry.
    with transaction.atomic():
        abandoned = issue_native_session(**session_args)
        try:
            cancel_native_session(expected_scope=replace(abandoned.scope, tenant_id=str(uuid4())))
        except SignatureLifecycleError:
            pass
        else:
            raise AssertionError('Cross-tenant cancellation accepted')
        assert SignatureSession.objects.get(pk=abandoned.scope.session_id).state == 'active'
        assert cancel_native_session(expected_scope=abandoned.scope).value == 'cancelled'
        retry = issue_native_session(**session_args)
        assert retry.scope.session_id != abandoned.scope.session_id
        assert retry.token != abandoned.token
        assert not verify_challenge(
            retry.scope, abandoned.token,
            SignatureSession.objects.get(pk=retry.scope.session_id).challenge_digest,
        )
        expired_at = timezone.now() - timedelta(seconds=1)
        SignatureSession.objects.filter(pk=retry.scope.session_id).update(
            created_at=expired_at - timedelta(seconds=1), expires_at=expired_at,
        )
        assert cancel_native_session(expected_scope=retry.scope).value == 'expired'
        newest = issue_native_session(**session_args)
        assert newest.scope.session_id not in (abandoned.scope.session_id, retry.scope.session_id)
        transaction.set_rollback(True)
    assert not SignatureSession.objects.exists()
    request.refresh_from_db()
    assert request.state == 'ready'

    for participant in participants:
        role = participant.role
        with transaction.atomic():
            issued = issue_native_session(**(session_args | {'participant_id': participant.pk}))
            scope, token = issued.scope, issued.token
            session = SignatureSession.objects.get(pk=scope.session_id)
            assert token not in repr(issued)
            assert verify_challenge(scope, token, session.challenge_digest)
            assert session.challenge_digest != token
            assert session.expires_at == request.expires_at
            try:
                issue_native_session(**(session_args | {'participant_id': participant.pk}))
            except SignatureLifecycleError as exc:
                assert exc.code == 'signature_session_already_active'
            else:
                raise AssertionError('Second live session issued')
        request.refresh_from_db()
        assert request.state == 'in_progress'
        body = json.dumps({
            'version': VERSION, 'session_id': str(scope.session_id),
            'document_sha256': scope.document_sha256,
            'strokes': [[{'x': 0.1, 'y': 0.2}, {'x': 0.8, 'y': 0.9}]],
        }).encode()
        facts = dict(
            body=body, evidence_id=uuid4(),
            expected_scope=scope, expected_policy_sha256=request.policy_sha256,
            token=token, idempotency_key=uuid4(),
            frozen_policy=policy, page_count=1, acceptance=ConsentAcceptance(
                scope, request.policy_sha256, 'v1', 'e' * 64, 'fr',
                'actor-1', role, timezone.now(), True,
            ),
            consent_text_sha256='e' * 64, consent_locale='fr',
            key_provider=Keys(),
        )
        with transaction.atomic():
            for overrides in (
                {'body': b'{"version":"bad"}'},
                {'expected_scope': replace(scope, provider='native_wacom_stu')},
                {'frozen_policy': replace(policy, version=2)},
                {'page_count': 2},
            ):
                try:
                    stage_native_visual_record(**(facts | overrides))
                except SignatureLifecycleError as exc:
                    expected_error = (
                        'signature_policy_not_satisfied' if 'frozen_policy' in overrides
                        or 'page_count' in overrides else 'signature_capture_invalid'
                    )
                    assert exc.code == expected_error
                else:
                    raise AssertionError('Invalid visual capture was accepted')
                assert SignatureSession.objects.get(pk=scope.session_id).state == 'active'
                assert not SignatureRecord.objects.filter(pk=scope.session_id).exists()
            reference = stage_native_visual_record(**facts)
        with transaction.atomic():
            try:
                cancel_native_session(expected_scope=scope)
            except SignatureLifecycleError as exc:
                assert exc.code == 'signature_session_already_consumed'
            else:
                raise AssertionError('Consumed session cancelled')
        assert SignatureSession.objects.get(pk=scope.session_id).state == 'consumed'
        artifact = parse_visual_submission(body, scope=scope).canonical_bytes
        record = SignatureRecord.objects.get(pk=scope.session_id)
        assert record.artifact_sha256 == hashlib.sha256(artifact).hexdigest()
        expected.append(ExpectedRoleEvidence(
            participant.pk, role, reference.evidence_id, record.manifest_sha256, 'test-v1',
        ))
        artifacts[role] = (scope, artifact)
        if role == 'client':
            with transaction.atomic():
                SignatureEvidenceEnvelope.objects.filter(pk=scope.session_id).delete()
                try:
                    issue_native_session(**(session_args | {'participant_id': participants[1].pk}))
                except SignatureLifecycleError as exc:
                    assert exc.code == 'signature_policy_not_satisfied'
                else:
                    raise AssertionError('Next session issued without complete prior envelope')
                assert not SignatureSession.objects.filter(participant=participants[1]).exists()
                transaction.set_rollback(True)
            assert SignatureEvidenceEnvelope.objects.filter(pk=scope.session_id).exists()

    # Closing an unfinished request preserves every consumed session and evidence.
    for target in (RequestState.CANCELLED, RequestState.DECLINED):
        with transaction.atomic():
            close_signature_request(**close_args, target=target)
            request.refresh_from_db()
            assert request.state == target.value
            assert SignatureSession.objects.filter(state='consumed').count() == 2
            assert SignatureConsumptionReceipt.objects.count() == 2
            assert SignatureRecord.objects.count() == 2
            assert SignatureEvidenceEnvelope.objects.count() == 2
            transaction.set_rollback(True)
        request.refresh_from_db()
        assert request.state == 'in_progress'

    binding = FinalizationBinding(
        request.tenant_id, request.pk, request.revision_id, request.document_sha256,
        request.policy_sha256, hashlib.sha256(final_pdf).hexdigest(), tuple(expected),
    )
    event_id = uuid4()
    seen = []

    def verify_role(role, scope, artifact):
        assert (scope, artifact) == artifacts[role.role]
        assert parse_visual_submission(artifact, scope=scope).canonical_bytes == artifact
        seen.append(role.role)

    def verify_pdf(value, original, final):
        assert value == binding
        assert (original, final) == (original_pdf, final_pdf)

    def reference(kind, data):
        return PDFArtifactRef(
            binding.tenant_id, binding.request_id, binding.revision_id, kind,
            ArtifactFingerprint(hashlib.sha256(data).hexdigest(), len(data)),
        )
    original_ref, final_ref = reference('original', original_pdf), reference('final', final_pdf)
    objects = {pdf_artifact_key(original_ref): original_pdf, pdf_artifact_key(final_ref): final_pdf}
    source = PDFReadbackSource(original_ref, final_ref, lambda key: BytesIO(objects[key]))

    args = dict(
        binding=binding, frozen_policy=policy, page_count=1,
        event_id=event_id, schema=schema, key_provider=Keys(),
        verify_role_artifact=verify_role, document_source=source, verify_final_document=verify_pdf,
    )

    def count():
        with connection.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM ' + schema + '.titansign_finalization_outbox')
            return cursor.fetchone()[0]

    def rejected(**changes):
        with transaction.atomic():
            try:
                _finalize_candidate_in_transaction(**(args | changes))
            except (SignatureLifecycleError, OutboxError, RuntimeError):
                pass
            else:
                raise AssertionError('Invalid finalization accepted')
            request.refresh_from_db()
            assert request.state == 'in_progress'
        assert count() == 0

    for altered in (
        replace(binding, tenant_id=uuid4()),
        replace(binding, revision_id=uuid4()),
        replace(binding, policy_sha256='0' * 64),
        replace(binding, roles=tuple(expected[:1])),
        replace(binding, roles=tuple(reversed(expected))),
        replace(binding, roles=(replace(expected[0], evidence_id=uuid4()), expected[1])),
        replace(binding, roles=(replace(expected[0], manifest_sha256='0' * 64), expected[1])),
        replace(binding, roles=(replace(expected[0], key_ref='other'), expected[1])),
        replace(binding, final_sha256=binding.original_sha256),
    ):
        rejected(binding=altered)

    rejected(frozen_policy=replace(policy, version=2))
    rejected(page_count=2)
    rejected(verify_role_artifact=lambda *args: False)
    rejected(verify_final_document=lambda *args: False)

    def fail_pdf(*args):
        raise RuntimeError('synthetic durable PDF failure')
    rejected(verify_final_document=fail_pdf)

    with transaction.atomic():
        session_id = artifacts['operator'][0].session_id
        SignatureEvidenceEnvelope.objects.filter(pk=session_id).update(ciphertext=b'corrupt')
        rejected(verify_final_document=verify_pdf)
        transaction.set_rollback(True)

    with transaction.atomic():
        SignatureEvidenceEnvelope.objects.filter(pk=session_id).delete()
        rejected()
        transaction.set_rollback(True)

    with transaction.atomic():
        SignatureRequest.objects.filter(pk=request.pk).update(expires_at=timezone.now())
        rejected()
        transaction.set_rollback(True)

    # Exact byte substitution must fail even with a verifier that would accept the PDF.
    objects[pdf_artifact_key(final_ref)] = final_pdf + b'changed'
    rejected(verify_final_document=lambda *args: None)
    objects[pdf_artifact_key(final_ref)] = final_pdf
    rejected(document_source=replace(source, final=replace(final_ref, tenant_id=uuid4())))

    # An outbox conflict must not change request state.
    with transaction.atomic():
        stage_outbox_candidate(
            OutboxCandidate(
                uuid4(), binding.tenant_id, binding.request_id, binding.revision_id,
                binding.original_sha256, '1' * 64, '2' * 64,
            ), schema=schema,
        )
        try:
            _finalize_candidate_in_transaction(**args)
        except OutboxError:
            pass
        else:
            raise AssertionError('Conflicting outbox event accepted')
        request.refresh_from_db()
        assert request.state == 'in_progress'
        assert count() == 1
        transaction.set_rollback(True)

    # Completion must follow valid lifecycle edges, never an administrative status bypass.
    for prior in ('draft', 'ready', 'cancelled', 'declined', 'expired', 'failed'):
        with transaction.atomic():
            SignatureRequest.objects.filter(pk=request.pk).update(state=prior)
            try:
                _finalize_candidate_in_transaction(**args)
            except SignatureLifecycleError:
                pass
            else:
                raise AssertionError('Inadmissible lifecycle state completed')
            request.refresh_from_db()
            assert request.state == prior and count() == 0
            transaction.set_rollback(True)

    for prior in ('partially_signed', 'finalizing'):
        with transaction.atomic():
            SignatureRequest.objects.filter(pk=request.pk).update(state=prior)
            assert _finalize_candidate_in_transaction(**args) == event_id
            request.refresh_from_db()
            assert request.state == 'completed' and count() == 1
            transaction.set_rollback(True)
        request.refresh_from_db()
        assert request.state == 'in_progress' and count() == 0

    # The public boundary must refuse the database owner, even with valid inputs.
    with transaction.atomic():
        try:
            finalize_candidate_in_transaction(**args)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_vault_guard_unavailable'
        else:
            raise AssertionError('Owner bypassed the mandatory guard')
    assert count() == 0

    # Install existing append-only guards after destructive negative fixtures.
    with connection.cursor() as cursor:
        for statement in evidence_guard_statements(schema):
            cursor.execute(statement)

    # Finalization and delivery must work under the actual restricted role.
    # The test role is created and removed in the outer rolled-back transaction.
    role_name = 'ts_finalizer_' + uuid4().hex
    seen.clear()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                f'CREATE ROLE "{role_name}" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                'NOINHERIT NOREPLICATION NOBYPASSRLS'
            )
            for statement in evidence_runtime_grant_statements(schema, role_name):
                cursor.execute(statement)
            require_evidence_runtime_privileges(cursor, schema=schema, runtime_role=role_name)
            for model in (SignatureRequest, SignatureParticipant, SignatureSession):
                table = connection.ops.quote_name(model._meta.db_table)
                cursor.execute(f'GRANT SELECT, UPDATE ON {table} TO "{role_name}"')
            for statement in outbox_runtime_grant_statements(schema, role_name):
                cursor.execute(statement)
            cursor.execute(f'GRANT SELECT, INSERT ON projection TO "{role_name}"')
            # Validate disabled-guard detection without changing normal privileges.
            table = connection.ops.quote_name(SignatureRecord._meta.db_table)
            cursor.execute(f'ALTER TABLE {table} DISABLE TRIGGER ts_evidence_append_only')
            cursor.execute(f'SET LOCAL ROLE "{role_name}"')
        try:
            finalize_candidate_in_transaction(**args)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_vault_guard_unavailable'
        else:
            raise AssertionError('Disabled vault guard accepted')
        with connection.cursor() as cursor:
            cursor.execute('RESET ROLE')
            cursor.execute(f'ALTER TABLE {table} ENABLE TRIGGER ts_evidence_append_only')
            cursor.execute(f'SET LOCAL ROLE "{role_name}"')
        require_finalization_vault_ready(schema=schema)
        # Shadow an unqualified Core relation with an owner-created temp table.
        # Even though the actual vault is intact, the public boundary must refuse.
        with connection.cursor() as cursor:
            cursor.execute('RESET ROLE')
            core_table = connection.ops.quote_name(SignatureRequest._meta.db_table)
            cursor.execute(f'CREATE TEMP TABLE {core_table} (id uuid)')
            cursor.execute(f'SET LOCAL ROLE "{role_name}"')
        try:
            finalize_candidate_in_transaction(**args)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_vault_guard_unavailable'
        else:
            raise AssertionError('Shadow Core relation accepted')
        with connection.cursor() as cursor:
            cursor.execute('RESET ROLE')
            cursor.execute(f'DROP TABLE pg_temp.{core_table}')
            cursor.execute(f'SET LOCAL ROLE "{role_name}"')
        require_finalization_vault_ready(schema=schema)
        with connection.cursor() as cursor:
            cursor.execute('RESET ROLE')
            cursor.execute(
                'ALTER TABLE titansign_finalization_outbox '
                'DISABLE TRIGGER ts_outbox_metadata_guard'
            )
            cursor.execute(f'SET LOCAL ROLE "{role_name}"')
        try:
            finalize_candidate_in_transaction(**args)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_vault_guard_unavailable'
        else:
            raise AssertionError('Disabled outbox guard accepted')
        with connection.cursor() as cursor:
            cursor.execute('RESET ROLE')
            cursor.execute(
                'ALTER TABLE titansign_finalization_outbox '
                'ENABLE TRIGGER ts_outbox_metadata_guard'
            )
            cursor.execute(
                f'GRANT UPDATE (manifest_sha256) ON titansign_finalization_outbox TO "{role_name}"'
            )
            cursor.execute(f'SET LOCAL ROLE "{role_name}"')
        try:
            finalize_candidate_in_transaction(**args)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_vault_guard_unavailable'
        else:
            raise AssertionError('Excessive outbox privileges accepted')
        with connection.cursor() as cursor:
            cursor.execute('RESET ROLE')
            cursor.execute(
                'REVOKE UPDATE (manifest_sha256) ON titansign_finalization_outbox '
                f'FROM "{role_name}"'
            )
            cursor.execute(f'SET LOCAL ROLE "{role_name}"')
        assert finalize_candidate_in_transaction(**args) == event_id
        for statement in (
            'UPDATE titansign_finalization_outbox SET manifest_sha256 = manifest_sha256',
            'DELETE FROM titansign_finalization_outbox',
            'TRUNCATE titansign_finalization_outbox',
        ):
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute(statement)
            except DatabaseError as exc:
                assert getattr(exc.__cause__, 'sqlstate', None) == '42501'
            else:
                raise AssertionError('Outbox role exceeded column privileges')
        for model in (SignatureConsumptionReceipt, SignatureRecord, SignatureEvidenceEnvelope):
            table = connection.ops.quote_name(model._meta.db_table)
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute(f'SELECT * FROM {table} FOR UPDATE')
            except DatabaseError as exc:
                assert getattr(exc.__cause__, 'sqlstate', None) == '42501'
            else:
                raise AssertionError('Restricted role can lock mutable evidence rows')
        request.refresh_from_db()
        assert request.state == 'completed' and count() == 1

        def restricted_projection(event, alias):
            assert alias == 'default'
            with connection.cursor() as cursor:
                cursor.execute('INSERT INTO projection VALUES (%s)', [event.event_id])

        assert consume_verified_finalization_candidate(
            schema=schema, resolve_inputs=lambda event, alias: (binding, source, policy, 1),
            key_provider=Keys(), verify_role_artifact=verify_role,
            verify_final_document=verify_pdf, apply_database_projection=restricted_projection,
        ) == 'delivered'
        with connection.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM projection')
            assert cursor.fetchone() == (1,)
            cursor.execute('RESET ROLE')
        transaction.set_rollback(True)
    request.refresh_from_db()
    assert request.state == 'in_progress' and count() == 0
    assert seen == list(roles) * 2

    seen.clear()
    with transaction.atomic():
        assert _finalize_candidate_in_transaction(**args) == event_id
    request.refresh_from_db()
    assert request.state == 'completed' and count() == 1
    assert seen == list(roles)
    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT event_id, manifest_sha256 FROM '
            + schema + '.titansign_finalization_outbox'
        )
        assert cursor.fetchone() == (event_id, finalization_manifest(binding))
    with transaction.atomic():
        try:
            _finalize_candidate_in_transaction(**args)
        except SignatureLifecycleError:
            pass
        else:
            raise AssertionError('Completed request accepted a new finalization')
    assert count() == 1
    with transaction.atomic():
        try:
            close_signature_request(**close_args, target=RequestState.CANCELLED)
        except SignatureLifecycleError:
            pass
        else:
            raise AssertionError('Completed request cancelled')
        request.refresh_from_db()
        assert request.state == 'completed'

    def apply_projection(event, alias):
        assert alias == 'default'
        assert event.event_id == event_id
        with connection.cursor() as cursor:
            cursor.execute('INSERT INTO projection VALUES (%s)', [event.event_id])

    consumer = dict(
        schema=schema, resolve_inputs=lambda event, alias: (binding, source, policy, 1),
        key_provider=Keys(), verify_role_artifact=verify_role,
        verify_final_document=verify_pdf, apply_database_projection=apply_projection,
    )

    def projection_state():
        with connection.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM projection')
            projected = cursor.fetchone()[0]
            cursor.execute('SELECT state FROM ' + schema + '.titansign_finalization_outbox')
            return projected, cursor.fetchone()[0]

    def refused_projection(**changes):
        try:
            _consume_verified_finalization_candidate(**(consumer | changes))
        except SignatureLifecycleError:
            pass
        else:
            raise AssertionError('Unverified projection accepted')
        assert projection_state() == (0, 'pending')

    refused_projection(resolve_inputs=lambda event, alias: (
        replace(binding, policy_sha256='0' * 64), source, policy, 1,
    ))
    with transaction.atomic():
        SignatureRequest.objects.filter(pk=request.pk).update(state='finalizing')
        refused_projection()
        transaction.set_rollback(True)
    objects[pdf_artifact_key(final_ref)] = final_pdf + b'changed'
    refused_projection(verify_final_document=lambda *args: None)
    objects[pdf_artifact_key(final_ref)] = final_pdf
    refused_projection(resolve_inputs=lambda event, alias: (
        binding, source, replace(policy, version=2), 1,
    ))
    refused_projection(verify_role_artifact=lambda *args: False)
    with transaction.atomic():
        assert _consume_verified_finalization_candidate(**consumer) == 'delivered'
        assert projection_state() == (1, 'delivered')
        transaction.set_rollback(True)
    assert projection_state() == (0, 'pending')
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'CREATE ROLE "{role_name}" NOLOGIN NOSUPERUSER')
        cursor.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role_name}"')
        for statement in (
            *evidence_runtime_grant_statements(schema, role_name),
            *outbox_runtime_grant_statements(schema, role_name),
        ):
            cursor.execute(statement)
        for model in (SignatureRequest, SignatureParticipant, SignatureSession):
            table = connection.ops.quote_name(model._meta.db_table)
            cursor.execute(f'GRANT SELECT, UPDATE ON {table} TO "{role_name}"')
        cursor.execute(f'GRANT SELECT, INSERT ON projection TO "{role_name}"')
    try:
        with connection.cursor() as cursor:
            cursor.execute(f'SET ROLE "{role_name}"')
        result = run_finalization_batch(**consumer, should_stop=lambda: False)
        assert result == OutboxBatchResult(1, 0, 0)
        assert projection_state() == (1, 'delivered')
        result = run_finalization_batch(**consumer, should_stop=lambda: False)
        assert result == OutboxBatchResult(0, 0, 0)
    finally:
        with connection.cursor() as cursor:
            cursor.execute('RESET ROLE')
            cursor.execute(f'DROP OWNED BY "{role_name}"')
            cursor.execute(f'DROP ROLE "{role_name}"')
finally:
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO public')
        cursor.execute('DROP SCHEMA ' + schema + ' CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=90, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
