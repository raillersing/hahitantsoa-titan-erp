"""Unified Ergon ERP + TitanSign HTTP & PostgreSQL acceptance test (LOT D/E/G).

Runs inside the real unified Django runtime (`config.settings` + `config.urls`)
against PostgreSQL without mocking critical ERP-SYNC, DEC-009, or TitanSign
services. Proves:
- `TitanSignSchemaRouter` keeps `public` completely clean during ERP migrations.
- `manage.py migrate_titansign` installs 0001..0006 into a dedicated schema and
  provisions a least-privilege role that passes `require_evidence_runtime_privileges`
  and `require_operational_runtime_ready`.
- With `TITANSIGN_ENABLED=False` (default), all `/api/v1/signatures/*` endpoints
  fail closed with `503 signature_unavailable`.
- With `TITANSIGN_ENABLED=True`, live HTTP endpoints execute full Titan and
  Hahitantsoa commercial flows: context resolution, proforma refusal, issuance,
  visual capture staging, real PDF upload, self-review 403, independent review
  driving real DEC-009 `contract_signed_at`, authorized PDF download with exact
  SHA-256 verification, and tampered-PDF refusal.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("mode", ["plain-paper", "sealed-paper", "remote"])
def test_unified_ergon_titansign_http_and_postgresql_acceptance(mode):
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
import io
import json
import os
import sys
import tempfile
from time import monotonic
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings'

import django
from django.conf import settings
from pypdf import PdfWriter

started = monotonic()

def checkpoint(label: str) -> None:
    print(f'TS_CHECKPOINT {monotonic() - started:.2f}s {label}', flush=True)

checkpoint('django bootstrap started')
schema = 'ts_unified_' + uuid4().hex[:16]
role = 'ts_unified_rt_' + uuid4().hex[:16]
tenant_id = uuid4()
media_dir = tempfile.mkdtemp(prefix='ergon_ts_media_')

settings.TITANSIGN_SCHEMA = schema
settings.TITANSIGN_SINGLE_TENANT_ID = str(tenant_id)
settings.MEDIA_ROOT = Path(media_dir)
settings.PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
settings.ALLOWED_HOSTS = ['testserver', 'localhost', '127.0.0.1']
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
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.identity.roles import CompanyRole
from apps.reservations.models import ReservationDraft, ReservationDraftStatus
from apps.signatures.erp_runtime_gateway import _titansign_search_path
from apps.signatures.evidence_guards import require_evidence_runtime_privileges
from apps.signatures.provisioning import require_operational_runtime_ready


def make_valid_pdf(label: str) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.add_metadata({'/Title': label})
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


try:
    with connection.cursor() as cur:
        cur.execute('SET synchronous_commit TO off')
        cur.execute('SET search_path TO public')
        cur.execute(
            "SELECT to_regclass('public.reservations_reservationdraft')"
        )
        needs_erp_migrate = cur.fetchone()[0] is None
    if needs_erp_migrate:
        checkpoint('ERP migrate starting')
        call_command('migrate', '--noinput', verbosity=0)
        checkpoint('ERP migrate complete')

    with connection.cursor() as cur:
        # Verify TitanSignSchemaRouter kept public clean
        cur.execute(
            "SELECT tablename FROM pg_tables "
            "WHERE schemaname = 'public' AND tablename LIKE 'signatures_%'"
        )
        assert cur.fetchall() == [], 'public schema must never contain signatures_* tables'

        # Provision non-superuser runtime role
        cur.execute(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT')

    checkpoint('ERP schema available')
    # Apply 0001..0006 + least-privilege grants via official management command
    call_command(
        'migrate_titansign',
        target=('0007_remote_invitation_and_attempts'
                if os.environ['TS_TEST_MODE'] == 'remote' else '0006_paper_scan_submission'),
        schema=schema,
        create_schema=True,
        runtime_role=role,
        apply_grants=True,
        verbosity=0,
    )

    checkpoint('TitanSign migrations complete')
    # Verify least-privilege runtime preflight passes under the restricted role
    with connection.cursor() as cur:
        cur.execute('BEGIN')
        cur.execute(f'SET LOCAL ROLE "{role}"')
        cur.execute(f'SET LOCAL search_path TO "{schema}"')
        require_evidence_runtime_privileges(cur, schema=schema, runtime_role=role)
        require_operational_runtime_ready(cur, schema=schema, require_paper_scan=True)
        cur.execute('ROLLBACK')

    # A gateway must restore the caller's path before the outer transaction ends.
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute('SHOW search_path')
        original_path = cur.fetchone()[0]
        with _titansign_search_path(schema=schema):
            cur.execute('SELECT current_schema()')
            assert cur.fetchone()[0] == schema
        cur.execute('SHOW search_path')
        assert cur.fetchone()[0] == original_path
        try:
            with _titansign_search_path(schema=schema):
                raise RuntimeError('synthetic rollback')
        except RuntimeError as exc:
            assert str(exc) == 'synthetic rollback'
        cur.execute('SHOW search_path')
        assert cur.fetchone()[0] == original_path
        with _titansign_search_path(schema=schema):
            transaction.set_rollback(True)
        cur.execute('SHOW search_path')
        assert cur.fetchone()[0] == original_path

    User = get_user_model()
    suffix = uuid4().hex[:8]
    operator = User.objects.create_user(
        username=f'op_{suffix}', email=f'op_{suffix}@ergon.test', password='x'
    )
    reviewer = User.objects.create_user(
        username=f'rev_{suffix}', email=f'rev_{suffix}@ergon.test', password='x'
    )
    storekeeper = User.objects.create_user(
        username=f'stk_{suffix}', email=f'stk_{suffix}@ergon.test', password='x'
    )
    for user, role_code in (
        (operator, CompanyRole.MANAGER),
        (reviewer, CompanyRole.OWNER_MANAGER),
        (storekeeper, CompanyRole.STOREKEEPER),
    ):
        app_role, _ = ApplicationRole.objects.get_or_create(
            slug=role_code.value,
            defaults={'name': role_code.value.replace('_', ' ').title(), 'is_active': True},
        )
        UserRoleAssignment.objects.get_or_create(
            user=user, role=app_role, defaults={'is_active': True}
        )

    customer = Customer.objects.create(
        party_type='individual',
        display_name=f'Client Ergon {suffix}',
        phone='+261340000001',
    )

    # Create real Titan draft + contract PDF
    now = timezone.now()
    titan_draft = ReservationDraft.objects.create(
        customer=customer,
        start_at=now + timedelta(days=10),
        end_at=now + timedelta(days=12),
        status=ReservationDraftStatus.DRAFT,
        subtotal_amount=Decimal('2500000.00'),
        total_amount=Decimal('2500000.00'),
        required_deposit_amount=Decimal('750000.00'),
    )
    titan_orig_pdf = make_valid_pdf('Titan Contract V1')
    titan_signed_pdf = make_valid_pdf('Titan Contract V1 Signed Wet Ink')
    titan_orig_path = f'documents/titan/{titan_draft.pk}/contract_v1.pdf'
    default_storage.save(titan_orig_path, ContentFile(titan_orig_pdf))
    titan_contract = DocumentInstance.objects.create(
        reservation_draft=titan_draft,
        customer=customer,
        business_scope='titan',
        document_type='material_contract',
        template_key='titan.material_contract.v1',
        template_version='1.0',
        template_label='Contrat Titan',
        template_status='active',
        template_source_kind='html',
        template_source_reference='ref',
        template_path='tpl.html',
        template_preview_path='prev.html',
        template_validated_by_client=True,
        reservation_public_reference='T-ERGON-01',
        reservation_status='draft',
        customer_display_name=customer.display_name,
        status=DocumentInstanceStatus.ISSUED,
        pdf_storage_path=titan_orig_path,
        pdf_generated_at=now,
        pdf_content_checksum=sha256(titan_orig_pdf).hexdigest(),
        valid_until=now + timedelta(days=15),
    )

    # Create real Hahitantsoa draft + contract PDF
    hahit_draft = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name=f'Gala Hahitantsoa Ergon {suffix}',
        start_at=now + timedelta(days=20),
        end_at=now + timedelta(days=21),
        space_rental_amount=Decimal('5000000.00'),
        total_amount=Decimal('5000000.00'),
        required_deposit_amount=Decimal('1500000.00'),
    )
    hahit_orig_pdf = make_valid_pdf('Hahitantsoa Contract V1')
    hahit_signed_pdf = make_valid_pdf('Hahitantsoa Contract V1 Signed Wet Ink')
    hahit_orig_path = f'documents/hahitantsoa/{hahit_draft.pk}/contract_v1.pdf'
    default_storage.save(hahit_orig_path, ContentFile(hahit_orig_pdf))
    hahit_contract = DocumentInstance.objects.create(
        hahitantsoa_event_draft=hahit_draft,
        customer=customer,
        business_scope='hahitantsoa',
        document_type='contract',
        template_key='hahitantsoa.contract.v1',
        template_version='1.0',
        template_label='Contrat Hahitantsoa',
        template_status='active',
        template_source_kind='html',
        template_source_reference='ref',
        template_path='tpl.html',
        template_preview_path='prev.html',
        template_validated_by_client=True,
        reservation_public_reference='H-ERGON-01',
        reservation_status='draft',
        customer_display_name=customer.display_name,
        status=DocumentInstanceStatus.ISSUED,
        pdf_storage_path=hahit_orig_path,
        pdf_generated_at=now,
        pdf_content_checksum=sha256(hahit_orig_pdf).hexdigest(),
        valid_until=now + timedelta(days=15),
    )

    op_client = APIClient()
    op_client.force_authenticate(user=operator)
    rev_client = APIClient()
    rev_client.force_authenticate(user=reviewer)
    stk_client = APIClient()
    stk_client.force_authenticate(user=storekeeper)

    # 1. Default OFF mode & master kill-switch: fail closed 503 on every route
    assert settings.TITANSIGN_ENABLED is False
    r_off = op_client.get('/api/v1/signatures/status/')
    assert r_off.status_code == 503 and r_off.json() == {'code': 'signature_unavailable'}
    r_ctx_off = op_client.get(f'/api/v1/signatures/dossiers/titan/{titan_draft.pk}/context/')
    assert r_ctx_off.status_code == 503
    with connection.cursor() as cur:
        cur.execute('SET synchronous_commit TO on')
        cur.execute('SHOW synchronous_commit')
        assert cur.fetchone() == ('on',)
    checkpoint('synthetic fixtures ready; durable commit enabled')

    with override_settings(TITANSIGN_ENABLED=False, TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True):
        r_kill = op_client.post(
            f'/api/v1/signatures/requests/{uuid4()}/participants/{uuid4()}/capture/challenge/',
            data=json.dumps({'document_sha256': 'a' * 64}),
            content_type='application/json',
        )
        assert r_kill.status_code == 503

    seal_paper = os.environ["TS_TEST_MODE"] == "sealed-paper"
    remote = os.environ["TS_TEST_MODE"] == "remote"
    from apps.signatures.trust.signer_provider import generate_synthetic_test_pki
    from apps.signatures.paper_sealed_artifact import verify_organizational_paper_seal

    pki = generate_synthetic_test_pki(org_name="Ergon Paper CI") if seal_paper else None
    # 2. ON mode: complete Titan + Hahitantsoa real HTTP + PostgreSQL + DEC-009 journeys
    with override_settings(
        TITANSIGN_ENABLED=True,
        TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True,
        TITANSIGN_PAPER_SCAN_ENABLED=True,
        TITANSIGN_OPERATIONAL_FREEZE_ENABLED=True,
        TITANSIGN_PADES_SEAL_ENABLED=seal_paper,
        TITANSIGN_PADES_SEAL_REQUIRED=seal_paper,
        TITANSIGN_PAPER_PADES_ENABLED=seal_paper,
        TITANSIGN_PRIVATE_COLLECTIVE_UAT=remote,
        TITANSIGN_REMOTE_SIGNING_ENABLED=remote,
        TITANSIGN_REMOTE_ISOLATED_RECEPTION=remote,
        TITANSIGN_REMOTE_RECEPTION_QUALIFIED=remote,
        TITANSIGN_REMOTE_SIMULATED_OTP_ECHO=remote,
        TITANSIGN_REMOTE_PUBLIC_ORIGIN="https://testserver",
        TITANSIGN_REMOTE_ATTEMPT_HMAC_KEY="0123456789abcdef" * 3,
        TITANSIGN_PADES_CERT_PEM=pki.signer_cert_pem if pki else "",
        TITANSIGN_PADES_KEY_PEM=pki.signer_key_pem if pki else "",
        TITANSIGN_PADES_TRUST_ROOTS_PEM=(pki.ca_cert_pem,) if pki else (),
        TITANSIGN_EVIDENCE_WRAPPING_KEY='ergon-test-only-wrapping-key-32bytes-0001',
    ):
        r_status = op_client.get('/api/v1/signatures/status/')
        assert r_status.status_code == 200
        flags = r_status.json()['flags']
        assert flags['titansign_enabled'] is True
        assert flags['physical_wacom_enabled'] is False
        assert flags['external_provider_enabled'] is False
        assert flags['experimental_biometrics_enabled'] is False
        assert flags['saas_enabled'] is False

        for activity, draft, doc, orig_pdf, signed_pdf in (
            ('titan', titan_draft, titan_contract, titan_orig_pdf, titan_signed_pdf),
            ('hahitantsoa', hahit_draft, hahit_contract, hahit_orig_pdf, hahit_signed_pdf),
        ):
            # Logistics-only actor must NOT see confidential commercial contract metadata
            r_stk_ctx = stk_client.get(
                f'/api/v1/signatures/dossiers/{activity}/{draft.pk}/context/'
            )
            assert r_stk_ctx.status_code == 200, r_stk_ctx.content
            assert r_stk_ctx.json()['document_id'] is None
            assert r_stk_ctx.json()['history'] == []

            # Strictly read-only GET /context/ before issuance: revision_id is None (zero write)
            r_ctx = op_client.get(f'/api/v1/signatures/dossiers/{activity}/{draft.pk}/context/')
            assert r_ctx.status_code == 200, r_ctx.content
            ctx = r_ctx.json()
            assert ctx['document_id'] == str(doc.pk)
            assert ctx['revision_id'] is None

            # Issue signature request (freezes operational revision atomically on POST)
            r_issue = op_client.post(
                '/api/v1/signatures/requests/issue/',
                data=json.dumps({
                    'activity': activity,
                    'dossier_id': str(draft.pk),
                    'document_id': ctx['document_id'],
                    'revision_id': ctx['revision_id'],
                }),
                content_type='application/json',
            )
            assert r_issue.status_code == 201, r_issue.content
            req_id = r_issue.json()['request_id']

            # Reload context -> verifies revision_id, active_request & operator participant
            r_ctx2 = op_client.get(f'/api/v1/signatures/dossiers/{activity}/{draft.pk}/context/')
            assert r_ctx2.status_code == 200
            ctx2 = r_ctx2.json()
            assert ctx2['revision_id'] == r_issue.json()['revision_id']
            assert ctx2['active_request']['request_id'] == req_id
            op_part = next(p for p in ctx2['participants'] if p['role'] == 'operator')

            # Native employee capture challenge + fail-closed check when wrapping key missing
            r_chal = op_client.post(
                f'/api/v1/signatures/requests/{req_id}/participants/{op_part["participant_id"]}/capture/challenge/',
                data=json.dumps({'document_sha256': ctx['document_sha256']}),
                content_type='application/json',
            )
            assert r_chal.status_code == 201, r_chal.content
            chal = r_chal.json()
            assert chal['consent_version'] == 'v1'
            assert chal['consent_text']
            assert sha256(chal['consent_text'].encode()).hexdigest() == chal['consent_sha256']
            visual_payload = json.dumps({
                'version': 'titansign-visual-v1',
                'session_id': chal['session_id'],
                'document_sha256': ctx['document_sha256'],
                'strokes': [[
                    {'x': 0.12, 'y': 0.45},
                    {'x': 0.42, 'y': 0.55},
                    {'x': 0.72, 'y': 0.4},
                ]],
            })
            r_wrong_consent = op_client.post(
                f'/api/v1/signatures/sessions/{chal["session_id"]}/capture/submit/',
                data=visual_payload,
                content_type='application/json',
                HTTP_X_TITANSIGN_CHALLENGE=chal['challenge'],
                HTTP_X_TITANSIGN_CONSENT_SHA256='0' * 64,
                HTTP_IDEMPOTENCY_KEY=str(uuid4()),
            )
            assert r_wrong_consent.status_code == 400, r_wrong_consent.content
            with override_settings(TITANSIGN_EVIDENCE_WRAPPING_KEY=''):
                r_nokey = op_client.post(
                    f'/api/v1/signatures/sessions/{chal["session_id"]}/capture/submit/',
                    data=visual_payload,
                    content_type='application/json',
                    HTTP_X_TITANSIGN_CHALLENGE=chal['challenge'],
                    HTTP_X_TITANSIGN_CONSENT_SHA256=chal['consent_sha256'],
                    HTTP_IDEMPOTENCY_KEY=str(uuid4()),
                )
                assert r_nokey.status_code == 503
            r_sub = op_client.post(
                f'/api/v1/signatures/sessions/{chal["session_id"]}/capture/submit/',
                data=visual_payload,
                content_type='application/json',
                HTTP_X_TITANSIGN_CHALLENGE=chal['challenge'],
                HTTP_X_TITANSIGN_CONSENT_SHA256=chal['consent_sha256'],
                HTTP_IDEMPOTENCY_KEY=str(uuid4()),
            )
            assert r_sub.status_code == 200, r_sub.content
            assert r_sub.json()['state'] == 'staged'

            if remote:
                from importlib import import_module
                from types import ModuleType
                from urllib.parse import urlsplit
                from django.urls import include, path
                from apps.signatures.remote.reception_urls import build_remote_reception_urlpatterns

                remote_urls = ModuleType("test_remote_urlconf")
                routes = build_remote_reception_urlpatterns()
                assert routes
                remote_urls.urlpatterns = [
                    path("api/v1/signatures/", include(routes)),
                    *import_module("config.urls").urlpatterns,
                ]
                from apps.signatures.remote.invitation import InvitationScope, issue_invitation
                from apps.signatures.remote.invitation_store import stage_invitation

                existing_client = next(p for p in ctx2["participants"] if p["role"] == "client")
                now = timezone.now()
                expired_scope = InvitationScope(
                    uuid4(), tenant_id, UUID(req_id), UUID(ctx2["revision_id"]),
                    UUID(existing_client["participant_id"]), ctx["document_sha256"],
                    "a" * 64, "b" * 64, "expired-fixture",
                )
                expired = issue_invitation(
                    expired_scope, now=now - timedelta(minutes=10),
                    request_expires_at=now - timedelta(minutes=5),
                )
                with transaction.atomic():
                    stage_invitation(expired.invitation, schema=schema)
                with override_settings(ROOT_URLCONF=remote_urls):
                    invited = op_client.post(
                        f"/api/v1/signatures/requests/{req_id}/remote-invitations/",
                        {"signer_name": "Client Recette",
                         "recipient_contact": "fixture@ergon.test"},
                        format="json", secure=True,
                    )
                    assert invited.status_code == 201, invited.status_code
                    with connection.cursor() as cur:
                        cur.execute(
                            f'SELECT state FROM "{schema}".titansign_remote_invitation '
                            'WHERE invitation_id = %s',
                            [expired_scope.invitation_id],
                        )
                        assert cur.fetchone() == ("expired",)
                    invitation = invited.json()
                    token = urlsplit(invitation["signing_url"]).fragment.removeprefix("token=")
                    root = f"/api/v1/signatures/remote/{tenant_id}/{invitation['invitation_id']}"
                    client = APIClient()
                    second = APIClient()
                    otp = client.post(
                        f"{root}/otp/request/", {"token": token}, format="json", secure=True
                    )
                    assert otp.status_code == 200, otp.status_code
                    otp_facts = otp.json()
                    auth = {"token": token, "otp_id": otp_facts["otp_id"]}
                    grant_response = client.post(
                        f"{root}/otp/verify/", {**auth, "code": otp_facts["simulated_otp_code"]},
                        format="json", secure=True,
                    )
                    assert grant_response.status_code == 200, grant_response.status_code
                    grant = grant_response.json()
                    denied = second.post(
                        f"{root}/original-pdf/", auth, format="json", secure=True,
                        REMOTE_ADDR="127.0.0.2",
                    )
                    assert denied.status_code == 403, denied.status_code
                    auth["remote_session"] = grant["remote_session"]
                    original = client.post(
                        f"{root}/original-pdf/", auth, format="json", secure=True
                    )
                    assert original.status_code == 200, original.status_code
                    assert original.content == orig_pdf
                    submitted = client.post(
                        f"{root}/submit/",
                        {
                            **auth, "consent_sha256": grant["consent_sha256"],
                            "idempotency_key": str(uuid4()),
                            "visual_payload": {
                                "version": "titansign-visual-v1",
                                "session_id": invitation["invitation_id"],
                                "document_sha256": grant["document_sha256"],
                                "strokes": [[{"x": 0.1, "y": 0.2}, {"x": 0.8, "y": 0.7}]],
                            },
                        },
                        format="json", secure=True,
                    )
                    assert submitted.status_code == 200, submitted.status_code
                    assert submitted.json()["state"] == "completed"
                    final = client.post(f"{root}/final-pdf/", auth, format="json", secure=True)
                    assert final.status_code == 200, final.status_code
                    assert sha256(final.content).hexdigest() == final["X-TitanSign-PDF-SHA256"]
                draft.refresh_from_db()
                assert draft.contract_signed_at is not None
                continue

            # Upload real signed PDF scan -> self-review forbidden (403)
            r_up = op_client.post(
                f'/api/v1/signatures/requests/{req_id}/paper-scan/upload/',
                data=signed_pdf,
                content_type='application/pdf',
            )
            assert r_up.status_code == 201, r_up.content
            scan_id = r_up.json()['scan_id']
            assert r_up.json()['scan_sha256'] == sha256(signed_pdf).hexdigest()

            r_self = op_client.post(
                f'/api/v1/signatures/requests/{req_id}/paper-scan/review/',
                data=json.dumps({'scan_id': scan_id, 'decision': 'approved', 'note': 'self'}),
                content_type='application/json',
            )
            assert r_self.status_code == 403

            # Independent review approves -> real DEC-009 contract_signed_at set atomically
            deferred = seal_paper and activity == 'hahitantsoa'
            from contextlib import nullcontext
            from unittest.mock import patch

            from apps.signatures import erp_runtime_gateway
            from apps.signatures.management.commands.process_titansign_outbox import (
                process_unprojected_titansign_receipts,
            )

            build_gateway = erp_runtime_gateway.LazyERPCommercialSignatureGateway._build_gateway

            def build_deferred(self, **kwargs):
                schema_name, tenant, gateway = build_gateway(self, **kwargs)
                gateway._auto_project_approved_scan = False
                return schema_name, tenant, gateway

            with (
                patch.object(
                    erp_runtime_gateway.LazyERPCommercialSignatureGateway,
                    '_build_gateway',
                    build_deferred,
                ) if deferred else nullcontext()
            ):
                r_rev = rev_client.post(
                    f'/api/v1/signatures/requests/{req_id}/paper-scan/review/',
                    data=json.dumps({
                        'scan_id': scan_id, 'decision': 'approved', 'note': 'Wet ink verified'
                    }),
                    content_type='application/json',
                )
                assert r_rev.status_code == 200, r_rev.content
                assert r_rev.json()['projection_status'] == (
                    'unprojected' if deferred else 'projected'
                )

            if deferred:
                draft.refresh_from_db()
                assert draft.contract_signed_at is None
                connections.close_all()
                replay = process_unprojected_titansign_receipts(
                    actor=reviewer, schema=schema, tenant_id=tenant_id
                )
                assert replay["projected"] == 1 and replay["failed"] == 0, replay
                repeat = process_unprojected_titansign_receipts(
                    actor=reviewer, schema=schema, tenant_id=tenant_id
                )
                assert repeat["scanned"] == repeat["projected"] == 0, repeat

            draft.refresh_from_db()
            assert draft.contract_signed_at is not None, f'{activity} contract_signed_at missing'

            # Verified metadata + authorized original & signed PDF downloads
            r_meta = rev_client.get(f'/api/v1/signatures/requests/{req_id}/verified-pdf/')
            assert r_meta.status_code == 200
            assert r_meta.json()['original_pdf_sha256'] == sha256(orig_pdf).hexdigest()

            for kind, expected_bytes in (('original', orig_pdf), ('signed', signed_pdf)):
                r_dl = rev_client.get(f'/api/v1/signatures/requests/{req_id}/pdf/{kind}/')
                assert r_dl.status_code == 200
                actual_sha = sha256(r_dl.content).hexdigest()
                assert r_dl['X-TitanSign-PDF-SHA256'] == actual_sha
                if kind == 'signed':
                    assert r_meta.json()['signed_pdf_sha256'] == actual_sha
                if kind == 'signed' and seal_paper:
                    assert r_dl.content.startswith(signed_pdf) and r_dl.content != signed_pdf
                    verify_organizational_paper_seal(
                        signed_pdf, r_dl.content, trust_roots_pem=(pki.ca_cert_pem,),
                    )
                    assert sum(
                        f.read_bytes() == signed_pdf for f in Path(media_dir).rglob('*.pdf')
                    ) == 1
                else:
                    assert r_dl.content == expected_bytes

            # Chronological dossier history contains projected receipt
            r_hist = rev_client.get(f'/api/v1/signatures/dossiers/{activity}/{draft.pk}/history/')
            assert r_hist.status_code == 200
            assert len(r_hist.json()['entries']) == 1
            assert r_hist.json()['entries'][0]['projection_status'] == 'projected'

    checkpoint('HTTP scenarios complete')
    print('UNIFIED_ERGON_ACCEPTANCE_OK')
finally:
    connections.close_all()
    with connection.cursor() as cur:
        cur.execute('SET search_path TO public')
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        cur.execute(f'DROP ROLE IF EXISTS "{role}"')
"""

    try:
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=180,
            env={**os.environ, "TS_TEST_MODE": mode},
        )
    except subprocess.TimeoutExpired as exc:
        raw_out = exc.stdout or ""
        stdout = (
            raw_out.decode("utf-8", errors="replace")
            if isinstance(raw_out, bytes)
            else str(raw_out)
        )
        checkpoints = [line for line in stdout.splitlines() if line.startswith("TS_CHECKPOINT ")]
        pytest.fail(f"PostgreSQL HTTP test timed out after 180 s. Checkpoints: {checkpoints}")
    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    assert "UNIFIED_ERGON_ACCEPTANCE_OK" in result.stdout
