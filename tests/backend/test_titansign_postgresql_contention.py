"""Exercise real PostgreSQL row contention against the unregistered draft schema."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_postgresql_session_contention():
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
        pytest.skip("Requires the dedicated TitanSign CI PostgreSQL service")

    script = """
import hashlib
import os
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings
database = {
    'ENGINE': 'django.db.backends.postgresql',
    'NAME': 'titansign_ci_schema', 'USER': 'titansign_ci',
    'PASSWORD': 'titansign_ci', 'HOST': 'localhost', 'PORT': os.environ['POSTGRES_PORT'],
}
settings.configure(
    INSTALLED_APPS=['apps.signatures'],
    DATABASES={'default': dict(database), 'contender': dict(database)},
    USE_TZ=True,
)
import django
django.setup()
from django.db import DatabaseError, IntegrityError, connections, transaction
from django.utils import timezone
from apps.signatures.challenge import ChallengeScope, issue_challenge
from apps.signatures.consent import ConsentAcceptance, consent_fingerprint
from apps.signatures.evidence import EvidenceReference, evidence_manifest_fingerprint
from apps.signatures.evidence_crypto import EncryptedEvidence, EvidenceBinding
from apps.signatures.evidence_keys import KeyState, ScopedWrappingKey, decrypt_with_provider
from apps.signatures.evidence_access import EvidenceReadGrant
from apps.signatures.evidence_storage import read_authorized_evidence, read_staged_evidence
from apps.signatures.evidence_guards import (
    EvidencePrivilegeError, audit_guard_statements, audit_writer_grant_statements,
    evidence_guard_statements, evidence_runtime_grant_statements,
    require_audit_writer_privileges, require_evidence_runtime_privileges,
    require_evidence_append_only_guards,
)
from apps.signatures.idempotency import completion_fingerprint
from apps.signatures.evidence_recovery import inspect_evidence_page
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import (
    SignatureConsumptionReceipt, SignatureEvidenceEnvelope, SignatureParticipant, SignatureRecord,
    SignatureRequest, SignatureSession, SignatureEvidenceAccessEvent,
)
from apps.signatures.transactions import (
    consume_session_in_transaction, record_session_consumption, stage_signature_record,
)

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
        for model in (SignatureRequest, SignatureParticipant, SignatureSession,
                      SignatureConsumptionReceipt, SignatureRecord, SignatureEvidenceEnvelope,
                      SignatureEvidenceAccessEvent):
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
    scope = ChallengeScope(
        uuid4(), str(request.tenant_id), str(request.pk), str(request.revision_id),
        str(participant.pk), 'web', 'c' * 64, request.document_sha256,
    )
    token, digest = issue_challenge(scope)
    session = SignatureSession.objects.create(
        id=scope.session_id, participant=participant, provider='web',
        capabilities_sha256='c' * 64, challenge_digest=digest,
        created_at=now, expires_at=end, state='active',
    )
    facts = dict(expected_scope=scope, expected_policy_sha256='b' * 64, token=token)

    def rejected(expected, **overrides):
        try:
            consume_session_in_transaction(**(facts | overrides))
        except SignatureLifecycleError as exc:
            assert exc.code == expected, exc.code
        else:
            raise AssertionError('Invalid consumption was accepted')

    receipt_facts = facts | dict(
        idempotency_key=uuid4(), submission_sha256='f' * 64, ordered_roles=('client',),
        acceptance=ConsentAcceptance(
            scope, 'b' * 64, 'v1', '9' * 64, 'fr', 'actor-1', 'person-1', now, True,
        ),
        consent_version='v1', consent_text_sha256='9' * 64, consent_locale='fr',
    )
    class TestKeys:
        def active_key(self, tenant_id):
            return ScopedWrappingKey(tenant_id, 'test-v1', KeyState.ACTIVE, b'k' * 32)

        def historical_key(self, tenant_id, key_ref):
            assert key_ref == 'test-v1'
            return self.active_key(tenant_id)

    class MissingKeys:
        def active_key(self, tenant_id):
            raise RuntimeError('synthetic key unavailable')

    key_provider = TestKeys()

    rejected('signature_transaction_required')
    with transaction.atomic():
        rejected('signature_challenge_invalid', token='0' * 64)
        rejected('signature_challenge_invalid', expected_policy_sha256='e' * 64)
        rejected('signature_challenge_invalid',
                 expected_scope=replace(scope, document_sha256='f' * 64))
        rejected('signature_challenge_invalid',
                 expected_scope=replace(scope, tenant_id=str(uuid4())))
        for change in (
            {'accepted': False}, {'text_sha256': '8' * 64}, {'signer_ref': 'other'},
            {'accepted_at': end}, {'scope': replace(scope, provider='native')},
        ):
            bad = replace(receipt_facts['acceptance'], **change)
            try:
                record_session_consumption(**(receipt_facts | {'acceptance': bad}))
            except SignatureLifecycleError as exc:
                assert exc.code == 'signature_consent_required', exc.code
            else:
                raise AssertionError('Invalid consent accepted')
            session.refresh_from_db()
            assert session.state == 'active' and session.consumed_at is None
            assert not SignatureConsumptionReceipt.objects.filter(session=session).exists()
        artifact = b'synthetic evidence'
        reference = EvidenceReference(uuid4(), hashlib.sha256(artifact).hexdigest(), len(artifact))
        try:
            stage_signature_record(
                **receipt_facts, evidence=reference, artifact=b'bad content',
                key_provider=key_provider,
            )
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_evidence_integrity_failed', exc.code
        else:
            raise AssertionError('Invalid evidence reference accepted')
        session.refresh_from_db()
        assert session.state == 'active' and session.consumed_at is None
        assert not SignatureConsumptionReceipt.objects.filter(session=session).exists()
        try:
            stage_signature_record(
                **receipt_facts, evidence=reference, artifact=artifact, key_provider=MissingKeys(),
            )
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_evidence_key_unavailable', exc.code
        else:
            raise AssertionError('Missing key accepted')
        session.refresh_from_db()
        assert session.state == 'active' and session.consumed_at is None
        assert not SignatureConsumptionReceipt.objects.filter(session=session).exists()
        assert not SignatureRecord.objects.filter(pk=session.pk).exists()
        assert not SignatureEvidenceEnvelope.objects.filter(pk=session.pk).exists()
        stage_signature_record(
            **receipt_facts, evidence=reference, artifact=artifact, key_provider=key_provider,
        )
        assert SignatureConsumptionReceipt.objects.filter(session=session).exists()
        assert SignatureRecord.objects.filter(pk=session.pk).exists()
        assert SignatureEvidenceEnvelope.objects.filter(pk=session.pk).exists()
        transaction.set_rollback(True)
    session.refresh_from_db()
    assert session.state == 'active' and session.consumed_at is None
    assert not SignatureConsumptionReceipt.objects.filter(session=session).exists()
    assert not SignatureRecord.objects.filter(pk=session.pk).exists()
    assert not SignatureEvidenceEnvelope.objects.filter(pk=session.pk).exists()

    # Seed a deliberately inconsistent receipt to force a real unique violation.
    # The inner savepoint must roll back consumption without poisoning the caller.
    with transaction.atomic():
        conflict = SignatureConsumptionReceipt.objects.create(
            session=session, idempotency_key=uuid4(), fingerprint='1' * 64,
            consent_sha256='2' * 64,
        )
        try:
            record_session_consumption(**receipt_facts)
        except IntegrityError as exc:
            assert getattr(exc.__cause__, 'sqlstate', None) == '23505', str(exc)
        else:
            raise AssertionError('Duplicate receipt unexpectedly inserted')
        session.refresh_from_db()
        assert session.state == 'active' and session.consumed_at is None
        assert SignatureConsumptionReceipt.objects.filter(pk=conflict.pk).count() == 1
        conflict.delete()

    # A later participant cannot consume before the first required role.
    second = SignatureParticipant.objects.create(
        request=request, role='operator', position=2, signer_ref='person-2',
    )
    second_scope = replace(scope, session_id=uuid4(), participant_id=str(second.pk))
    second_token, second_digest = issue_challenge(second_scope)
    second_session = SignatureSession.objects.create(
        id=second_scope.session_id, participant=second, provider='web',
        capabilities_sha256='c' * 64, challenge_digest=second_digest,
        created_at=now, expires_at=end, state='active',
    )
    receipt_facts['ordered_roles'] = ('client', 'operator')
    second_facts = receipt_facts | dict(
        expected_scope=second_scope, token=second_token, idempotency_key=uuid4(),
        acceptance=replace(receipt_facts['acceptance'], scope=second_scope,
                           signer_ref='person-2'),
    )
    with transaction.atomic():
        try:
            record_session_consumption(**second_facts)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_participant_out_of_order', exc.code
        else:
            raise AssertionError('Participant skipped the first required role')
        second_session.refresh_from_db()
        assert second_session.state == 'active' and second_session.consumed_at is None
        assert not SignatureConsumptionReceipt.objects.filter(session=second_session).exists()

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

        stage_signature_record(
            **receipt_facts, evidence=reference, artifact=artifact, key_provider=key_provider,
        )

    # After the first commit, the contender sees the consumed state.
    with transaction.atomic(using='contender'):
        locked = SignatureSession.objects.using('contender').select_for_update().get(
            pk=session.pk,
        )
        assert locked.state == 'consumed'
        rejected('signature_session_already_consumed', using='contender')
        receipt = SignatureConsumptionReceipt.objects.using('contender').get(session=session)
        assert receipt.idempotency_key == receipt_facts['idempotency_key']
        consent_digest = consent_fingerprint(
            receipt_facts['acceptance'], scope=scope, policy_sha256='b' * 64,
            version='v1', text_sha256='9' * 64, locale='fr', signer_ref='person-1',
            starts_at=now, ends_at=locked.consumed_at,
        )
        assert receipt.consent_sha256 == consent_digest
        record = SignatureRecord.objects.using('contender').get(pk=session.pk)
        assert record.evidence_id == reference.evidence_id
        assert record.manifest_sha256 == evidence_manifest_fingerprint(
            scope=scope, reference=reference, receipt_fingerprint=receipt.fingerprint,
            consent_sha256=receipt.consent_sha256,
        )
        stored = SignatureEvidenceEnvelope.objects.using('contender').get(pk=session.pk)
        envelope = EncryptedEvidence(
            stored.version, stored.key_ref, bytes(stored.nonce),
            bytes(stored.wrapped_key), bytes(stored.ciphertext),
        )
        assert bytes(stored.ciphertext) != artifact
        assert len(stored.ciphertext) == len(artifact) + 16
        binding = EvidenceBinding(
            scope, reference, receipt.fingerprint, receipt.consent_sha256,
            record.manifest_sha256,
        )
        assert decrypt_with_provider(
            provider=key_provider, binding=binding, envelope=envelope,
            expected_key_ref=stored.key_ref,
        ) == artifact
        read_facts = dict(
            expected_scope=scope, expected_evidence_id=reference.evidence_id,
            expected_policy_sha256='b' * 64, expected_key_ref='test-v1',
            key_provider=key_provider, using='contender',
        )
        assert read_staged_evidence(**read_facts) == artifact

        class NoLookup:
            def historical_key(self, tenant_id, key_ref):
                raise AssertionError('Unexpected key lookup')

        grant = EvidenceReadGrant(
            1, request.tenant_id, scope, reference.evidence_id,
            True, True, True, True, True, True, timezone.now(),
        )
        result = read_authorized_evidence(grant=grant, audit_using='default', **read_facts)
        assert result == artifact
        for change in (
            {'read_allowed': False}, {'object_allowed': False}, {'membership_active': False},
            {'step_up_verified': False}, {'tenant_id': uuid4()},
        ):
            try:
                read_authorized_evidence(
                    grant=replace(grant, **change), audit_using='default',
                    **(read_facts | {'key_provider': NoLookup()}),
                )
            except SignatureLifecycleError as exc:
                assert exc.code == 'signature_evidence_access_denied', exc.code
            else:
                raise AssertionError('Unauthorized evidence read accepted')

        events = SignatureEvidenceAccessEvent.objects.using('default')
        assert events.filter(outcome='attempt').count() == 6
        assert events.filter(outcome='release_ready').count() == 1
        assert events.filter(outcome='denied').count() == 5
        for started in events.filter(outcome='attempt'):
            assert events.filter(attempt_id=started.attempt_id).count() == 2
        assert events.filter(actor_id=1).count() == 12

        try:
            read_authorized_evidence(grant=grant, audit_using='contender', **read_facts)
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_evidence_audit_unavailable'
        else:
            raise AssertionError('Read succeeded without independent audit')

        # Force a real DB error on the final audit write, without altering proof data.
        audit_table = primary.ops.quote_name(SignatureEvidenceAccessEvent._meta.db_table)
        with primary.cursor() as cursor:
            cursor.execute(
                f'ALTER TABLE {audit_table} ADD CONSTRAINT test_block_release '
                "CHECK (outcome <> 'release_ready') NOT VALID"
            )
        try:
            try:
                read_authorized_evidence(grant=grant, audit_using='default', **read_facts)
            except SignatureLifecycleError as exc:
                assert exc.code == 'signature_evidence_audit_unavailable'
            else:
                raise AssertionError('Read succeeded after terminal audit failure')
            assert events.filter(outcome='attempt').count() == 7
            assert events.filter(outcome='release_ready').count() == 1
        finally:
            with primary.cursor() as cursor:
                cursor.execute(f'ALTER TABLE {audit_table} DROP CONSTRAINT test_block_release')
        assert events.count() == 13

        # A provider exception is normalized to a different error code.
        # Thus these invalid scopes must be rejected before key resolution.
        for overrides in (
            {'expected_scope': replace(scope, tenant_id=str(uuid4()))},
            {'expected_scope': replace(scope, participant_id=str(uuid4()))},
            {'expected_scope': replace(scope, document_sha256='0' * 64)},
            {'expected_scope': replace(scope, session_id=uuid4())},
            {'expected_evidence_id': uuid4()},
            {'expected_policy_sha256': '0' * 64},
            {'expected_key_ref': 'other'},
        ):
            try:
                read_staged_evidence(**(read_facts | overrides | {'key_provider': NoLookup()}))
            except SignatureLifecycleError as exc:
                assert exc.code == 'signature_evidence_integrity_failed', exc.code
            else:
                raise AssertionError('Wrong evidence scope accepted')

        # Test a corrupted manifest and ciphertext inside rolled-back savepoints.
        for model, values in (
            (SignatureRecord, {'manifest_sha256': '0' * 64}),
            (SignatureEvidenceEnvelope, {'ciphertext': bytes(len(stored.ciphertext))}),
        ):
            with transaction.atomic(using='contender'):
                model.objects.using('contender').filter(pk=session.pk).update(**values)
                try:
                    read_staged_evidence(**read_facts)
                except SignatureLifecycleError as exc:
                    assert exc.code == 'signature_evidence_integrity_failed', exc.code
                else:
                    raise AssertionError('Corrupted stored evidence accepted')
                transaction.set_rollback(True, using='contender')
        assert read_staged_evidence(**read_facts) == artifact
        submission = completion_fingerprint(scope, 'f' * 64)
        assert receipt.fingerprint == hashlib.sha256(
            f'titansign-consumption-v2:{submission}:{consent_digest}'.encode('ascii')
        ).hexdigest()
        try:
            record_session_consumption(**receipt_facts, using='contender')
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_session_already_consumed'
        else:
            raise AssertionError('Replay was accepted')
        assert SignatureConsumptionReceipt.objects.using('contender').count() == 1

    # Install candidate DDL only after the earlier corruption simulation.
    # A subsequent legitimate insertion must still be possible.
    with transaction.atomic():
        with primary.cursor() as cursor:
            for statement in evidence_guard_statements(schema):
                cursor.execute(statement)

    session.refresh_from_db()
    assert session.state == 'consumed' and now <= session.consumed_at < end
    with transaction.atomic():
        SignatureSession.objects.filter(pk=second_session.pk).update(
            state='consumed', consumed_at=now,
        )
        first = inspect_evidence_page(tenant_id=request.tenant_id, limit=1)
        assert first.next_cursor is not None
        last = inspect_evidence_page(tenant_id=request.tenant_id, after=first.next_cursor, limit=1)
        assert last.next_cursor is None
        assert first.findings + last.findings == ((second_session.pk, 'missing_receipt'),)
        transaction.set_rollback(True)
    with transaction.atomic():
        try:
            stage_signature_record(
                **second_facts, evidence=reference, artifact=artifact, key_provider=key_provider,
            )
        except IntegrityError as exc:
            assert getattr(exc.__cause__, 'sqlstate', None) == '23505', str(exc)
        else:
            raise AssertionError('Duplicate evidence identifier accepted')
        second_session.refresh_from_db()
        assert second_session.state == 'active' and second_session.consumed_at is None
        assert not SignatureConsumptionReceipt.objects.filter(session=second_session).exists()
        stage_signature_record(
            **second_facts, evidence=replace(reference, evidence_id=uuid4()), artifact=artifact,
            key_provider=key_provider,
        )
    second_session.refresh_from_db()
    assert second_session.state == 'consumed'
    assert SignatureConsumptionReceipt.objects.count() == 2
    assert SignatureRecord.objects.count() == 2
    assert SignatureEvidenceEnvelope.objects.count() == 2
    # Use actual SQL rather than model methods, including TRUNCATE.
    for model, column in (
        (SignatureConsumptionReceipt, 'fingerprint'),
        (SignatureRecord, 'manifest_sha256'),
        (SignatureEvidenceEnvelope, 'key_ref'),
    ):
        table = primary.ops.quote_name(model._meta.db_table)
        field = primary.ops.quote_name(column)
        statements = (
            f'UPDATE {table} SET {field} = {field}',
            f'DELETE FROM {table}',
            f'TRUNCATE TABLE {table} CASCADE',
        )
        for statement in statements:
            try:
                with transaction.atomic():
                    with primary.cursor() as cursor:
                        cursor.execute(statement)
            except DatabaseError as exc:
                assert getattr(exc.__cause__, 'sqlstate', None) == '55000', str(exc)
            else:
                raise AssertionError('Protected evidence mutation accepted')
        assert model.objects.count() == 2
    assert read_staged_evidence(**read_facts) == artifact

    # A transactional NOLOGIN test role must neither own nor administer the vault.
    # All role creation, grants and temporary data are rolled back together.
    role = 'ts_runtime_' + uuid4().hex
    with transaction.atomic():
        with primary.cursor() as cursor:
            cursor.execute(
                f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                'NOINHERIT NOREPLICATION NOBYPASSRLS'
            )
            for statement in evidence_runtime_grant_statements(schema, role):
                cursor.execute(statement)
            require_evidence_runtime_privileges(cursor, schema=schema, runtime_role=role)

        # Test effective privileges that direct table-level REVOKE does not cover.
        table = primary.ops.quote_name(SignatureRecord._meta.db_table)
        group = 'ts_group_' + uuid4().hex
        for statement, expected in (
            (f'GRANT UPDATE (manifest_sha256) ON {table} TO "{role}"',
             'evidence_runtime_table_unsafe'),
            (f'GRANT INSERT ON {table} TO "{role}" WITH GRANT OPTION',
             'evidence_runtime_table_unsafe'),
            (f'REVOKE INSERT ON {table} FROM "{role}"', 'evidence_runtime_table_unsafe'),
            (f'GRANT CREATE ON SCHEMA "{schema}" TO "{role}"',
             'evidence_runtime_schema_unsafe'),
            (f'GRANT CREATE ON SCHEMA "{schema}" TO PUBLIC',
             'evidence_runtime_schema_unsafe'),
            (f'ALTER ROLE "{role}" BYPASSRLS', 'evidence_runtime_role_unsafe'),
        ):
            with transaction.atomic():
                with primary.cursor() as cursor:
                    cursor.execute(statement)
                    try:
                        require_evidence_runtime_privileges(
                            cursor, schema=schema, runtime_role=role,
                        )
                    except EvidencePrivilegeError as exc:
                        assert str(exc) == expected, str(exc)
                    else:
                        raise AssertionError('Unsafe runtime privileges accepted')
                transaction.set_rollback(True)

        with transaction.atomic():
            with primary.cursor() as cursor:
                cursor.execute(f'CREATE ROLE "{group}" NOLOGIN')
                cursor.execute(f'GRANT "{group}" TO "{role}"')
                try:
                    require_evidence_runtime_privileges(cursor, schema=schema, runtime_role=role)
                except EvidencePrivilegeError as exc:
                    assert str(exc) == 'evidence_runtime_role_unsafe'
                else:
                    raise AssertionError('Runtime role membership accepted')
            transaction.set_rollback(True)

        with primary.cursor() as cursor:
            require_evidence_runtime_privileges(cursor, schema=schema, runtime_role=role)
            cursor.execute(f'SET LOCAL ROLE "{role}"')
            cursor.execute('SELECT current_user')
            assert cursor.fetchone()[0] == role

        for model, column in (
            (SignatureConsumptionReceipt, 'fingerprint'),
            (SignatureRecord, 'manifest_sha256'),
            (SignatureEvidenceEnvelope, 'key_ref'),
        ):
            table = primary.ops.quote_name(model._meta.db_table)
            field = primary.ops.quote_name(column)
            with primary.cursor() as cursor:
                cursor.execute(f'SELECT count(*) FROM {table}')
                assert cursor.fetchone()[0] == 2
                # Privilege check without creating synthetic inconsistent evidence.
                cursor.execute(f'INSERT INTO {table} SELECT * FROM {table} WHERE false')
                assert cursor.rowcount == 0

            statements = (
                f'UPDATE {table} SET {field} = {field}',
                f'DELETE FROM {table}',
                f'TRUNCATE TABLE {table}',
                f'ALTER TABLE {table} DISABLE TRIGGER ts_evidence_append_only',
                f'DROP TABLE {table} CASCADE',
            )
            for statement in statements:
                try:
                    with transaction.atomic():
                        with primary.cursor() as cursor:
                            cursor.execute(statement)
                except DatabaseError as exc:
                    assert getattr(exc.__cause__, 'sqlstate', None) == '42501', str(exc)
                else:
                    raise AssertionError('Runtime role exceeded evidence permissions')

        with primary.cursor() as cursor:
            cursor.execute('RESET ROLE')
        transaction.set_rollback(True)
    with primary.cursor() as cursor:
        cursor.execute('SELECT 1 FROM pg_roles WHERE rolname = %s', [role])
        assert cursor.fetchone() is None
    assert SignatureEvidenceEnvelope.objects.count() == 2

    with transaction.atomic():
        with primary.cursor() as cursor:
            for statement in audit_guard_statements(schema):
                cursor.execute(statement)
            require_evidence_append_only_guards(cursor, schema=schema)
    audit_table = primary.ops.quote_name(SignatureEvidenceAccessEvent._meta.db_table)
    for unsafe_ddl in (
        f'DROP TRIGGER ts_audit_append_only ON {audit_table}',
        f'ALTER TABLE {audit_table} DISABLE TRIGGER ts_audit_append_only',
        f'ALTER TABLE {audit_table} ENABLE REPLICA TRIGGER ts_audit_append_only',
    ):
        with transaction.atomic():
            with primary.cursor() as cursor:
                cursor.execute(unsafe_ddl)
                try:
                    require_evidence_append_only_guards(cursor, schema=schema)
                except EvidencePrivilegeError as exc:
                    assert 'guard attestation failed' in str(exc)
                else:
                    raise AssertionError('Unsafe audit guard was accepted')
            transaction.set_rollback(True)
        with primary.cursor() as cursor:
            require_evidence_append_only_guards(cursor, schema=schema)
    for statement in (
        f'UPDATE {audit_table} SET outcome = outcome',
        f'DELETE FROM {audit_table}',
        f'TRUNCATE {audit_table}',
    ):
        try:
            with transaction.atomic():
                with primary.cursor() as cursor:
                    cursor.execute(statement)
        except DatabaseError as exc:
            assert getattr(exc.__cause__, 'sqlstate', None) == '55000', str(exc)
        else:
            raise AssertionError('Audit mutation accepted')

    writer = 'ts_audit_' + uuid4().hex
    with transaction.atomic():
        with primary.cursor() as cursor:
            cursor.execute(
                f'CREATE ROLE "{writer}" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                'NOINHERIT NOREPLICATION NOBYPASSRLS'
            )
            for statement in audit_writer_grant_statements(schema, writer):
                cursor.execute(statement)
            require_audit_writer_privileges(cursor, schema=schema, writer_role=writer)
        with transaction.atomic():
            with primary.cursor() as cursor:
                cursor.execute(f'GRANT SELECT (outcome) ON {audit_table} TO "{writer}"')
                try:
                    require_audit_writer_privileges(cursor, schema=schema, writer_role=writer)
                except EvidencePrivilegeError:
                    pass
                else:
                    raise AssertionError('Audit writer column read accepted')
            transaction.set_rollback(True)

        with primary.cursor() as cursor:
            cursor.execute(f'SET LOCAL ROLE "{writer}"')
        # Use the real ORM insert path under the restricted role.
        SignatureEvidenceAccessEvent.objects.create(attempt_id=uuid4(), outcome='attempt')
        for statement in (
            f'SELECT * FROM {audit_table}',
            f'UPDATE {audit_table} SET outcome = outcome',
            f'DELETE FROM {audit_table}',
            f'TRUNCATE {audit_table}',
            f'ALTER TABLE {audit_table} DISABLE TRIGGER ts_audit_append_only',
            f'DROP TABLE {audit_table}',
        ):
            try:
                with transaction.atomic():
                    with primary.cursor() as cursor:
                        cursor.execute(statement)
            except DatabaseError as exc:
                assert getattr(exc.__cause__, 'sqlstate', None) == '42501', str(exc)
            else:
                raise AssertionError('Audit writer exceeded permissions')
        with primary.cursor() as cursor:
            cursor.execute('RESET ROLE')
        assert SignatureEvidenceAccessEvent.objects.count() == 14
        transaction.set_rollback(True)
    assert SignatureEvidenceAccessEvent.objects.count() == 13

    assert not inspect_evidence_page(tenant_id=request.tenant_id, limit=1).findings
    assert inspect_evidence_page(tenant_id=uuid4()).next_cursor is None
    request.refresh_from_db()
    assert request.state == 'in_progress'  # No finalization from a staged reference.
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
