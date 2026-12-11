"""Bounded TitanSign qualification tests for QUALIFICATION_ONLY acceptance."""

import hashlib
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence import EvidenceReference, evidence_manifest_fingerprint
from apps.signatures.evidence_crypto import EvidenceBinding, decrypt_evidence, encrypt_evidence
from apps.signatures.evidence_guards import (
    audit_guard_statements,
    audit_writer_grant_statements,
    evidence_guard_statements,
    evidence_runtime_grant_statements,
)
from apps.signatures.lifecycle import SignatureLifecycleError


def test_qualification_guard_ddl_remains_append_only_and_schema_scoped():
    schema = "ts_qual_schema"
    evidence_ddl = evidence_guard_statements(schema)
    audit_ddl = audit_guard_statements(schema)
    runtime_grants = evidence_runtime_grant_statements(schema, "ts_qual_runtime")
    audit_grants = audit_writer_grant_statements(schema, "ts_qual_writer")

    assert len(evidence_ddl) == 4
    assert all(f'"{schema}".' in stmt for stmt in evidence_ddl)
    assert sum("BEFORE UPDATE OR DELETE OR TRUNCATE" in stmt for stmt in evidence_ddl) == 3

    assert len(audit_ddl) == 2
    assert "TitanSign audit is append-only" in audit_ddl[0]
    assert "BEFORE UPDATE OR DELETE OR TRUNCATE" in audit_ddl[1]

    assert runtime_grants[0] == f'REVOKE CREATE ON SCHEMA "{schema}" FROM "ts_qual_runtime"'
    assert audit_grants[-1].startswith("GRANT INSERT ON TABLE")
    assert "SELECT" not in audit_grants[-1]


def test_qualification_evidence_envelope_rejects_cross_tenant_binding():
    artifact = b"synthetic-titansign-qualification-artifact"
    reference = EvidenceReference(uuid4(), hashlib.sha256(artifact).hexdigest(), len(artifact))
    scope = ChallengeScope(
        uuid4(),
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        "web",
        "c" * 64,
        "a" * 64,
    )
    receipt_fingerprint = "d" * 64
    consent_sha256 = "e" * 64
    manifest_sha256 = evidence_manifest_fingerprint(
        scope=scope,
        reference=reference,
        receipt_fingerprint=receipt_fingerprint,
        consent_sha256=consent_sha256,
    )
    binding = EvidenceBinding(
        scope=scope,
        reference=reference,
        receipt_fingerprint=receipt_fingerprint,
        consent_sha256=consent_sha256,
        manifest_sha256=manifest_sha256,
    )
    wrapping_key = b"q" * 32
    encrypted = encrypt_evidence(
        binding=binding,
        artifact=artifact,
        key_ref="qual-v1",
        wrapping_key=wrapping_key,
    )

    assert (
        decrypt_evidence(
            binding=binding,
            envelope=encrypted,
            expected_key_ref="qual-v1",
            wrapping_key=wrapping_key,
        )
        == artifact
    )

    other_scope = replace(scope, tenant_id=str(uuid4()))
    other_manifest = evidence_manifest_fingerprint(
        scope=other_scope,
        reference=reference,
        receipt_fingerprint=receipt_fingerprint,
        consent_sha256=consent_sha256,
    )
    tampered_binding = replace(binding, scope=other_scope, manifest_sha256=other_manifest)
    with pytest.raises(SignatureLifecycleError) as exc_info:
        decrypt_evidence(
            binding=tampered_binding,
            envelope=encrypted,
            expected_key_ref="qual-v1",
            wrapping_key=wrapping_key,
        )
    assert exc_info.value.code == "signature_evidence_integrity_failed"


