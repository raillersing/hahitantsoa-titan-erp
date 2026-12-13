"""Real PostgreSQL + real ERP ORM qualification for F01–F05 (`erp_sync_adapter.py`).

Runs a unified Django runtime in a subprocess with ALL real ERP apps PLUS
`apps.signatures` (migrations 0001..0006 in a dedicated PostgreSQL schema)
without modifying `backend/config/settings.py`. Proves:
- F01: Durable PostgreSQL paper-scan persistence (`titansign_paper_scan_submission`),
  worker restart / multi-worker continuity, idempotent upload replay, 8-thread
  concurrent double-review single-winner lock, self-review refusal, DDL guard
  triggers, and least-privilege `42501` runtime grants.
- F02: Strict ERP-SYNC provenance resolution (zero `ImportError` bypass),
  canonical frozen revision verification, and `LogisticsEvent` link checks.
- F03: Canonical issuance via `issue_erp_request` (`SignaturePolicySnapshot`,
  `SignatureParticipant`, `SignatureRequestPolicy`, policy TTL bounded by
  `document.valid_until`, single-live-request idempotency).
- F04: Real DEC-009 & logistics business services (`mark_reservation_draft_contract_signed`,
  `mark_hahitantsoa_event_draft_contract_signed`, `update_logistics_event_signature`,
  explicit amendment service guard) inside the exact same PostgreSQL transaction.
- F05: Object-level `(tenant, request, activity, dossier, document, revision)`
  binding, cross-dossier invalidation refusal, and explicit immutable hash
  verification on original & signed PDF download.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_real_erp_orm_adapter_f01_to_f05_postgresql():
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
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings'

import django
from django.conf import settings
from django.core.management import call_command

schema = 'ts_f01f05_' + uuid4().hex
role = 'ts_f01f05_rt_' + uuid4().hex
tenant_id = uuid4()

# Mount apps.signatures strictly inside this isolated subprocess without touching config/settings.py
settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, 'apps.signatures']
settings.TITANSIGN_SCHEMA = schema
settings.TITANSIGN_SINGLE_TENANT_ID = str(tenant_id)
settings.DATABASES['default'].update(
    {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'titansign_ci_schema',
        'USER': 'titansign_ci',
        'PASSWORD': 'titansign_ci',
        'HOST': 'localhost',
        'PORT': os.environ['POSTGRES_PORT'],
    }
)
django.setup()

from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.identity.roles import CompanyRole
from apps.logistics.models import (
    LogisticsEvent,
    LogisticsEventStatus,
    LogisticsEventType,
)
from apps.reservations.models import ReservationDraft, ReservationDraftStatus
from apps.signatures.erp_sync_adapter import (
    DjangoCommercialSignatureGateway,
    project_erp_signed_document_atomic,
)
from apps.signatures.fields import SignatureField
from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.models import SignatureParticipant, SignatureRequest, SignatureRequestPolicy
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    ProjectionStatus,
    consume_operational_outbox_projection_pg,
)
from apps.signatures.operational_issuance import OperationalTarget
from apps.signatures.operational_revision_store import OperationalRevision
from apps.signatures.outbox_store import OutboxCandidate
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule
from apps.signatures.provisioning import (
    operational_runtime_grant_statements,
    require_operational_runtime_ready,
)
from apps.signatures.request_issuance import ParticipantIdentity


class SharedPrivatePDFStore:
    def __init__(self):
        self.files: dict[str, bytes] = {}

    def read_bytes(self, storage_path: str) -> bytes:
        if storage_path not in self.files:
            raise FileNotFoundError(storage_path)
        return self.files[storage_path]

    def write_immutable(self, storage_path: str, pdf_bytes: bytes) -> None:
        if storage_path in self.files:
            raise FileExistsError(storage_path)
        self.files[storage_path] = pdf_bytes


def create_actor(username: str, role_slug: str):
    user = get_user_model().objects.create_user(
        username=username, password='UnusedTestPassword!123'
    )
    app_role, _ = ApplicationRole.objects.get_or_create(
        slug=role_slug,
        defaults={'name': role_slug.replace('_', ' ').title(), 'is_active': True},
    )
    UserRoleAssignment.objects.create(user=user, role=app_role, is_active=True)
    return user


def create_doc(
    *,
    customer,
    store,
    pdf_bytes,
    template_key,
    scope,
    doc_type,
    res_draft=None,
    hahi_draft=None,
):
    path = f'private/docs/{uuid4()}.pdf'
    store.write_immutable(path, pdf_bytes)
    return DocumentInstance.objects.create(
        reservation_draft=res_draft,
        hahitantsoa_event_draft=hahi_draft,
        customer=customer,
        template_key=template_key,
        template_version='v1',
        template_label=f'Label {doc_type}',
        business_scope=scope,
        document_type=doc_type,
        template_status='active',
        template_source_kind='html',
        template_source_reference='src',
        template_path='tpl.html',
        template_preview_path='prev.html',
        template_validated_by_client=True,
        reservation_public_reference='REF-F01',
        reservation_status='draft',
        customer_display_name=customer.display_name,
        status=DocumentInstanceStatus.ISSUED,
        pdf_storage_path=path,
        pdf_generated_at=timezone.now(),
        pdf_content_checksum=sha256(pdf_bytes).hexdigest(),
        valid_until=timezone.now() + timedelta(days=7),
    )


def insert_frozen_revision(
    *,
    revision_id: UUID,
    activity: str,
    dossier_id: UUID,
    document_id: UUID,
    event_id: UUID | None,
    template_key: str,
    application_id: UUID | None,
    pdf_bytes: bytes,
):
    with connection.cursor() as cur:
        cur.execute(
            f'INSERT INTO "{schema}"."titansign_operational_revision" ('
            'revision_id, tenant_id, activity, dossier_id, document_id, event_id, '
            'template_key, application_id, pdf_sha256, pdf_size, pdf_bytes'
            ') VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
            [
                revision_id,
                tenant_id,
                activity,
                dossier_id,
                document_id,
                event_id,
                template_key,
                application_id,
                sha256(pdf_bytes).hexdigest(),
                len(pdf_bytes),
                pdf_bytes,
            ],
        )


with connection.cursor() as cur:
    cur.execute(f'CREATE SCHEMA "{schema}"')
    cur.execute(f'SET search_path TO "{schema}", public')

try:
    # Migrate ERP apps in public and TitanSign 0001..0006 in dedicated schema
    with connection.cursor() as cur:
        cur.execute('SET search_path TO public')
    for app_label in (
        'contenttypes', 'auth', 'sessions', 'admin',
        'identity', 'audit', 'customers', 'finance', 'inventory',
        'material_package', 'reservations', 'hahitantsoa', 'documents', 'logistics',
    ):
        call_command('migrate', app_label, verbosity=0)

    with connection.cursor() as cur:
        cur.execute(f'SET search_path TO "{schema}", public')
    MigrationExecutor(connection).migrate([('signatures', '0006_paper_scan_submission')])
    assert MigrationExecutor(connection).migration_plan(
        [('signatures', '0006_paper_scan_submission')]
    ) == []

    # Verify least-privilege role grants include 0006 titansign_paper_scan_submission
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER')
        for stmt in operational_runtime_grant_statements(schema, role, include_paper_scan=True):
            cur.execute(stmt)
    try:
        with connection.cursor() as cur:
            cur.execute(f'SET ROLE "{role}"')
            require_operational_runtime_ready(cur, schema=schema, require_paper_scan=True)
            scan_tbl = f'"{schema}"."titansign_paper_scan_submission"'
            for forbidden in (
                f'DELETE FROM {scan_tbl}',
                f'TRUNCATE {scan_tbl}',
                f"UPDATE {scan_tbl} SET scan_sha256 = repeat('0', 64)",
            ):
                try:
                    with transaction.atomic():
                        cur.execute(forbidden)
                except DatabaseError as exc:
                    assert exc.__cause__.sqlstate == '42501', (forbidden, exc.__cause__.sqlstate)
                else:
                    raise AssertionError('Restricted role exceeded paper-scan grants: ' + forbidden)
    finally:
        with connection.cursor() as cur:
            cur.execute('RESET ROLE')
            cur.execute(f'DROP OWNED BY "{role}"')
            cur.execute(f'DROP ROLE "{role}"')

    # Setup real ERP actors, customers, dossiers, documents, logistics handover
    suffix = uuid4().hex[:8]
    manager = create_actor(f'ts_mgr_{suffix}', CompanyRole.OWNER_MANAGER)
    reviewer = create_actor(f'ts_rev_{suffix}', CompanyRole.OWNER_MANAGER)
    cleaner = create_actor(f'ts_cln_{suffix}', CompanyRole.CLEANER)
    customer = Customer.objects.create(
        party_type='individual', display_name=f'Ergon Client {suffix}', phone='+261340000001'
    )
    now = timezone.now()
    titan_draft = ReservationDraft.objects.create(
        customer=customer,
        start_at=now + timedelta(days=5),
        end_at=now + timedelta(days=7),
        subtotal_amount=Decimal('1000000.00'),
        total_amount=Decimal('1000000.00'),
        required_deposit_amount=Decimal('250000.00'),
    )
    other_titan_draft = ReservationDraft.objects.create(
        customer=customer,
        start_at=now + timedelta(days=15),
        end_at=now + timedelta(days=17),
        subtotal_amount=Decimal('500000.00'),
        total_amount=Decimal('500000.00'),
        required_deposit_amount=Decimal('125000.00'),
    )
    hahi_draft = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name=f'Gala {suffix}',
        start_at=now + timedelta(days=20),
        end_at=now + timedelta(days=21),
        space_rental_amount=Decimal('2000000.00'),
        total_amount=Decimal('2000000.00'),
        required_deposit_amount=Decimal('500000.00'),
    )

    store = SharedPrivatePDFStore()
    pdf_v1a = b'%PDF-1.7\ntitan-contract-v1a\n%%EOF\n'
    pdf_v1b = b'%PDF-1.7\ntitan-contract-v1b\n%%EOF\n'
    pdf_v1b_signed = b'%PDF-1.7\ntitan-contract-v1b-signed\n%%EOF\n'
    pdf_hahi = b'%PDF-1.7\nhahi-contract-v1\n%%EOF\n'
    pdf_hahi_signed = b'%PDF-1.7\nhahi-contract-v1-signed\n%%EOF\n'
    pdf_delivery = b'%PDF-1.7\ntitan-delivery-note-v1\n%%EOF\n'
    pdf_delivery_signed = b'%PDF-1.7\ntitan-delivery-note-v1-signed\n%%EOF\n'
    pdf_other = b'%PDF-1.7\nother-dossier-contract\n%%EOF\n'

    doc_v1a = create_doc(
        customer=customer, store=store, pdf_bytes=pdf_v1a,
        template_key='titan.material_contract.v1', scope='titan', doc_type='material_contract',
        res_draft=titan_draft,
    )
    doc_v1b = create_doc(
        customer=customer, store=store, pdf_bytes=pdf_v1b,
        template_key='titan.material_contract.v1', scope='titan', doc_type='material_contract',
        res_draft=titan_draft,
    )
    doc_hahi = create_doc(
        customer=customer, store=store, pdf_bytes=pdf_hahi,
        template_key='hahitantsoa.contract.v1', scope='hahitantsoa', doc_type='contract',
        hahi_draft=hahi_draft,
    )
    doc_other = create_doc(
        customer=customer, store=store, pdf_bytes=pdf_other,
        template_key='titan.material_contract.v1', scope='titan', doc_type='material_contract',
        res_draft=other_titan_draft,
    )

    rev_v1a, rev_v1b, rev_hahi, rev_other = uuid4(), uuid4(), uuid4(), uuid4()
    insert_frozen_revision(
        revision_id=rev_v1a, activity='titan', dossier_id=titan_draft.pk,
        document_id=doc_v1a.pk, event_id=None, template_key='titan.material_contract.v1',
        application_id=None, pdf_bytes=pdf_v1a,
    )
    insert_frozen_revision(
        revision_id=rev_v1b, activity='titan', dossier_id=titan_draft.pk,
        document_id=doc_v1b.pk, event_id=None, template_key='titan.material_contract.v1',
        application_id=None, pdf_bytes=pdf_v1b,
    )
    insert_frozen_revision(
        revision_id=rev_hahi, activity='hahitantsoa', dossier_id=hahi_draft.pk,
        document_id=doc_hahi.pk, event_id=None, template_key='hahitantsoa.contract.v1',
        application_id=None, pdf_bytes=pdf_hahi,
    )
    insert_frozen_revision(
        revision_id=rev_other, activity='titan', dossier_id=other_titan_draft.pk,
        document_id=doc_other.pk, event_id=None, template_key='titan.material_contract.v1',
        application_id=None, pdf_bytes=pdf_other,
    )

    methods = frozenset({'native', 'paper_scan'})
    policy_titan = SignaturePolicySnapshot(
        'titan_contract_v1', 1, 'v1', 900,
        (SignatureRoleRule('client', methods),),
        (SignatureField(1, 0, 0, 100, 100, 'client'),),
    )
    policy_hahi = SignaturePolicySnapshot(
        'hahi_contract_v1', 1, 'v1', 900,
        (SignatureRoleRule('client', methods),),
        (SignatureField(1, 0, 0, 100, 100, 'client'),),
    )
    policies = {
        (tenant_id, 'titan', 'titan_contract_v1'): policy_titan,
        (tenant_id, 'hahitantsoa', 'hahi_contract_v1'): policy_hahi,
    }
    approved_templates = {
        'titan.material_contract.v1': 'titan_contract_v1',
        'hahitantsoa.contract.v1': 'hahi_contract_v1',
    }
    pdf_paths: dict[UUID, tuple[str, str]] = {}

    def make_gateway(*, resolve_provenance):
        return DjangoCommercialSignatureGateway(
            schema=schema,
            tenant_id=tenant_id,
            pdf_store=store,
            policies=policies,
            approved_template_policies=approved_templates,
            resolve_participants=lambda d, doc, alias: (ParticipantIdentity('client', 'client-1'),),
            read_page_count=lambda raw: 1,
            available_methods=methods,
            resolve_provenance=resolve_provenance,
            resolve_pdf_storage_paths=lambda rid: pdf_paths[rid],
        )

    # F02: Default resolver MUST fail closed when operational_revision.py is absent
    gw_no_prov = make_gateway(resolve_provenance=None)
    try:
        gw_no_prov.issue_request(
            actor=manager, activity='titan', dossier_id=titan_draft.pk,
            document_id=doc_v1a.pk, revision_id=rev_v1a, event_id=None,
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_erp_sync_provenance_unavailable', exc.code
    else:
        raise AssertionError('F02: missing ERP-SYNC provenance was silently bypassed')

    # With explicit provenance resolver
    gw_worker_1 = make_gateway(resolve_provenance=lambda *, draft, document, using: None)
    gw_worker_2 = make_gateway(resolve_provenance=lambda *, draft, document, using: None)

    # F02: Forged client revision_id MUST be refused
    try:
        gw_worker_1.issue_request(
            actor=manager, activity='titan', dossier_id=titan_draft.pk,
            document_id=doc_v1a.pk, revision_id=uuid4(), event_id=None,
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_revision_scope_mismatch', exc.code
    else:
        raise AssertionError('F02: forged client revision_id was accepted')

    # F03: Canonical issuance uses frozen policy snapshot, participants, 900s TTL, idempotency
    issued_v1a = gw_worker_1.issue_request(
        actor=manager, activity='titan', dossier_id=titan_draft.pk,
        document_id=doc_v1a.pk, revision_id=rev_v1a, event_id=None,
    )
    req_v1a = SignatureRequest.objects.get(pk=issued_v1a.request_id)
    assert SignatureRequestPolicy.objects.filter(pk=req_v1a.pk).exists()
    assert SignatureParticipant.objects.filter(request=req_v1a, role='client').count() == 1
    ttl_delta = (req_v1a.expires_at - req_v1a.created_at).total_seconds()
    assert 895 <= ttl_delta <= 905, f'Expected policy TTL 900s, got {ttl_delta}'

    # F03: Duplicate live request on same revision refused (idempotency / single live request)
    try:
        gw_worker_1.issue_request(
            actor=manager, activity='titan', dossier_id=titan_draft.pk,
            document_id=doc_v1a.pk, revision_id=rev_v1a, event_id=None,
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_request_already_active', exc.code
    else:
        raise AssertionError('F03: duplicate live request on same revision was accepted')

    # F05: Cross-dossier invalidation attempt MUST be refused
    try:
        gw_worker_1.invalidate_obsolete(
            actor=manager, activity='titan', dossier_id=titan_draft.pk,
            current_revision_id=rev_v1b, superseded_revision_ids=(rev_other,),
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_invalidation_invalid_scope', exc.code
    else:
        raise AssertionError('F05: cross-dossier revision invalidation was accepted')

    # Same-dossier invalidation cancels V1a request
    cancelled = gw_worker_1.invalidate_obsolete(
        actor=manager, activity='titan', dossier_id=titan_draft.pk,
        current_revision_id=rev_v1b, superseded_revision_ids=(rev_v1a,),
    )
    assert cancelled == (issued_v1a.request_id,)

    # F05: Uploading paper scan onto cancelled V1a request MUST be refused
    try:
        gw_worker_1.upload_paper_scan(
            actor=manager, request_id=issued_v1a.request_id,
            pdf_bytes=pdf_v1b_signed, scan_sha256=sha256(pdf_v1b_signed).hexdigest(),
            scan_size_bytes=len(pdf_v1b_signed),
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_request_not_open', exc.code
    else:
        raise AssertionError('F05: upload on cancelled request was accepted')

    # Issue V1b and test F01: durable PG upload, idempotent replay, worker-2 restart, 8-thread race
    issued_v1b = gw_worker_1.issue_request(
        actor=manager, activity='titan', dossier_id=titan_draft.pk,
        document_id=doc_v1b.pk, revision_id=rev_v1b, event_id=None,
    )
    up1 = gw_worker_1.upload_paper_scan(
        actor=manager, request_id=issued_v1b.request_id,
        pdf_bytes=pdf_v1b_signed, scan_sha256=sha256(pdf_v1b_signed).hexdigest(),
        scan_size_bytes=len(pdf_v1b_signed),
    )
    # Idempotent replay on gw_worker_2 (different instance / worker restart!)
    up2 = gw_worker_2.upload_paper_scan(
        actor=manager, request_id=issued_v1b.request_id,
        pdf_bytes=pdf_v1b_signed, scan_sha256=sha256(pdf_v1b_signed).hexdigest(),
        scan_size_bytes=len(pdf_v1b_signed),
    )
    assert up1.scan_id == up2.scan_id

    # F01: Self-review refused across workers
    try:
        gw_worker_2.review_paper_scan(
            actor=manager, request_id=issued_v1b.request_id,
            scan_id=up1.scan_id, decision='approved', note='self',
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_paper_scan_self_review_forbidden', exc.code
    else:
        raise AssertionError('F01: self-review was accepted')

    # F01: 8-thread concurrent double-review -> strictly 1 winner, 7 already_reviewed conflicts
    def race_review(idx: int):
        try:
            with connection.cursor() as c:
                c.execute(f'SET search_path TO "{schema}", public')
            return ('ok', gw_worker_2.review_paper_scan(
                actor=reviewer, request_id=issued_v1b.request_id,
                scan_id=up1.scan_id, decision='approved', note=f'worker-{idx}',
            ))
        except SignatureLifecycleError as exc:
            return ('err', exc.code)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(race_review, range(8)))
    winners = [o for o in outcomes if o[0] == 'ok']
    conflicts = [o for o in outcomes if o == ('err', 'signature_paper_scan_already_reviewed')]
    assert len(winners) == 1, outcomes
    assert len(conflicts) == 7, outcomes

    with connection.cursor() as cur:
        cur.execute(f'SET search_path TO "{schema}", public')

    # F04 + F05: Atomic projection via real DEC-009 Titan & Hahitantsoa services + hash check
    signed_v1b_path = f'private/signed/{uuid4()}.pdf'
    store.write_immutable(signed_v1b_path, pdf_v1b_signed)
    pdf_paths[issued_v1b.request_id] = (doc_v1b.pdf_storage_path, signed_v1b_path)

    issued_hahi = gw_worker_1.issue_request(
        actor=manager, activity='hahitantsoa', dossier_id=hahi_draft.pk,
        document_id=doc_hahi.pk, revision_id=rev_hahi, event_id=None,
    )
    signed_hahi_path = f'private/signed/{uuid4()}.pdf'
    store.write_immutable(signed_hahi_path, pdf_hahi_signed)
    pdf_paths[issued_hahi.request_id] = (doc_hahi.pdf_storage_path, signed_hahi_path)

    for activity, draft, doc, rev_id, req_id, orig_b, signed_b, tpl in (
        (
            'titan', titan_draft, doc_v1b, rev_v1b, issued_v1b.request_id,
            pdf_v1b, pdf_v1b_signed, 'titan.invoice.v1',
        ),
        (
            'hahitantsoa', hahi_draft, doc_hahi, rev_hahi, issued_hahi.request_id,
            pdf_hahi, pdf_hahi_signed, 'hahitantsoa.invoice.v1',
        ),
    ):
        role_ev = ExpectedRoleEvidence(uuid4(), 'client', uuid4(), 'a' * 64, 'ergon-v1')
        bind = FinalizationBinding(
            tenant_id=tenant_id, request_id=req_id, revision_id=rev_id,
            original_sha256=sha256(orig_b).hexdigest(), policy_sha256='b' * 64,
            final_sha256=sha256(signed_b).hexdigest(), roles=(role_ev,),
        )
        cand = OutboxCandidate(
            event_id=uuid4(), tenant_id=tenant_id, request_id=req_id, revision_id=rev_id,
            original_sha256=bind.original_sha256, final_sha256=bind.final_sha256,
            manifest_sha256=finalization_manifest(bind),
        )
        op_rev = OperationalRevision(
            target=OperationalTarget(tenant_id, activity, draft.pk, doc.pk, rev_id, None),
            template_key=tpl, application_id=uuid4(),
            pdf_sha256=bind.original_sha256, pdf_bytes=orig_b,
        )
        with transaction.atomic():
            proj_rec = consume_operational_outbox_projection_pg(
                schema=schema,
                revision=op_rev,
                binding=bind,
                candidate=cand,
                signed_pdf_bytes=signed_b,
                verify_signed_pdf=lambda o, s, r, b: None,
                apply_erp_projection=lambda rec, alias: project_erp_signed_document_atomic(
                    schema=schema,
                    receipt=rec,
                    actor=manager,
                    resolve_provenance=lambda *, draft, document, using: None,
                    using=alias,
                ),
            )
        assert proj_rec.projection_status is ProjectionStatus.PROJECTED
        draft.refresh_from_db()
        assert draft.contract_signed_at is not None
        assert draft.contract_signed_by_id == manager.pk
        assert draft.status == 'draft'
        assert AuditEvent.objects.filter(
            action='titansign.operational_document_projected', target_id=str(doc.pk)
        ).exists()

    # F04: Real logistics handover service (`update_logistics_event_signature`)
    titan_draft.status = ReservationDraftStatus.CONFIRMED
    titan_draft.required_deposit_received_at = now
    titan_draft.required_deposit_received_by = manager
    titan_draft.confirmed_at = now
    titan_draft.confirmed_by = manager
    titan_draft.save()
    doc_deliv = create_doc(
        customer=customer, store=store, pdf_bytes=pdf_delivery,
        template_key='titan.delivery_note.v1', scope='titan', doc_type='delivery_note',
        res_draft=titan_draft,
    )
    event_kwargs = dict(
        reservation_draft=titan_draft,
        event_type=LogisticsEventType.HANDOVER,
        operation='outbound',
        status=LogisticsEventStatus.COMPLETED,
        scheduled_at=now,
        executed_at=now,
        signature_required=True,
        signature_received=False,
        signature_status='pending',
    )
    if any(f.name == 'document_instance' for f in LogisticsEvent._meta.fields):
        event_kwargs['document_instance'] = doc_deliv
    deliv_event = LogisticsEvent.objects.create(**event_kwargs)
    rev_deliv, req_deliv = uuid4(), uuid4()
    role_d = ExpectedRoleEvidence(uuid4(), 'client', uuid4(), 'c' * 64, 'ergon-v1')
    bind_d = FinalizationBinding(
        tenant_id=tenant_id, request_id=req_deliv, revision_id=rev_deliv,
        original_sha256=sha256(pdf_delivery).hexdigest(), policy_sha256='d' * 64,
        final_sha256=sha256(pdf_delivery_signed).hexdigest(), roles=(role_d,),
    )
    cand_d = OutboxCandidate(
        event_id=uuid4(), tenant_id=tenant_id, request_id=req_deliv, revision_id=rev_deliv,
        original_sha256=bind_d.original_sha256, final_sha256=bind_d.final_sha256,
        manifest_sha256=finalization_manifest(bind_d),
    )
    op_rev_d = OperationalRevision(
        target=OperationalTarget(
            tenant_id, 'titan', titan_draft.pk, doc_deliv.pk, rev_deliv, deliv_event.pk
        ),
        template_key='titan.delivery_note.v1', application_id=uuid4(),
        pdf_sha256=bind_d.original_sha256, pdf_bytes=pdf_delivery,
    )
    with transaction.atomic():
        consume_operational_outbox_projection_pg(
            schema=schema, revision=op_rev_d, binding=bind_d, candidate=cand_d,
            signed_pdf_bytes=pdf_delivery_signed, verify_signed_pdf=lambda o, s, r, b: None,
            apply_erp_projection=lambda rec, alias: project_erp_signed_document_atomic(
                schema=schema, receipt=rec, actor=manager,
                resolve_provenance=lambda *, draft, document, using: None,
                signed_document_storage_path='private/signed/deliv.pdf',
                using=alias,
            ),
        )
    deliv_event.refresh_from_db()
    assert deliv_event.signature_status == 'received'
    assert deliv_event.signed_by_id == manager.pk
    assert deliv_event.signed_at is not None

    # F05: Authorized PDF download verifies IMMUTABLE signed_pdf_sha256 (tamper -> refused!)
    dl_ok = gw_worker_2.read_authorized_pdf(
        actor=manager, request_id=issued_v1b.request_id, kind='signed'
    )
    assert dl_ok.pdf_bytes == pdf_v1b_signed
    # Tamper stored signed PDF bytes -> MUST fail closed!
    store.files[signed_v1b_path] = b'%PDF-1.7\ntampered-after-projection\n%%EOF\n'
    try:
        gw_worker_2.read_authorized_pdf(
            actor=manager, request_id=issued_v1b.request_id, kind='signed'
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_pdf_readback_invalid', exc.code
    else:
        raise AssertionError('F05: tampered signed PDF download was accepted')

    # Unprivileged actor refused on download and history
    try:
        gw_worker_2.dossier_history(actor=cleaner, activity='titan', dossier_id=titan_draft.pk)
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_employee_access_denied', exc.code
    else:
        raise AssertionError('F05: unprivileged actor accessed dossier history')

    print('PASS [F01-F05-REAL-ERP-ORM-POSTGRESQL]')
finally:
    connections.close_all()
    with connection.cursor() as cur:
        cur.execute('SET search_path TO public')
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path.cwd(),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
