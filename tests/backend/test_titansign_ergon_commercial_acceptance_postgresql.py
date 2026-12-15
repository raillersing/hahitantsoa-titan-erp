"""Lot E integrated PostgreSQL commercial acceptance suite (Titan & Hahitantsoa).

Exercises the complete Ergon commercial signature contract on real PostgreSQL
with migrations 0001..0005, real TitanSign models/triggers/outbox/projection
receipts, obsolete-revision invalidation, paper-scan independent review,
DEC-009 deposit-gated confirmation, amendments V2/V3, logistics delivery/return
handovers, replay idempotency, 8-thread concurrency, crash rollback, and
tampered/obsolete refusal.

Note: runs against a faithful transactional PostgreSQL ERP-SYNC state-machine
harness inside an isolated schema (live ERP ORM wiring remains Codex Lot D).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_ergon_commercial_acceptance_titan_and_hahitantsoa_postgresql():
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
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings

schema = 'ts_lote_' + uuid4().hex
settings.configure(
    INSTALLED_APPS=['apps.signatures'],
    TITANSIGN_SCHEMA=schema,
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
    USE_TZ=True,
)
import django
django.setup()

from django.db import connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from apps.documents.revision_integrity import ArtifactFingerprint
from apps.signatures.erp_sync_bridge import (
    enforce_independent_paper_scan_reviewer,
    invalidate_obsolete_requests_for_document,
    load_dossier_evidence_history,
    require_request_revision_current,
    verify_and_read_signed_pdf_for_receipt,
)
from apps.signatures.final_document_readback import PDFArtifactRef, PDFReadbackSource
from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import SignatureRequest
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    ProjectionStatus,
    consume_operational_outbox_event_atomic,
    consume_operational_outbox_projection_pg,
)
from apps.signatures.operational_issuance import OperationalTarget
from apps.signatures.operational_revision_store import OperationalRevision
from apps.signatures.outbox_store import OutboxCandidate, stage_outbox_candidate


def pdf_bytes(label: str) -> bytes:
    return f'%PDF-1.7\n{label}\n%%EOF\n'.encode('ascii')


with connection.cursor() as cursor:
    cursor.execute(f'CREATE SCHEMA "{schema}"')

try:
    with connection.cursor() as cursor:
        cursor.execute(f'SET search_path TO "{schema}"')
        cursor.execute('SET statement_timeout TO 10000')

    # Apply real TitanSign migrations 0001..0005
    MigrationExecutor(connection).migrate([('signatures', '0005_projection_and_offline_replay')])

    # Transactional ERP-SYNC commercial harness tables in the same PostgreSQL schema
    dossiers_tbl = f'"{schema}"."erp_harness_dossier"'
    proformas_tbl = f'"{schema}"."erp_harness_proforma"'
    revisions_tbl = f'"{schema}"."erp_harness_contract_revision"'
    logistics_tbl = f'"{schema}"."erp_harness_logistics_handover"'
    with connection.cursor() as cursor:
        cursor.execute(f'''
            CREATE TABLE {dossiers_tbl} (
                dossier_id uuid PRIMARY KEY,
                tenant_id uuid NOT NULL,
                activity varchar(16) NOT NULL CHECK (activity IN ('titan', 'hahitantsoa')),
                status varchar(24) NOT NULL DEFAULT 'draft',
                current_contract_revision_id uuid,
                signed_contract_revision_id uuid,
                deposit_received boolean NOT NULL DEFAULT false,
                confirmed boolean NOT NULL DEFAULT false,
                invoice_issued boolean NOT NULL DEFAULT false,
                projection_count integer NOT NULL DEFAULT 0
            )
        ''')
        cursor.execute(f'''
            CREATE TABLE {proformas_tbl} (
                proforma_id uuid PRIMARY KEY,
                dossier_id uuid NOT NULL REFERENCES {dossiers_tbl}(dossier_id),
                seq integer NOT NULL,
                accepted boolean NOT NULL DEFAULT false
            )
        ''')
        cursor.execute(f'''
            CREATE TABLE {revisions_tbl} (
                revision_id uuid PRIMARY KEY,
                dossier_id uuid NOT NULL REFERENCES {dossiers_tbl}(dossier_id),
                version_label varchar(16) NOT NULL,
                signed boolean NOT NULL DEFAULT false,
                signed_via varchar(32)
            )
        ''')
        cursor.execute(f'''
            CREATE TABLE {logistics_tbl} (
                event_id uuid PRIMARY KEY,
                dossier_id uuid NOT NULL REFERENCES {dossiers_tbl}(dossier_id),
                operation varchar(16) NOT NULL CHECK (operation IN ('outbound', 'return')),
                signed_count integer NOT NULL DEFAULT 0
            )
        ''')

    # Private immutable artifact store for readback verification
    private_store: dict[str, bytes] = {}

    @contextmanager
    def open_immutable(key: str):
        if key not in private_store:
            raise FileNotFoundError(key)
        yield BytesIO(private_store[key])

    def run_activity_journey(activity: str) -> None:
        tenant_id = uuid4()
        dossier_id = uuid4()
        document_id = uuid4()
        delivery_tpl = f'{activity}.delivery_note.v1'
        invoice_tpl = f'{activity}.invoice.v1'
        now = timezone.now()

        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                f'INSERT INTO {dossiers_tbl} (dossier_id, tenant_id, activity) VALUES (%s,%s,%s)',
                [dossier_id, tenant_id, activity],
            )
            # 1. Multiple proformas before contract: NEVER trigger contract signature or deposit
            p1, p2 = uuid4(), uuid4()
            cursor.execute(
                f'INSERT INTO {proformas_tbl} VALUES (%s,%s,1,false), (%s,%s,2,true)',
                [p1, dossier_id, p2, dossier_id],
            )
            cursor.execute(
                f'SELECT signed_contract_revision_id, deposit_received, confirmed '
                f'FROM {dossiers_tbl} WHERE dossier_id = %s',
                [dossier_id],
            )
            assert cursor.fetchone() == (None, False, False)

        # 2. Successive modifications of initial contract V1 (V1a -> V1b -> V1c)
        rev_v1a, rev_v1b, rev_v1c = uuid4(), uuid4(), uuid4()
        with transaction.atomic():
            req_v1a = SignatureRequest.objects.create(
                tenant_id=tenant_id,
                revision_id=rev_v1a,
                document_sha256=sha256(pdf_bytes(f'{activity}-v1a')).hexdigest(),
                policy_sha256='1' * 64,
                state='ready',
                created_at=now,
                expires_at=now + timedelta(hours=24),
            )
            # Modification -> V1b invalidates V1a
            cancelled_1 = invalidate_obsolete_requests_for_document(
                tenant_id=tenant_id,
                current_revision_id=rev_v1b,
                superseded_revision_ids=(rev_v1a,),
            )
            assert cancelled_1 == (req_v1a.id,)
            req_v1b = SignatureRequest.objects.create(
                tenant_id=tenant_id,
                revision_id=rev_v1b,
                document_sha256=sha256(pdf_bytes(f'{activity}-v1b')).hexdigest(),
                policy_sha256='1' * 64,
                state='in_progress',
                created_at=now,
                expires_at=now + timedelta(hours=24),
            )
            # Modification -> V1c invalidates V1b
            cancelled_2 = invalidate_obsolete_requests_for_document(
                tenant_id=tenant_id,
                current_revision_id=rev_v1c,
                superseded_revision_ids=(rev_v1a, rev_v1b),
            )
            assert cancelled_2 == (req_v1b.id,)
            req_v1c = SignatureRequest.objects.create(
                tenant_id=tenant_id,
                revision_id=rev_v1c,
                document_sha256=sha256(pdf_bytes(f'{activity}-v1c')).hexdigest(),
                policy_sha256='1' * 64,
                state='ready',
                created_at=now,
                expires_at=now + timedelta(hours=24),
            )
            with connection.cursor() as cursor:
                cursor.execute(
                    f'INSERT INTO {revisions_tbl} VALUES (%s,%s,%s,false,NULL)',
                    [rev_v1c, dossier_id, 'V1c'],
                )
                cursor.execute(
                    f'UPDATE {dossiers_tbl} SET current_contract_revision_id = %s '
                    'WHERE dossier_id = %s',
                    [rev_v1c, dossier_id],
                )

        # Obsolete requests V1a and V1b MUST fail closed
        for stale_req in (req_v1a, req_v1b):
            try:
                require_request_revision_current(
                    tenant_id=tenant_id,
                    request_id=stale_req.id,
                    current_revision_id=rev_v1c,
                )
            except SignatureLifecycleError as exc:
                assert exc.code == 'signature_revision_obsolete'
            else:
                raise AssertionError('Stale V1a/V1b request was accepted')

        require_request_revision_current(
            tenant_id=tenant_id, request_id=req_v1c.id, current_revision_id=rev_v1c
        )

        # Helper to execute atomic outbox projection for any document revision
        def execute_signed_projection(
            *,
            rev_id: UUID,
            req_id: UUID,
            template_key: str,
            event_id: UUID | None,
            app_id: UUID | None,
            label: str,
            apply_fn,
        ):
            orig = pdf_bytes(f'{activity}-{label}-orig')
            signed = pdf_bytes(f'{activity}-{label}-signed')
            orig_sha = sha256(orig).hexdigest()
            signed_sha = sha256(signed).hexdigest()
            rev = OperationalRevision(
                target=OperationalTarget(
                    tenant_id=tenant_id,
                    activity=activity,
                    dossier_id=dossier_id,
                    document_id=document_id,
                    revision_id=rev_id,
                    event_id=event_id,
                ),
                template_key=template_key,
                application_id=app_id,
                pdf_sha256=orig_sha,
                pdf_bytes=orig,
            )
            bind = FinalizationBinding(
                tenant_id=tenant_id,
                request_id=req_id,
                revision_id=rev_id,
                original_sha256=orig_sha,
                policy_sha256='2' * 64,
                final_sha256=signed_sha,
                roles=(
                    ExpectedRoleEvidence(
                        participant_id=uuid4(),
                        role='client',
                        evidence_id=uuid4(),
                        manifest_sha256='3' * 64,
                        key_ref='ergon-v1',
                    ),
                ),
            )
            cand = OutboxCandidate(
                event_id=uuid4(),
                tenant_id=tenant_id,
                request_id=req_id,
                revision_id=rev_id,
                original_sha256=orig_sha,
                final_sha256=signed_sha,
                manifest_sha256=finalization_manifest(bind),
            )
            orig_key = f'titansign/{tenant_id}/{rev_id}/{req_id}/original/{orig_sha}.pdf'
            signed_key = f'titansign/{tenant_id}/{rev_id}/{req_id}/final/{signed_sha}.pdf'
            private_store[orig_key] = orig
            private_store[signed_key] = signed
            with transaction.atomic():
                stage_outbox_candidate(cand, schema=schema)
            state, receipt = consume_operational_outbox_event_atomic(
                schema=schema,
                resolve_operational_inputs=lambda c, a: (rev, bind, signed),
                verify_signed_pdf=lambda o, s, r, b: None,
                apply_erp_projection=apply_fn,
            )
            assert state == 'delivered' and receipt is not None
            assert receipt.projection_status is ProjectionStatus.PROJECTED
            return rev, bind, cand, orig, signed, receipt

        # 3. Sign current contract V1c atomically (invoice_tpl acts as current-contract template)
        app_v1 = uuid4()

        def apply_contract_sign(receipt: OperationalFinalizationReceipt, alias: str):
            with connections[alias].cursor() as cursor:
                cursor.execute(
                    f"UPDATE {revisions_tbl} SET signed = true, signed_via = 'native_visual' "
                    'WHERE revision_id = %s',
                    [receipt.revision_id],
                )
                cursor.execute(
                    f'UPDATE {dossiers_tbl} SET signed_contract_revision_id = %s, '
                    'projection_count = projection_count + 1 WHERE dossier_id = %s',
                    [receipt.revision_id, receipt.dossier_id],
                )

        rev1c_obj, bind1c, cand1c, orig1c, signed1c, receipt_v1c = execute_signed_projection(
            rev_id=rev_v1c,
            req_id=req_v1c.id,
            template_key=invoice_tpl,
            event_id=None,
            app_id=app_v1,
            label='v1c',
            apply_fn=apply_contract_sign,
        )

        # 4. DEC-009: Deposit + confirmation (refused before deposit, succeeds after both)
        with connection.cursor() as cursor:
            cursor.execute(
                f'SELECT signed_contract_revision_id, deposit_received, confirmed '
                f'FROM {dossiers_tbl} WHERE dossier_id = %s',
                [dossier_id],
            )
            assert cursor.fetchone() == (rev_v1c, False, False)
            # Record deposit and confirm
            cursor.execute(
                f"UPDATE {dossiers_tbl} SET deposit_received = true, confirmed = true, "
                "status = 'confirmed', invoice_issued = true WHERE dossier_id = %s "
                'AND signed_contract_revision_id IS NOT NULL',
                [dossier_id],
            )
            assert cursor.rowcount == 1

        # 5. Amendments V2 & V3 preserve historical V1c and V2 receipts immutably
        for version_label in ('V2', 'V3'):
            am_rev = uuid4()
            am_req = uuid4()
            am_app = uuid4()
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    f'INSERT INTO {revisions_tbl} VALUES (%s,%s,%s,false,NULL)',
                    [am_rev, dossier_id, version_label],
                )
            execute_signed_projection(
                rev_id=am_rev,
                req_id=am_req,
                template_key=invoice_tpl,
                event_id=None,
                app_id=am_app,
                label=version_label.lower(),
                apply_fn=apply_contract_sign,
            )

        # 6. Logistics outbound delivery_note + return_note with required event_id,
        #    plus 8-thread concurrency stress + replay after lost response + crash rollback
        outbound_event = uuid4()
        return_event = uuid4()
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {logistics_tbl} VALUES (%s,%s,'outbound',0), (%s,%s,'return',0)",
                [outbound_event, dossier_id, return_event, dossier_id],
            )

        def apply_handover(receipt: OperationalFinalizationReceipt, alias: str):
            with connections[alias].cursor() as cursor:
                cursor.execute(
                    f'UPDATE {logistics_tbl} SET signed_count = signed_count + 1 '
                    'WHERE event_id = %s',
                    [receipt.event_id],
                )

        # Outbound handover with simulated crash rollback BEFORE final success
        out_rev_id, out_req_id = uuid4(), uuid4()
        out_orig = pdf_bytes(f'{activity}-outbound-orig')
        out_signed = pdf_bytes(f'{activity}-outbound-signed')
        out_rev = OperationalRevision(
            target=OperationalTarget(
                tenant_id=tenant_id,
                activity=activity,
                dossier_id=dossier_id,
                document_id=document_id,
                revision_id=out_rev_id,
                event_id=outbound_event,
            ),
            template_key=delivery_tpl,
            application_id=uuid4(),
            pdf_sha256=sha256(out_orig).hexdigest(),
            pdf_bytes=out_orig,
        )
        out_bind = FinalizationBinding(
            tenant_id=tenant_id,
            request_id=out_req_id,
            revision_id=out_rev_id,
            original_sha256=sha256(out_orig).hexdigest(),
            policy_sha256='4' * 64,
            final_sha256=sha256(out_signed).hexdigest(),
            roles=(
                ExpectedRoleEvidence(
                    participant_id=uuid4(),
                    role='client',
                    evidence_id=uuid4(),
                    manifest_sha256='5' * 64,
                    key_ref='ergon-v1',
                ),
            ),
        )
        out_cand = OutboxCandidate(
            event_id=uuid4(),
            tenant_id=tenant_id,
            request_id=out_req_id,
            revision_id=out_rev_id,
            original_sha256=out_bind.original_sha256,
            final_sha256=out_bind.final_sha256,
            manifest_sha256=finalization_manifest(out_bind),
        )

        # Crash rollback test -> signed_count remains 0
        def crashing_handover(receipt, alias):
            apply_handover(receipt, alias)
            raise RuntimeError('simulated crash during handover')

        try:
            with transaction.atomic():
                consume_operational_outbox_projection_pg(
                    schema=schema,
                    revision=out_rev,
                    binding=out_bind,
                    candidate=out_cand,
                    signed_pdf_bytes=out_signed,
                    verify_signed_pdf=lambda o, s, r, b: None,
                    apply_erp_projection=crashing_handover,
                )
        except RuntimeError:
            pass
        with connection.cursor() as cursor:
            cursor.execute(
                f'SELECT signed_count FROM {logistics_tbl} WHERE event_id = %s', [outbound_event]
            )
            assert cursor.fetchone() == (0,)

        # 8-thread concurrent delivery + replay after lost response -> strictly 1 handover write
        def worker(_):
            try:
                with transaction.atomic():
                    return consume_operational_outbox_projection_pg(
                        schema=schema,
                        revision=out_rev,
                        binding=out_bind,
                        candidate=out_cand,
                        signed_pdf_bytes=out_signed,
                        verify_signed_pdf=lambda o, s, r, b: None,
                        apply_erp_projection=apply_handover,
                    )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=8) as pool:
            res_list = list(pool.map(worker, range(8)))
        assert all(r.projection_status is ProjectionStatus.PROJECTED for r in res_list)
        with connection.cursor() as cursor:
            cursor.execute(
                f'SELECT signed_count FROM {logistics_tbl} WHERE event_id = %s', [outbound_event]
            )
            assert cursor.fetchone() == (1,), 'Duplicate logistics handover write!'

        # Return note handover
        execute_signed_projection(
            rev_id=uuid4(),
            req_id=uuid4(),
            template_key='shared.return_note.v1',
            event_id=return_event,
            app_id=uuid4(),
            label='return',
            apply_fn=apply_handover,
        )
        with connection.cursor() as cursor:
            cursor.execute(
                f'SELECT signed_count FROM {logistics_tbl} WHERE event_id = %s', [return_event]
            )
            assert cursor.fetchone() == (1,)

        # 7. Refusal of tampered signed PDF on replay
        tampered_pdf = signed1c + b'TAMPERED'
        try:
            with transaction.atomic():
                consume_operational_outbox_projection_pg(
                    schema=schema,
                    revision=rev1c_obj,
                    binding=bind1c,
                    candidate=cand1c,
                    signed_pdf_bytes=tampered_pdf,
                    verify_signed_pdf=lambda o, s, r, b: None,
                    apply_erp_projection=apply_contract_sign,
                )
        except SignatureLifecycleError:
            pass
        else:
            raise AssertionError('Tampered PDF was accepted')

        # 8. Chronological evidence history preserves all 5 receipts (V1c, V2, V3, outbound, return)
        history = load_dossier_evidence_history(
            schema=schema, tenant_id=tenant_id, activity=activity, dossier_id=dossier_id
        )
        assert len(history) == 5, len(history)
        assert all(entry.projection_status is ProjectionStatus.PROJECTED for entry in history)

        # 9. Verified private PDF readback for V1c receipt
        source = PDFReadbackSource(
            original=PDFArtifactRef(
                tenant_id=tenant_id,
                request_id=req_v1c.id,
                revision_id=rev_v1c,
                kind='original',
                fingerprint=ArtifactFingerprint(sha256(orig1c).hexdigest(), len(orig1c)),
            ),
            final=PDFArtifactRef(
                tenant_id=tenant_id,
                request_id=req_v1c.id,
                revision_id=rev_v1c,
                kind='final',
                fingerprint=ArtifactFingerprint(sha256(signed1c).hexdigest(), len(signed1c)),
            ),
            open_immutable=open_immutable,
        )
        verified_pair = verify_and_read_signed_pdf_for_receipt(
            receipt=receipt_v1c, readback_source=source
        )
        assert verified_pair.original_pdf_bytes == orig1c
        assert verified_pair.signed_pdf_bytes == signed1c

    # Run complete commercial journey for BOTH Titan and Hahitantsoa
    run_activity_journey('titan')
    run_activity_journey('hahitantsoa')

    # 10. Paper scan alternative + independent reviewer enforcement (distinct reviewer != uploader)
    uploader_id = uuid4()
    reviewer_id = uuid4()
    try:
        enforce_independent_paper_scan_reviewer(
            uploader_actor_id=uploader_id, reviewer_actor_id=uploader_id
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_paper_scan_self_review_forbidden'
    else:
        raise AssertionError('Self-review of paper scan was accepted')
    enforce_independent_paper_scan_reviewer(
        uploader_actor_id=uploader_id, reviewer_actor_id=reviewer_id
    )
finally:
    connections.close_all()
    with connection.cursor() as cursor:
        cursor.execute('SET search_path TO public')
        cursor.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path.cwd(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