def test_qualification_postgresql_audit_append_only_and_uniqueness():
    if (
        os.environ.get("POSTGRES_DB") != "titansign_ci_schema"
        or os.environ.get("POSTGRES_USER") != "titansign_ci"
        or os.environ.get("POSTGRES_HOST") != "localhost"
        or os.environ.get("POSTGRES_PORT") != "5432"
    ):
        pytest.skip("Requires the dedicated TitanSign CI PostgreSQL service")

    script = """
import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings

database = {
    'ENGINE': 'django.db.backends.postgresql',
    'NAME': 'titansign_ci_schema',
    'USER': 'titansign_ci',
    'PASSWORD': 'titansign_ci',
    'HOST': 'localhost',
    'PORT': '5432',
}
settings.configure(
    INSTALLED_APPS=['apps.signatures'],
    DATABASES={'default': dict(database)},
    USE_TZ=True,
)
import django
django.setup()

from django.db import DatabaseError, IntegrityError, connections, transaction
from apps.signatures.evidence_guards import audit_guard_statements
from apps.signatures.models import SignatureEvidenceAccessEvent

db = connections['default']
assert db.vendor == 'postgresql'
schema = 'ts_qual_' + uuid4().hex

with db.cursor() as cursor:
    cursor.execute('CREATE SCHEMA ' + schema)

try:
    with db.cursor() as cursor:
        cursor.execute('SET search_path TO ' + schema)
        cursor.execute('SET statement_timeout TO 5000')

    with db.schema_editor() as editor:
        editor.create_model(SignatureEvidenceAccessEvent)

    with db.cursor() as cursor:
        for stmt in audit_guard_statements(schema):
            cursor.execute(stmt)

    attempt_id = uuid4()
    tenant_id = uuid4()
    evidence_id = uuid4()

    event = SignatureEvidenceAccessEvent.objects.create(
        attempt_id=attempt_id,
        actor_id=42,
        tenant_id=tenant_id,
        evidence_id=evidence_id,
        outcome='attempt',
    )

    # Duplicate attempt outcome for the same attempt_id must fail via partial unique constraint.
    try:
        with transaction.atomic():
            SignatureEvidenceAccessEvent.objects.create(
                attempt_id=attempt_id,
                actor_id=42,
                tenant_id=tenant_id,
                evidence_id=evidence_id,
                outcome='attempt',
            )
    except IntegrityError:
        pass
    else:
        raise AssertionError('Duplicate attempt event was accepted')

    # Distinct terminal outcome for the same attempt_id succeeds once.
    SignatureEvidenceAccessEvent.objects.create(
        attempt_id=attempt_id,
        actor_id=42,
        tenant_id=tenant_id,
        evidence_id=evidence_id,
        outcome='denied',
    )

    # Second terminal outcome for the same attempt_id must fail.
    try:
        with transaction.atomic():
            SignatureEvidenceAccessEvent.objects.create(
                attempt_id=attempt_id,
                actor_id=42,
                tenant_id=tenant_id,
                evidence_id=evidence_id,
                outcome='release_ready',
            )
    except IntegrityError:
        pass
    else:
        raise AssertionError('Second terminal outcome was accepted')

    # Append-only trigger must block UPDATE, DELETE, and TRUNCATE.
    table = f'"{schema}"."signatures_signatureevidenceaccessevent"'
    for mutation_sql, params in (
        (f"UPDATE {table} SET outcome = %s WHERE id = %s", ['failed', str(event.pk)]),
        (f"DELETE FROM {table} WHERE id = %s", [str(event.pk)]),
        (f"TRUNCATE TABLE {table}", []),
    ):
        try:
            with transaction.atomic():
                with db.cursor() as cursor:
                    cursor.execute(mutation_sql, params)
        except DatabaseError as exc:
            assert 'TitanSign audit is append-only' in str(exc), str(exc)
        else:
            raise AssertionError(f'Mutation unexpectedly succeeded: {mutation_sql}')

    assert SignatureEvidenceAccessEvent.objects.filter(attempt_id=attempt_id).count() == 2
finally:
    connections.close_all()
    with db.cursor() as cursor:
        cursor.execute('DROP SCHEMA IF EXISTS ' + schema + ' CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path.cwd(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
