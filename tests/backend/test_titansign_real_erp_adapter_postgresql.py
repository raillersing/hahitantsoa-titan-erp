"""Real PostgreSQL + real ERP ORM qualification for F01–F05 and R01–R03 (`erp_sync_adapter.py`).

Runs a unified Django runtime in a subprocess with ALL real ERP apps PLUS
`apps.signatures` (migrations 0001..0006 in a dedicated PostgreSQL schema)
without modifying `backend/config/settings.py`. Proves:
- F01 / R01: Durable PostgreSQL paper-scan persistence, worker restart,
  storage<->PostgreSQL crash recovery (both outage rollback and safe
  content-addressed retry), 8-thread concurrent single-winner review driving
  the FULL `review_paper_scan` -> `FinalizationBinding` ->
  `titansign_finalization_outbox` -> `consume_operational_outbox_projection_pg`
  -> real DEC-009 service (`projection_status == "projected"`), explicit
  rejection keeping `unprojected`, and fail-closed amendment wiring.
- F02 / R02: Strict ERP-SYNC provenance (zero `ImportError` bypass, refusal of
  `receipt.application_id is None` when an effective application exists,
  provenance re-check on upload & review), document-family scoped invalidation
  (contract invalidation never cancels delivery notes), fresh DB-persisted
  RBAC (deactivated user blocked with stale User object; storekeeper restricted
  to logistics documents, refused on commercial contracts).
- F03: Canonical issuance via `issue_erp_request` (`SignaturePolicySnapshot`,
  `SignatureParticipant`, `SignatureRequestPolicy`, policy TTL, single-live lock).
- F04: Real DEC-009 Titan & Hahitantsoa + real `update_logistics_event_signature`.
- F05 / R03: Real non-noop `verify_signed_pdf_strict_bytes` (zero `lambda` noop,
  zero `provenance=None` bypasses), refusal of corrupted/unsigned PDFs, and
  tampered signed-PDF readback refusal.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_real_erp_orm_adapter_f01_to_f05_and_r01_to_r03_postgresql():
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

schema = 'ts_r01r03_' + uuid4().hex
role = 'ts_r01r03_rt_' + uuid4().hex
tenant_id = uuid4()

# Mount apps.signatures strictly inside this isolated subprocess without touching config/settings.py
if not any(
    a == 'apps.signatures' or a.startswith('apps.signatures.')
    for a in settings.INSTALLED_APPS
):
    settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, 'apps.signatures']
settings.TITANSIGN_SCHEMA = schema
settings.TITANSIGN_SINGLE_TENANT_ID = str(tenant_id)
settings.PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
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
    verify_signed_pdf_strict_bytes,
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


def make_valid_pdf(label: str) -> bytes:
    '''Build a syntactically valid 1-page PDF 1.7 parseable by pypdf and strict verifier.'''
    stream = f'BT /F1 12 Tf 72 720 Td ({label}) Tj ET\n'.encode('ascii')
    objs = [
        b'1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n',
        b'2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n',
        (
            b'3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] '
            b'/Contents 4 0 R >>\nendobj\n'
        ),
        (
            f'4 0 obj\n<< /Length {len(stream)} >>\nstream\n'.encode('ascii')
            + stream
            + b'endstream\nendobj\n'
        ),
    ]
    out = bytearray(b'%PDF-1.7\n')
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode('ascii'))
    for off in offsets[1:]:
        out.extend(f'{off:010d} 00000 n \n'.encode('ascii'))
    out.extend(
        f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode(
            'ascii'
        )
    )
    return bytes(out)


class SharedPrivatePDFStore:
    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.fail_next_write: bool = False

    def read_bytes(self, storage_path: str) -> bytes:
        if storage_path not in self.files:
            raise FileNotFoundError(storage_path)
        return self.files[storage_path]

    def write_immutable(self, storage_path: str, pdf_bytes: bytes) -> None:
        if self.fail_next_write:
            self.fail_next_write = False
            raise OSError('simulated storage outage')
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
        reservation_public_reference='REF-R01',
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

try:
    # Single-pass ERP baseline migration into public (avoids 14x graph rebuild & post_migrate).
    # synchronous_commit=off applies ONLY to ERP fixture bootstrap, then is restored to ON
    # before TitanSign migrations 0001..0006 and all durability/concurrency assertions.
    with connection.cursor() as cur:
        cur.execute('SET search_path TO public')
        cur.execute('SET synchronous_commit = off')
    erp_executor = MigrationExecutor(connection)
    erp_targets = [
        node for node in erp_executor.loader.graph.leaf_nodes()
        if node[0] != 'signatures'
    ]
    if erp_executor.migration_plan(erp_targets):
        erp_executor.migrate(erp_targets)

    # Restore full PostgreSQL commit durability before TitanSign 0001..0006 and all tests.
    # Isolate search_path strictly to "{schema}" during signatures migration so
    # "{schema}"."django_migrations" never collides with public.django_migrations on shared DBs.
    with connection.cursor() as cur:
        cur.execute('SET synchronous_commit = on')
        cur.execute(f'SET search_path TO "{schema}"')
    MigrationExecutor(connection).migrate([('signatures', '0006_paper_scan_submission')])
    assert MigrationExecutor(connection).migration_plan(
        [('signatures', '0006_paper_scan_submission')]
    ) == []
    with connection.cursor() as cur:
        cur.execute(f'SET search_path TO "{schema}", public')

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

    # Setup real ERP actors, customers, dossiers, documents
    suffix = uuid4().hex[:8]
    manager = create_actor(f'ts_mgr_{suffix}', CompanyRole.OWNER_MANAGER)
    reviewer = create_actor(f'ts_rev_{suffix}', CompanyRole.OWNER_MANAGER)
    storekeeper = create_actor(f'ts_stk_{suffix}', CompanyRole.STOREKEEPER)
    cleaner = create_actor(f'ts_cln_{suffix}', CompanyRole.CLEANER)
    demoted_mgr = create_actor(f'ts_dem_{suffix}', CompanyRole.OWNER_MANAGER)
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
    pdf_v1a = make_valid_pdf('titan-contract-v1a')
    pdf_v1b = make_valid_pdf('titan-contract-v1b')
    pdf_v1b_signed = make_valid_pdf('titan-contract-v1b-signed-scan')
    pdf_v1b_rejected = make_valid_pdf('titan-contract-v1b-rejected-scan')
    pdf_hahi = make_valid_pdf('hahi-contract-v1')
    pdf_hahi_signed = make_valid_pdf('hahi-contract-v1-signed-scan')
    pdf_delivery = make_valid_pdf('titan-delivery-note-v1')
    pdf_delivery_signed = make_valid_pdf('titan-delivery-note-v1-signed')
    pdf_amend = make_valid_pdf('titan-amendment-v2')
    pdf_amend_signed = make_valid_pdf('titan-amendment-v2-signed')
    pdf_other = make_valid_pdf('other-dossier-contract')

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

    # Real provenance ledger (R03: non-None effective application IDs for operational/amendment)
    effective_apps: dict[UUID, UUID | None] = {
        titan_draft.pk: None,
        other_titan_draft.pk: None,
        hahi_draft.pk: None,
    }
    PROVENANCE_TEMPLATES = frozenset({
        'titan.delivery_note.v1',
        'hahitantsoa.delivery_note.v1',
        'shared.return_note.v1',
        'titan.material_amendment.v1',
        'hahitantsoa.contract_amendment.v1',
    })

    def resolve_real_provenance(*, draft, document, using):
        if document.template_key in PROVENANCE_TEMPLATES:
            return effective_apps.get(draft.pk)
        return None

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
    policy_deliv = SignaturePolicySnapshot(
        'titan_delivery_v1', 1, 'v1', 900,
        (SignatureRoleRule('client', methods),),
        (SignatureField(1, 0, 0, 100, 100, 'client'),),
    )
    policy_amend = SignaturePolicySnapshot(
        'titan_amendment_v1', 1, 'v1', 900,
        (SignatureRoleRule('client', methods),),
        (SignatureField(1, 0, 0, 100, 100, 'client'),),
    )
    policies = {
        (tenant_id, 'titan', 'titan_contract_v1'): policy_titan,
        (tenant_id, 'hahitantsoa', 'hahi_contract_v1'): policy_hahi,
        (tenant_id, 'titan', 'titan_delivery_v1'): policy_deliv,
        (tenant_id, 'titan', 'titan_amendment_v1'): policy_amend,
    }
    approved_templates = {
        'titan.material_contract.v1': 'titan_contract_v1',
        'hahitantsoa.contract.v1': 'hahi_contract_v1',
        'titan.delivery_note.v1': 'titan_delivery_v1',
        'titan.material_amendment.v1': 'titan_amendment_v1',
    }
    pdf_paths: dict[UUID, tuple[str, str]] = {}

    def make_gateway(*, resolve_provenance, auto_project=True):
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
            auto_project_approved_scan=auto_project,
        )

    # F02: Default resolver MUST fail closed when operational_revision.py is absent
    from unittest.mock import patch
    from apps.signatures import erp_sync_adapter as _esa

    gw_no_prov = make_gateway(resolve_provenance=None)
    with patch.object(_esa, 'import_module', side_effect=ImportError('simulated_missing')):
        try:
            gw_no_prov.issue_request(
                actor=manager, activity='titan', dossier_id=titan_draft.pk,
                document_id=doc_v1a.pk, revision_id=rev_v1a, event_id=None,
            )
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_erp_sync_provenance_unavailable', exc.code
        else:
            raise AssertionError('F02: missing ERP-SYNC provenance was silently bypassed')

    gw_worker_1 = make_gateway(resolve_provenance=resolve_real_provenance)
    gw_worker_2 = make_gateway(resolve_provenance=resolve_real_provenance)

    # R02: Storekeeper (logistics-only) MUST be refused on commercial contract issuance
    try:
        gw_worker_1.issue_request(
            actor=storekeeper, activity='titan', dossier_id=titan_draft.pk,
            document_id=doc_v1a.pk, revision_id=rev_v1a, event_id=None,
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_employee_access_denied', exc.code
    else:
        raise AssertionError('R02: logistics-only storekeeper issued commercial contract')

    # R02: Deactivated manager holding stale in-memory User(is_active=True) MUST be refused
    get_user_model().objects.filter(pk=demoted_mgr.pk).update(is_active=False)
    assert demoted_mgr.is_active is True  # stale in-memory flag!
    try:
        gw_worker_1.issue_request(
            actor=demoted_mgr, activity='titan', dossier_id=titan_draft.pk,
            document_id=doc_v1a.pk, revision_id=rev_v1a, event_id=None,
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_employee_access_denied', exc.code
    else:
        raise AssertionError('R02: deactivated user with stale User object was accepted')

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

    # F03: Duplicate live request on same revision refused
    try:
        gw_worker_1.issue_request(
            actor=manager, activity='titan', dossier_id=titan_draft.pk,
            document_id=doc_v1a.pk, revision_id=rev_v1a, event_id=None,
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_request_already_active', exc.code
    else:
        raise AssertionError('F03: duplicate live request on same revision was accepted')

    # F05 / R02: Cross-dossier & self-current invalidation attempts MUST be refused
    for bad_superseded in ((rev_other,), (rev_v1b,)):
        try:
            gw_worker_1.invalidate_obsolete(
                actor=manager, activity='titan', dossier_id=titan_draft.pk,
                current_revision_id=rev_v1b, superseded_revision_ids=bad_superseded,
            )
        except SignatureLifecycleError as exc:
            assert exc.code == 'signature_invalidation_invalid_scope', exc.code
        else:
            raise AssertionError(f'R02: invalid invalidation scope accepted: {bad_superseded}')

    # R02: Same-dossier same-family invalidation (auto-derived from current_revision_id) cancels V1a
    cancelled = gw_worker_1.invalidate_obsolete(
        actor=manager, activity='titan', dossier_id=titan_draft.pk,
        current_revision_id=rev_v1b, superseded_revision_ids=(),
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

    # Issue V1b
    issued_v1b = gw_worker_1.issue_request(
        actor=manager, activity='titan', dossier_id=titan_draft.pk,
        document_id=doc_v1b.pk, revision_id=rev_v1b, event_id=None,
    )

    # R02: Uploading unsigned original PDF as signed scan MUST be refused
    try:
        gw_worker_1.upload_paper_scan(
            actor=manager, request_id=issued_v1b.request_id,
            pdf_bytes=pdf_v1b, scan_sha256=sha256(pdf_v1b).hexdigest(),
            scan_size_bytes=len(pdf_v1b),
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_pdf_readback_invalid', exc.code
    else:
        raise AssertionError('R02: unsigned original PDF was accepted as signed paper scan')

    # R01/R03 Interruption A: Storage outage during upload_paper_scan MUST roll back PostgreSQL
    store.fail_next_write = True
    try:
        gw_worker_1.upload_paper_scan(
            actor=manager, request_id=issued_v1b.request_id,
            pdf_bytes=pdf_v1b_signed, scan_sha256=sha256(pdf_v1b_signed).hexdigest(),
            scan_size_bytes=len(pdf_v1b_signed),
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_pdf_storage_unavailable', exc.code
    else:
        raise AssertionError('R01: storage outage did not fail closed')
    with connection.cursor() as cur:
        cur.execute(
            f'SELECT COUNT(*) FROM "{schema}"."titansign_paper_scan_submission" '
            'WHERE request_id = %s',
            [issued_v1b.request_id],
        )
        assert cur.fetchone()[0] == 0, 'Storage outage left phantom PG paper-scan row'

    # R01/R03 Interruption B: Blob persisted in private storage BEFORE PG rollback -> safe retry!
    scan_v1b_sha = sha256(pdf_v1b_signed).hexdigest()
    prewritten_path = (
        f'titansign/paper_scans/{tenant_id}/{issued_v1b.request_id}/{scan_v1b_sha}.pdf'
    )
    store.write_immutable(prewritten_path, pdf_v1b_signed)
    up1 = gw_worker_1.upload_paper_scan(
        actor=manager, request_id=issued_v1b.request_id,
        pdf_bytes=pdf_v1b_signed, scan_sha256=scan_v1b_sha,
        scan_size_bytes=len(pdf_v1b_signed),
    )
    # Idempotent replay on gw_worker_2 (different worker instance / restart)
    up2 = gw_worker_2.upload_paper_scan(
        actor=manager, request_id=issued_v1b.request_id,
        pdf_bytes=pdf_v1b_signed, scan_sha256=scan_v1b_sha,
        scan_size_bytes=len(pdf_v1b_signed),
    )
    assert up1.scan_id == up2.scan_id
    pdf_paths[issued_v1b.request_id] = (doc_v1b.pdf_storage_path, prewritten_path)

    # Interruption B-tamper: corrupted orphan blob at content-addressed path MUST be refused
    rej_sha = sha256(pdf_v1b_rejected).hexdigest()
    bad_orphan = f'titansign/paper_scans/{tenant_id}/{issued_v1b.request_id}/{rej_sha}.pdf'
    store.write_immutable(bad_orphan, make_valid_pdf('tampered-orphan-blob'))
    try:
        gw_worker_1.upload_paper_scan(
            actor=manager, request_id=issued_v1b.request_id,
            pdf_bytes=pdf_v1b_rejected, scan_sha256=rej_sha,
            scan_size_bytes=len(pdf_v1b_rejected),
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_pdf_readback_invalid', exc.code
    else:
        raise AssertionError('R01: corrupted orphan storage blob was accepted on retry')
    del store.files[bad_orphan]

    # Explicit rejection path: upload a second scan and reject it -> stays unprojected & open
    up_rej = gw_worker_1.upload_paper_scan(
        actor=manager, request_id=issued_v1b.request_id,
        pdf_bytes=pdf_v1b_rejected, scan_sha256=rej_sha,
        scan_size_bytes=len(pdf_v1b_rejected),
    )
    rev_rej = gw_worker_2.review_paper_scan(
        actor=reviewer, request_id=issued_v1b.request_id,
        scan_id=up_rej.scan_id, decision='rejected', note='Illegible stamp',
    )
    assert rev_rej.decision == 'rejected'
    assert rev_rej.projection_status == 'unprojected'
    titan_draft.refresh_from_db()
    assert titan_draft.contract_signed_at is None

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

    # F01 + R01: 8-thread concurrent approval -> 1 winner drives FULL finalization -> outbox ->
    # projection receipt -> REAL DEC-009 `mark_reservation_draft_contract_signed` ("projected")!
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
    assert winners[0][1].projection_status == 'projected', winners[0][1]

    with connection.cursor() as cur:
        cur.execute(f'SET search_path TO "{schema}", public')

    # Verify R01 full pipeline persisted cleanly on PostgreSQL + real ERP ORM!
    req_v1b_after = SignatureRequest.objects.get(pk=issued_v1b.request_id)
    assert req_v1b_after.state == 'completed', req_v1b_after.state
    with connection.cursor() as cur:
        cur.execute(
            f'SELECT state, attempts, delivered_at IS NOT NULL '
            f'FROM "{schema}"."titansign_finalization_outbox" WHERE request_id = %s',
            [issued_v1b.request_id],
        )
        assert cur.fetchone() == ('delivered', 1, True)
        cur.execute(
            f'SELECT template_key, projection_status '
            f'FROM "{schema}"."titansign_operational_projection_receipt" WHERE request_id = %s',
            [issued_v1b.request_id],
        )
        assert cur.fetchone() == ('titan.material_contract.v1', 'projected')
    titan_draft.refresh_from_db()
    assert titan_draft.contract_signed_at is not None
    assert titan_draft.contract_signed_by_id == reviewer.pk
    assert titan_draft.status == 'draft'
    assert AuditEvent.objects.filter(
        action='titansign.operational_document_projected', target_id=str(doc_v1b.pk)
    ).exists()

    # R01 Hahitantsoa: FULL paper-scan review -> outbox -> REAL Hahitantsoa DEC-009 service
    issued_hahi = gw_worker_1.issue_request(
        actor=manager, activity='hahitantsoa', dossier_id=hahi_draft.pk,
        document_id=doc_hahi.pk, revision_id=rev_hahi, event_id=None,
    )
    hahi_scan_sha = sha256(pdf_hahi_signed).hexdigest()
    up_hahi = gw_worker_1.upload_paper_scan(
        actor=manager, request_id=issued_hahi.request_id,
        pdf_bytes=pdf_hahi_signed, scan_sha256=hahi_scan_sha,
        scan_size_bytes=len(pdf_hahi_signed),
    )
    pdf_paths[issued_hahi.request_id] = (
        doc_hahi.pdf_storage_path,
        f'titansign/paper_scans/{tenant_id}/{issued_hahi.request_id}/{hahi_scan_sha}.pdf',
    )
    rev_hahi_res = gw_worker_2.review_paper_scan(
        actor=reviewer, request_id=issued_hahi.request_id,
        scan_id=up_hahi.scan_id, decision='approved', note='Verified Hahitantsoa contract',
    )
    assert rev_hahi_res.projection_status == 'projected'
    hahi_draft.refresh_from_db()
    assert hahi_draft.contract_signed_at is not None
    assert hahi_draft.contract_signed_by_id == reviewer.pk
    assert hahi_draft.status == 'draft'

    # Confirm Titan draft and set REAL ERP-SYNC ContractRevisionApplication provenance!
    from apps.documents.models import ContractRevisionApplication, ContractRevisionProposal

    prop_v1 = ContractRevisionProposal.objects.create(
        reservation_draft=titan_draft,
        revision_number=1,
        predecessor=None,
        canonical_content=b'{"revision":1}',
        content_sha256=sha256(b'{"revision":1}').hexdigest(),
        created_by=manager,
    )
    app_v1 = ContractRevisionApplication.objects.create(
        reservation_draft=titan_draft,
        proposal=prop_v1,
        predecessor_application=None,
        revision_number=1,
        operation_id=uuid4(),
        provider='titansign',
        proof_id=str(issued_v1b.request_id),
        signed_pdf_sha256=sha256(pdf_v1b_signed).hexdigest(),
        applied_by=reviewer,
    )
    app_v1_id = app_v1.pk
    effective_apps[titan_draft.pk] = app_v1_id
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
    if hasattr(doc_deliv, 'effective_contract_application'):
        doc_deliv.effective_contract_application = app_v1
        doc_deliv.save(update_fields=['effective_contract_application'])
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
    rev_deliv = uuid4()
    insert_frozen_revision(
        revision_id=rev_deliv, activity='titan', dossier_id=titan_draft.pk,
        document_id=doc_deliv.pk, event_id=deliv_event.pk, template_key='titan.delivery_note.v1',
        application_id=app_v1_id, pdf_bytes=pdf_delivery,
    )

    # R02: Storekeeper IS allowed to issue a delivery_note handover!
    issued_deliv = gw_worker_1.issue_request(
        actor=storekeeper, activity='titan', dossier_id=titan_draft.pk,
        document_id=doc_deliv.pk, revision_id=rev_deliv, event_id=deliv_event.pk,
    )

    # R02: Document-family invalidation isolation:
    # 1) Passing delivery_note revision as superseded in a contract invalidation -> REFUSED!
    try:
        gw_worker_1.invalidate_obsolete(
            actor=manager, activity='titan', dossier_id=titan_draft.pk,
            current_revision_id=rev_v1b, superseded_revision_ids=(rev_deliv,),
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_invalidation_invalid_scope', exc.code
    else:
        raise AssertionError('R02: cross-family invalidation (contract -> delivery_note) accepted')
    # 2) Auto-derived contract invalidation MUST NOT cancel open delivery_note request!
    gw_worker_1.invalidate_obsolete(
        actor=manager, activity='titan', dossier_id=titan_draft.pk,
        current_revision_id=rev_v1b, superseded_revision_ids=(),
    )
    assert SignatureRequest.objects.get(pk=issued_deliv.request_id).state == 'ready'

    # R02: Strict provenance on upload & review -> if effective_app_id advances, BOTH refuse!
    app_v2_id = uuid4()
    effective_apps[titan_draft.pk] = app_v2_id
    try:
        gw_worker_1.upload_paper_scan(
            actor=storekeeper, request_id=issued_deliv.request_id,
            pdf_bytes=pdf_delivery_signed, scan_sha256=sha256(pdf_delivery_signed).hexdigest(),
            scan_size_bytes=len(pdf_delivery_signed),
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_revision_obsolete', exc.code
    else:
        raise AssertionError('R02: upload_paper_scan accepted stale provenance revision')

    # Restore app_v1_id, upload scan, then advance provenance BEFORE review -> review MUST refuse!
    effective_apps[titan_draft.pk] = app_v1_id
    deliv_scan_sha = sha256(pdf_delivery_signed).hexdigest()
    up_deliv = gw_worker_1.upload_paper_scan(
        actor=storekeeper, request_id=issued_deliv.request_id,
        pdf_bytes=pdf_delivery_signed, scan_sha256=deliv_scan_sha,
        scan_size_bytes=len(pdf_delivery_signed),
    )
    effective_apps[titan_draft.pk] = app_v2_id
    try:
        gw_worker_2.review_paper_scan(
            actor=reviewer, request_id=issued_deliv.request_id,
            scan_id=up_deliv.scan_id, decision='approved', note='Should fail stale provenance',
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_revision_obsolete', exc.code
    else:
        raise AssertionError('R02: review_paper_scan accepted stale provenance revision')

    # R02: receipt.application_id is None MUST BE REFUSED when effective_app_id is non-None!
    effective_apps[titan_draft.pk] = app_v1_id
    bad_none_role = ExpectedRoleEvidence(
        uuid4(), 'client', uuid4(), 'c' * 64, 'paper_scan_review_v1'
    )
    bad_none_bind = FinalizationBinding(
        tenant_id=tenant_id, request_id=issued_deliv.request_id, revision_id=rev_deliv,
        original_sha256=sha256(pdf_delivery).hexdigest(), policy_sha256='d' * 64,
        final_sha256=deliv_scan_sha, roles=(bad_none_role,),
    )
    bad_none_cand = OutboxCandidate(
        event_id=uuid4(), tenant_id=tenant_id, request_id=issued_deliv.request_id,
        revision_id=rev_deliv, original_sha256=bad_none_bind.original_sha256,
        final_sha256=bad_none_bind.final_sha256,
        manifest_sha256=finalization_manifest(bad_none_bind),
    )
    bad_none_op_rev = OperationalRevision(
        target=OperationalTarget(
            tenant_id, 'titan', titan_draft.pk, doc_deliv.pk, rev_deliv, deliv_event.pk
        ),
        template_key='titan.delivery_note.v1', application_id=None,  # FORBIDDEN None!
        pdf_sha256=bad_none_bind.original_sha256, pdf_bytes=pdf_delivery,
    )
    try:
        with transaction.atomic():
            consume_operational_outbox_projection_pg(
                schema=schema, revision=bad_none_op_rev, binding=bad_none_bind,
                candidate=bad_none_cand, signed_pdf_bytes=pdf_delivery_signed,
                verify_signed_pdf=verify_signed_pdf_strict_bytes,
                apply_erp_projection=lambda rec, alias: project_erp_signed_document_atomic(
                    schema=schema, receipt=rec, actor=reviewer,
                    resolve_provenance=resolve_real_provenance, using=alias,
                ),
            )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_revision_obsolete', exc.code
    else:
        raise AssertionError('R02: receipt.application_id=None bypassed non-None effective_app_id')

    # R03: Real non-noop PDF verifier MUST reject corrupted/non-PDF signed bytes!
    corrupted_pdf = b'%PDF-1.7\nno-objects-corrupted\n%%EOF\n'
    bad_pdf_bind = FinalizationBinding(
        tenant_id=tenant_id, request_id=issued_deliv.request_id, revision_id=rev_deliv,
        original_sha256=sha256(pdf_delivery).hexdigest(), policy_sha256='d' * 64,
        final_sha256=sha256(corrupted_pdf).hexdigest(), roles=(bad_none_role,),
    )
    bad_pdf_cand = OutboxCandidate(
        event_id=uuid4(), tenant_id=tenant_id, request_id=issued_deliv.request_id,
        revision_id=rev_deliv, original_sha256=bad_pdf_bind.original_sha256,
        final_sha256=bad_pdf_bind.final_sha256, manifest_sha256=finalization_manifest(bad_pdf_bind),
    )
    ok_op_rev = OperationalRevision(
        target=OperationalTarget(
            tenant_id, 'titan', titan_draft.pk, doc_deliv.pk, rev_deliv, deliv_event.pk
        ),
        template_key='titan.delivery_note.v1', application_id=app_v1_id,
        pdf_sha256=bad_pdf_bind.original_sha256, pdf_bytes=pdf_delivery,
    )
    try:
        with transaction.atomic():
            consume_operational_outbox_projection_pg(
                schema=schema, revision=ok_op_rev, binding=bad_pdf_bind,
                candidate=bad_pdf_cand, signed_pdf_bytes=corrupted_pdf,
                verify_signed_pdf=verify_signed_pdf_strict_bytes,
                apply_erp_projection=lambda rec, alias: None,
            )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_pdf_readback_invalid', exc.code
    else:
        raise AssertionError('R03: corrupted PDF passed strict verifier')

    # R01 + F04: Approve delivery note paper scan -> FULL pipeline -> logistics service!
    pdf_paths[issued_deliv.request_id] = (
        doc_deliv.pdf_storage_path,
        f'titansign/paper_scans/{tenant_id}/{issued_deliv.request_id}/{deliv_scan_sha}.pdf',
    )
    deliv_review = gw_worker_2.review_paper_scan(
        actor=reviewer, request_id=issued_deliv.request_id,
        scan_id=up_deliv.scan_id, decision='approved', note='Handover signed verified',
    )
    assert deliv_review.projection_status == 'projected'
    deliv_event.refresh_from_db()
    assert deliv_event.signature_status == 'received'
    assert deliv_event.signed_by_id == reviewer.pk
    assert deliv_event.signed_at is not None

    # R01 Amendment default wiring: fails closed without bound amendment proposal/review context
    doc_amend = create_doc(
        customer=customer, store=store, pdf_bytes=pdf_amend,
        template_key='titan.material_amendment.v1', scope='titan', doc_type='amendment',
        res_draft=titan_draft,
    )
    if hasattr(doc_amend, 'effective_contract_application'):
        doc_amend.effective_contract_application = app_v1
        doc_amend.save(update_fields=['effective_contract_application'])
    rev_amend = uuid4()
    insert_frozen_revision(
        revision_id=rev_amend, activity='titan', dossier_id=titan_draft.pk,
        document_id=doc_amend.pk, event_id=None, template_key='titan.material_amendment.v1',
        application_id=app_v1_id, pdf_bytes=pdf_amend,
    )
    issued_amend = gw_worker_1.issue_request(
        actor=manager, activity='titan', dossier_id=titan_draft.pk,
        document_id=doc_amend.pk, revision_id=rev_amend, event_id=None,
    )
    up_amend = gw_worker_1.upload_paper_scan(
        actor=manager, request_id=issued_amend.request_id,
        pdf_bytes=pdf_amend_signed, scan_sha256=sha256(pdf_amend_signed).hexdigest(),
        scan_size_bytes=len(pdf_amend_signed),
    )
    try:
        gw_worker_2.review_paper_scan(
            actor=reviewer, request_id=issued_amend.request_id,
            scan_id=up_amend.scan_id, decision='approved', note='Amendment test',
        )
    except SignatureLifecycleError as exc:
        assert exc.code in (
            'signature_amendment_proposal_required',
            'signature_amendment_service_unavailable',
        ), exc.code
    else:
        raise AssertionError('R01: amendment succeeded without bound ERP-SYNC proposal/review')
    # Verify rollback left amendment request OPEN (no phantom completion/outbox on failure!)
    assert SignatureRequest.objects.get(pk=issued_amend.request_id).state == 'ready'

    # R02 + F05: Object-level RBAC on private PDF download:
    # - Storekeeper ALLOWED on delivery_note, REFUSED on commercial material_contract!
    dl_deliv_stk = gw_worker_2.read_authorized_pdf(
        actor=storekeeper, request_id=issued_deliv.request_id, kind='signed'
    )
    assert dl_deliv_stk.pdf_bytes == pdf_delivery_signed
    try:
        gw_worker_2.read_authorized_pdf(
            actor=storekeeper, request_id=issued_v1b.request_id, kind='signed'
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_employee_access_denied', exc.code
    else:
        raise AssertionError('R02: logistics-only storekeeper downloaded commercial contract PDF')

    # Manager download succeeds & tampered signed PDF is refused
    dl_ok = gw_worker_2.read_authorized_pdf(
        actor=manager, request_id=issued_v1b.request_id, kind='signed'
    )
    assert dl_ok.pdf_bytes == pdf_v1b_signed
    store.files[prewritten_path] = make_valid_pdf('tampered-after-projection')
    try:
        gw_worker_2.read_authorized_pdf(
            actor=manager, request_id=issued_v1b.request_id, kind='signed'
        )
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_pdf_readback_invalid', exc.code
    else:
        raise AssertionError('F05: tampered signed PDF download was accepted')

    # Cleaner refused on history
    try:
        gw_worker_2.dossier_history(actor=cleaner, activity='titan', dossier_id=titan_draft.pk)
    except SignatureLifecycleError as exc:
        assert exc.code == 'signature_employee_access_denied', exc.code
    else:
        raise AssertionError('F05: unprivileged cleaner accessed dossier history')

    # Verify zero leaked idle-in-transaction sessions or blocking PIDs in PostgreSQL
    with connection.cursor() as cur:
        cur.execute(
            "SELECT pid, state, pg_blocking_pids(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND (state = 'idle in transaction' OR cardinality(pg_blocking_pids(pid)) > 0)"
        )
        leaked = cur.fetchall()
        assert leaked == [], f'Leaked/blocking PG sessions detected: {leaked}'

    print('PASS [F01-F05-R01-R03-REAL-ERP-ORM-POSTGRESQL]')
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
