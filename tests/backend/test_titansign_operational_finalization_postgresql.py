"""Real PostgreSQL qualification for TS-019/020 atomic outbox projection & concurrency."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_operational_finalization_postgresql_atomicity_concurrency_and_replay():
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
from dataclasses import replace
from hashlib import sha256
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

from django.db import DatabaseError, connection, connections, transaction
from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_finalization import (
    ProjectionStatus,
    consume_operational_outbox_event_atomic,
    consume_operational_outbox_projection_pg,
    list_unprojected_receipts_pg,
    operational_projection_schema_statements,
    replay_quarantined_candidate_pg,
    replay_unprojected_receipt_pg,
)
from apps.signatures.operational_issuance import OperationalTarget
from apps.signatures.operational_revision_store import OperationalRevision
from apps.signatures.outbox_store import (
    MAX_ATTEMPTS,
    OutboxCandidate,
    RetryableOutboxError,
    list_quarantined_candidates,
    outbox_guard_statements,
    outbox_schema_statement,
    stage_outbox_candidate,
)

schema = 'ts_opfin_' + uuid4().hex
receipts = f'"{schema}"."titansign_operational_projection_receipt"'
outbox = f'"{schema}"."titansign_finalization_outbox"'
erp_effects = f'"{schema}"."fixture_erp_projection_effects"'

ORIGINAL_PDF = b'%PDF-1.7\noperational-pg-original\n%%EOF\n'
SIGNED_PDF = b'%PDF-1.7\noperational-pg-signed\n%%EOF\n'


def make_case():
    tenant_id = uuid4()
    dossier_id = uuid4()
    document_id = uuid4()
    revision_id = uuid4()
    request_id = uuid4()
    event_id = uuid4()
    application_id = uuid4()
    orig_sha = sha256(ORIGINAL_PDF).hexdigest()
    signed_sha = sha256(SIGNED_PDF).hexdigest()
    policy_sha = 'b' * 64
    target = OperationalTarget(
        tenant_id=tenant_id,
        activity='titan',
        dossier_id=dossier_id,
        document_id=document_id,
        revision_id=revision_id,
        event_id=event_id,
    )
    revision = OperationalRevision(
        target=target,
        template_key='titan.delivery_note.v1',
        application_id=application_id,
        pdf_sha256=orig_sha,
        pdf_bytes=ORIGINAL_PDF,
    )
    role = ExpectedRoleEvidence(
        participant_id=uuid4(),
        role='client',
        evidence_id=uuid4(),
        manifest_sha256='c' * 64,
        key_ref='ergon-v1',
    )
    binding = FinalizationBinding(
        tenant_id=tenant_id,
        request_id=request_id,
        revision_id=revision_id,
        original_sha256=orig_sha,
        policy_sha256=policy_sha,
        final_sha256=signed_sha,
        roles=(role,),
    )
    candidate = OutboxCandidate(
        event_id=uuid4(),
        tenant_id=tenant_id,
        request_id=request_id,
        revision_id=revision_id,
        original_sha256=orig_sha,
        final_sha256=signed_sha,
        manifest_sha256=finalization_manifest(binding),
    )
    return revision, binding, candidate


def ok_verify(orig, signed, rev, bind):
    assert orig == ORIGINAL_PDF and signed == SIGNED_PDF
    assert rev.target.revision_id == bind.revision_id


with connection.cursor() as cursor:
    cursor.execute(f'CREATE SCHEMA "{schema}"')

try:
    with connection.cursor() as cursor:
        cursor.execute(outbox_schema_statement(schema))
        for stmt in outbox_guard_statements(schema):
            cursor.execute(stmt)
        for stmt in operational_projection_schema_statements(schema):
            cursor.execute(stmt)
        cursor.execute(
            f'CREATE TABLE {erp_effects} ('
            'id serial PRIMARY KEY, tenant_id uuid NOT NULL, outbox_event_id uuid NOT NULL)'
        )

    # 1. Single outbox reuse: defer without adapter, rollback on crash, commit once on retry
    rev1, bind1, cand1 = make_case()
    with transaction.atomic():
        stage_outbox_candidate(cand1, schema=schema)

    def resolve1(cand, alias):
        assert cand.event_id == cand1.event_id
        return rev1, bind1, SIGNED_PDF

    # 1a. Prolonged adapter unavailability (12 consecutive polls):
    # - returns ('deferred', None) — never falsely claims persisted UNPROJECTED
    # - never increments attempts, never quarantines, 0 ERP effects, 0 phantom receipt rows
    for _ in range(12):
        state, receipt = consume_operational_outbox_event_atomic(
            schema=schema,
            resolve_operational_inputs=resolve1,
            verify_signed_pdf=ok_verify,
            apply_erp_projection=None,
            defer_when_unprojected=True,
        )
        assert state == 'deferred'
        assert receipt is None
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT count(*) FROM {erp_effects}')
        assert cursor.fetchone() == (0,)
        cursor.execute(
            f'SELECT count(*) FROM {receipts} WHERE outbox_event_id = %s', [cand1.event_id]
        )
        assert cursor.fetchone() == (0,), 'Phantom UNPROJECTED receipt must not exist!'
        cursor.execute(
            f'SELECT state, attempts FROM {outbox} WHERE event_id = %s', [cand1.event_id]
        )
        assert cursor.fetchone() == ('pending', 0), 'Adapter absence must not consume attempts!'

    # 1a-bis. Unsafe defer_when_unprojected=False without allow_durable_unprojected_ack is refused
    try:
        consume_operational_outbox_event_atomic(
            schema=schema,
            resolve_operational_inputs=resolve1,
            verify_signed_pdf=ok_verify,
            apply_erp_projection=None,
            defer_when_unprojected=False,
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_unprojected_ack_forbidden'
    else:
        raise AssertionError('Unsafe unprojected ack was accepted without explicit opt-in')

    # 1b. Simulate crash / exception AFTER ERP DB write inside callback -> atomic rollback of BOTH.
    def crashing_projection(receipt, alias):
        with connections[alias].cursor() as cursor:
            cursor.execute(
                f'INSERT INTO {erp_effects} (tenant_id, outbox_event_id) VALUES (%s, %s)',
                [receipt.tenant_id, receipt.outbox_event_id],
            )
        raise RuntimeError('simulated crash before commit')

    try:
        consume_operational_outbox_event_atomic(
            schema=schema,
            resolve_operational_inputs=resolve1,
            verify_signed_pdf=ok_verify,
            apply_erp_projection=crashing_projection,
        )
    except RuntimeError as exc:
        assert 'simulated crash before commit' in str(exc)
    else:
        raise AssertionError('Crashing projection did not abort transaction')
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT count(*) FROM {erp_effects}')
        assert cursor.fetchone() == (0,), 'ERP effect survived rollback!'
        cursor.execute(
            f'SELECT count(*) FROM {receipts} WHERE outbox_event_id = %s', [cand1.event_id]
        )
        assert cursor.fetchone() == (0,), 'Receipt survived rollback!'
        cursor.execute(
            f'SELECT state, attempts FROM {outbox} WHERE event_id = %s', [cand1.event_id]
        )
        assert cursor.fetchone() == ('pending', 0)

    # 1c. Adapter mounted later -> atomic commit of ERP effect + receipt + delivered (attempts=1).
    def real_projection(receipt, alias):
        with connections[alias].cursor() as cursor:
            cursor.execute(
                f'INSERT INTO {erp_effects} (tenant_id, outbox_event_id) VALUES (%s, %s)',
                [receipt.tenant_id, receipt.outbox_event_id],
            )

    state, res_ok = consume_operational_outbox_event_atomic(
        schema=schema,
        resolve_operational_inputs=resolve1,
        verify_signed_pdf=ok_verify,
        apply_erp_projection=real_projection,
    )
    assert state == 'delivered' and res_ok is not None
    assert res_ok.projection_status is ProjectionStatus.PROJECTED
    assert res_ok.manifest_sha256 == cand1.manifest_sha256
    with connection.cursor() as cursor:
        cursor.execute(
            f'SELECT count(*) FROM {erp_effects} WHERE outbox_event_id = %s', [cand1.event_id]
        )
        assert cursor.fetchone() == (1,)
        cursor.execute(
            f'SELECT state, attempts FROM {outbox} WHERE event_id = %s', [cand1.event_id]
        )
        assert cursor.fetchone() == ('delivered', 1)

    # 1d. Explicit durable UNPROJECTED intake + list + replay into PROJECTED
    rev_unp, bind_unp, cand_unp = make_case()
    with transaction.atomic():
        stage_outbox_candidate(cand_unp, schema=schema)

    state, unp_receipt = consume_operational_outbox_event_atomic(
        schema=schema,
        resolve_operational_inputs=lambda c, a: (rev_unp, bind_unp, SIGNED_PDF),
        verify_signed_pdf=ok_verify,
        apply_erp_projection=None,
        defer_when_unprojected=False,
        allow_durable_unprojected_ack=True,
    )
    assert state == 'delivered' and unp_receipt is not None
    assert unp_receipt.projection_status is ProjectionStatus.UNPROJECTED
    pending_unp = list_unprojected_receipts_pg(schema=schema, tenant_id=cand_unp.tenant_id)
    assert len(pending_unp) == 1 and pending_unp[0].outbox_event_id == cand_unp.event_id
    with transaction.atomic():
        replayed = replay_unprojected_receipt_pg(
            schema=schema,
            revision=rev_unp,
            binding=bind_unp,
            candidate=cand_unp,
            signed_pdf_bytes=SIGNED_PDF,
            verify_signed_pdf=ok_verify,
            apply_erp_projection=real_projection,
        )
    assert replayed.projection_status is ProjectionStatus.PROJECTED
    assert list_unprojected_receipts_pg(schema=schema, tenant_id=cand_unp.tenant_id) == ()
    # Idempotent replay does not duplicate ERP effect
    with transaction.atomic():
        replayed2 = replay_unprojected_receipt_pg(
            schema=schema,
            revision=rev_unp,
            binding=bind_unp,
            candidate=cand_unp,
            signed_pdf_bytes=SIGNED_PDF,
            verify_signed_pdf=ok_verify,
            apply_erp_projection=real_projection,
        )
    assert replayed2.projection_status is ProjectionStatus.PROJECTED
    with connection.cursor() as cursor:
        cursor.execute(
            f'SELECT count(*) FROM {erp_effects} WHERE outbox_event_id = %s', [cand_unp.event_id]
        )
        assert cursor.fetchone() == (1,)

    # 1e. Genuine repeated RetryableOutboxError -> quarantined (attempts=5), then controlled replay
    rev_q, bind_q, cand_q = make_case()
    with transaction.atomic():
        stage_outbox_candidate(cand_q, schema=schema)

    def transient_erp_failure(receipt, alias):
        with connections[alias].cursor() as cursor:
            cursor.execute(
                f'INSERT INTO {erp_effects} (tenant_id, outbox_event_id) VALUES (%s, %s)',
                [receipt.tenant_id, receipt.outbox_event_id],
            )
        raise RetryableOutboxError('transient_lock_timeout')

    for attempt in range(1, MAX_ATTEMPTS + 1):
        expected_state = 'quarantined' if attempt == MAX_ATTEMPTS else 'pending'
        st, rec = consume_operational_outbox_event_atomic(
            schema=schema,
            resolve_operational_inputs=lambda c, a: (rev_q, bind_q, SIGNED_PDF),
            verify_signed_pdf=ok_verify,
            apply_erp_projection=transient_erp_failure,
        )
        assert st == expected_state and rec is None
        if expected_state == 'pending':
            with connection.cursor() as cursor:
                cursor.execute(
                    f"UPDATE {outbox} SET available_at = clock_timestamp() - interval '1 second' "
                    "WHERE event_id = %s",
                    [cand_q.event_id],
                )
    quarantined = list_quarantined_candidates(schema=schema, tenant_id=cand_q.tenant_id)
    assert quarantined == (cand_q,)
    with connection.cursor() as cursor:
        cursor.execute(
            f'SELECT count(*) FROM {erp_effects} WHERE outbox_event_id = %s', [cand_q.event_id]
        )
        assert cursor.fetchone() == (0,)
    with transaction.atomic():
        q_res = replay_quarantined_candidate_pg(
            schema=schema,
            revision=rev_q,
            binding=bind_q,
            candidate=cand_q,
            signed_pdf_bytes=SIGNED_PDF,
            verify_signed_pdf=ok_verify,
            apply_erp_projection=real_projection,
        )
    assert q_res.projection_status is ProjectionStatus.PROJECTED
    # Idempotent second quarantine replay -> still 1 ERP effect
    with transaction.atomic():
        q_res2 = replay_quarantined_candidate_pg(
            schema=schema,
            revision=rev_q,
            binding=bind_q,
            candidate=cand_q,
            signed_pdf_bytes=SIGNED_PDF,
            verify_signed_pdf=ok_verify,
            apply_erp_projection=real_projection,
        )
    assert q_res2.projection_status is ProjectionStatus.PROJECTED
    with connection.cursor() as cursor:
        cursor.execute(
            f'SELECT count(*) FROM {erp_effects} WHERE outbox_event_id = %s', [cand_q.event_id]
        )
        assert cursor.fetchone() == (1,)

    # 2. Explicit UNPROJECTED -> PROJECTED transition + 8-thread PostgreSQL concurrency stress
    rev2, bind2, cand2 = make_case()
    with transaction.atomic():
        unprojected_row = consume_operational_outbox_projection_pg(
            schema=schema,
            revision=rev2,
            binding=bind2,
            candidate=cand2,
            signed_pdf_bytes=SIGNED_PDF,
            verify_signed_pdf=ok_verify,
            apply_erp_projection=None,
        )
    assert unprojected_row.projection_status is ProjectionStatus.UNPROJECTED
    with connection.cursor() as cursor:
        cursor.execute(
            f'SELECT projection_status FROM {receipts} WHERE outbox_event_id = %s', [cand2.event_id]
        )
        assert cursor.fetchone() == ('unprojected',)

    def concurrent_worker(_):
        try:
            with transaction.atomic():
                return consume_operational_outbox_projection_pg(
                    schema=schema,
                    revision=rev2,
                    binding=bind2,
                    candidate=cand2,
                    signed_pdf_bytes=SIGNED_PDF,
                    verify_signed_pdf=ok_verify,
                    apply_erp_projection=real_projection,
                )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(concurrent_worker, range(8)))
    assert len(results) == 8
    assert all(r.projection_status is ProjectionStatus.PROJECTED for r in results)
    with connection.cursor() as cursor:
        cursor.execute(
            f'SELECT count(*) FROM {erp_effects} WHERE outbox_event_id = %s', [cand2.event_id]
        )
        assert cursor.fetchone() == (1,), 'Duplicate ERP projection under 8 concurrent workers!'

    # 3. Conflicting replay on same (tenant_id, outbox_event_id) with altered key_ref/roles/PDF
    forged_role = replace(bind2.roles[0], key_ref='ergon-v2-tampered')
    forged_bind = replace(bind2, roles=(forged_role,))
    forged_cand = replace(cand2, manifest_sha256=finalization_manifest(forged_bind))
    try:
        with transaction.atomic():
            consume_operational_outbox_projection_pg(
                schema=schema,
                revision=rev2,
                binding=forged_bind,
                candidate=forged_cand,
                signed_pdf_bytes=SIGNED_PDF,
                verify_signed_pdf=ok_verify,
                apply_erp_projection=real_projection,
            )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_operational_finalization_conflict', exc.code
    else:
        raise AssertionError('Conflicting replay with altered role key_ref was accepted')

    # 4. PostgreSQL trigger blocks DELETE, TRUNCATE, binding tamper, and projected->unprojected
    for sql in (
        f"UPDATE {receipts} SET projection_status = 'unprojected', projected_at = NULL "
        f"WHERE outbox_event_id = '{cand2.event_id}'",
        f"UPDATE {receipts} SET manifest_sha256 = repeat('f', 64) "
        f"WHERE outbox_event_id = '{cand2.event_id}'",
        f"DELETE FROM {receipts} WHERE outbox_event_id = '{cand2.event_id}'",
        f"TRUNCATE TABLE {receipts}",
    ):
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(sql)
        except DatabaseError:
            pass
        else:
            raise AssertionError(f'Forbidden receipt mutation succeeded: {sql}')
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
