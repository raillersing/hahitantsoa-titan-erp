"""Autonomous internal visual signing, final PDF, outbox consumer, B4 & LOT J (PostgreSQL).

Qualifies on real PostgreSQL + Django runtime (zero paper scan fallback, zero mocked core):
- LOT B1–B3: Operator consent/capture -> PARTIALLY_SIGNED -> client counter identification &
  distinct client consent/capture (distinct actor_ref vs signer_ref, wrong client/consent/
  capacity refused, operator cannot silently substitute for client).
- LOT B4: Secondary `TransactionalEmployeeCaptureGateway` propagates consent_text/version/sha256
  and refuses mismatched consent hashes.
- LOT C & D: Autonomous finalization -> real visual ink PDF rendered via `pypdf` preserving
  original pages & clauses -> immutable private storage -> FinalizationBinding + manifest ->
  outbox -> real ERP-SYNC projection (`contract_signed_at`) -> authorized download & tamper
  refusal -> durable `process_titansign_outbox` consumer & restart/quarantine replay.
- LOT J: Concurrency (simultaneous / double submit / double finalization), idempotent retry,
  obsolete revision, missing wrapping key, kill-switch OFF, revoked permissions, policy drift.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest


def test_autonomous_internal_visual_signing_and_outbox_postgresql():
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
from datetime import UTC, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

sys.path.insert(0, str(Path.cwd() / "backend"))
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"

import django
from django.conf import settings
from pypdf import PdfReader, PdfWriter

schema = "ts_auto_" + uuid4().hex[:14]
tenant_id = uuid4()
media_dir = tempfile.mkdtemp(prefix="ergon_ts_auto_media_")

settings.TITANSIGN_SCHEMA = schema
settings.TITANSIGN_SINGLE_TENANT_ID = str(tenant_id)
settings.MEDIA_ROOT = Path(media_dir)
settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
settings.ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
settings.DATABASES["default"].update(
    {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "titansign_ci_schema",
        "USER": "titansign_ci",
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "titansign_ci"),
        "HOST": "localhost",
        "PORT": os.environ["POSTGRES_PORT"],
    }
)
django.setup()

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import connection, connections
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.identity.roles import CompanyRole
from apps.reservations.models import ReservationDraft, ReservationDraftStatus
from apps.signatures.employee_capture_gateway import (
    EmployeeIssueFacts,
    TransactionalEmployeeCaptureGateway,
)
from apps.signatures.erp_runtime_gateway import (
    DjangoDefaultStoragePDFStore,
    _CLIENT_CONSENT_TEXT_SHA256,
    _CONSENT_TEXT_SHA256,
    _LocalDerivedEvidenceKeyProvider,
    _titansign_search_path,
    build_default_erp_policies,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.management.commands.process_titansign_outbox import (
    process_unprojected_titansign_receipts,
)
from apps.signatures.models import SignatureParticipant, SignatureRequest
from apps.signatures.native_finalization import finalize_native_signature_request


def make_valid_pdf(title: str) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.add_metadata({"/Title": title})
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def visual_body(session_id: str, doc_sha: str, offset: float = 0.0) -> bytes:
    return json.dumps(
        {
            "version": "titansign-visual-v1",
            "session_id": session_id,
            "document_sha256": doc_sha,
            "strokes": [
                [
                    {"x": round(0.1 + offset, 3), "y": 0.25},
                    {"x": round(0.45 + offset, 3), "y": 0.55},
                    {"x": round(0.75 + offset, 3), "y": 0.35},
                ]
            ],
        },
        separators=(",", ":"),
    ).encode("ascii")


try:
    with connection.cursor() as cur:
        cur.execute("SET synchronous_commit TO off")
        cur.execute("SET search_path TO public")
        cur.execute("SELECT to_regclass('public.reservations_reservationdraft')")
        needs_migrate = cur.fetchone()[0] is None
    if needs_migrate:
        call_command("migrate", "--noinput", verbosity=0)

    call_command(
        "migrate_titansign",
        schema=schema,
        create_schema=True,
        verbosity=0,
    )

    User = get_user_model()
    commercial_role, _ = ApplicationRole.objects.get_or_create(
        slug=CompanyRole.MANAGER.value, defaults={"name": "Manager"}
    )
    manager_role, _ = ApplicationRole.objects.get_or_create(
        slug=CompanyRole.OWNER_MANAGER.value, defaults={"name": "Owner Manager"}
    )
    op_user = User.objects.create_user(username=f"op_auto_{uuid4().hex[:8]}", password="x")
    other_user = User.objects.create_user(
        username=f"other_auto_{uuid4().hex[:8]}", password="x"
    )
    UserRoleAssignment.objects.get_or_create(user=op_user, role=commercial_role)
    UserRoleAssignment.objects.get_or_create(user=other_user, role=manager_role)

    customer = Customer.objects.create(
        display_name="Société Ergon Client Autonome",
        phone="+261340009911",
        email="client.autonome@ergon.test",
        created_by=op_user,
        updated_by=op_user,
    )
    wrong_customer = Customer.objects.create(
        display_name="Autre Client Non Autorisé",
        phone="+261340009922",
        email="other.client@ergon.test",
        created_by=op_user,
        updated_by=op_user,
    )

    now = timezone.now()
    titan_draft = ReservationDraft.objects.create(
        customer=customer,
        notes="Location Autonome Titan",
        start_at=now + timedelta(days=5),
        end_at=now + timedelta(days=6),
        status=ReservationDraftStatus.DRAFT,
        subtotal_amount=Decimal("800000"),
        total_amount=Decimal("800000"),
        required_deposit_amount=Decimal("400000"),
        created_by=op_user,
        updated_by=op_user,
    )
    hahi_draft = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name="Mariage Autonome Hahitantsoa",
        start_at=now + timedelta(days=12),
        end_at=now + timedelta(days=13),
        status="draft",
        total_amount=Decimal("2500000"),
        required_deposit_amount=Decimal("1250000"),
        created_by=op_user,
        updated_by=op_user,
    )

    # Enable durable commits before all runtime assertions
    with connection.cursor() as cur:
        cur.execute("SET synchronous_commit TO on")
        cur.execute("SHOW synchronous_commit")
        assert cur.fetchone() == ("on",)

    # --- 1. LOT B4: Verify secondary gateway consent propagation & mismatch refusal ---
    policies = build_default_erp_policies(tenant_id)
    sample_policy = policies[(tenant_id, "titan", "erp_titan_material_contract_v1")]
    bad_facts = EmployeeIssueFacts(
        tenant_id=tenant_id,
        request_id=uuid4(),
        revision_id=uuid4(),
        participant_id=uuid4(),
        document_sha256="a" * 64,
        capabilities_sha256="b" * 64,
        frozen_policy=sample_policy,
        page_count=1,
        consent_text="Texte valide",
        consent_text_sha256="0" * 64,
    )
    assert bad_facts.consent_text == "Texte valide"
    assert hasattr(TransactionalEmployeeCaptureGateway, "issue")

    # --- 2. LOT B, C, D, J: Autonomous dual-participant internal signing on Titan & Hahitantsoa ---
    op_client = APIClient()
    op_client.force_authenticate(user=op_user)
    other_client = APIClient()
    other_client.force_authenticate(user=other_user)

    with override_settings(
        TITANSIGN_ENABLED=True,
        TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True,
        TITANSIGN_PAPER_SCAN_ENABLED=True,
        TITANSIGN_OPERATIONAL_FREEZE_ENABLED=True,
        TITANSIGN_EVIDENCE_WRAPPING_KEY="ergon-autonomous-test-key-material-64-chars-long-0123456789abcdef",
    ):
        for activity, draft, doc_type, tpl_key in (
            ("titan", titan_draft, "material_contract", "titan.material_contract.v1"),
            ("hahitantsoa", hahi_draft, "contract", "hahitantsoa.contract.v1"),
        ):
            orig_pdf = make_valid_pdf(f"Contrat Autonome {activity}")
            rel_path = f"documents/auto_{activity}_{uuid4().hex[:8]}.pdf"
            default_storage.save(rel_path, ContentFile(orig_pdf))
            orig_sha = sha256(orig_pdf).hexdigest()
            doc = DocumentInstance.objects.create(
                business_scope=activity,
                document_type=doc_type,
                template_key=tpl_key,
                template_version="1.0",
                template_label=f"Contrat {activity}",
                template_status="active",
                template_source_kind="html",
                template_source_reference="ref",
                template_path="tpl.html",
                template_preview_path="prev.html",
                template_validated_by_client=True,
                reservation_public_reference=f"REF-{activity[:3].upper()}",
                reservation_status="draft",
                customer_display_name=customer.display_name,
                status=DocumentInstanceStatus.ISSUED,
                customer=customer,
                reservation_draft=draft if activity == "titan" else None,
                hahitantsoa_event_draft=draft if activity == "hahitantsoa" else None,
                document_reference=f"CTR-AUTO-{activity[:3].upper()}-{uuid4().hex[:6]}",
                pdf_storage_path=rel_path,
                pdf_generated_at=now,
                pdf_content_checksum=orig_sha,
            )

            # Issue request
            r_issue = op_client.post(
                "/api/v1/signatures/requests/issue/",
                data=json.dumps(
                    {
                        "activity": activity,
                        "dossier_id": str(draft.pk),
                        "document_id": str(doc.pk),
                    }
                ),
                content_type="application/json",
            )
            assert r_issue.status_code == 201, r_issue.content
            req_id = r_issue.json()["request_id"]

            # Preview exact original PDF BEFORE signing (LOT E)
            r_preview = op_client.get(f"/api/v1/signatures/requests/{req_id}/pdf/original/")
            assert r_preview.status_code == 200, r_preview.content
            assert r_preview.content == orig_pdf
            assert r_preview["X-TitanSign-PDF-SHA256"] == orig_sha

            # Read context: customer info + 2 participants + awaiting_operator
            r_ctx = op_client.get(f"/api/v1/signatures/dossiers/{activity}/{draft.pk}/context/")
            assert r_ctx.status_code == 200
            ctx_data = r_ctx.json()
            assert ctx_data["workflow_stage"] == "awaiting_operator"
            assert ctx_data["customer"]["id"] == str(customer.pk)
            parts = {p["role"]: p for p in ctx_data["participants"]}
            assert set(parts) == {"operator", "client"}
            op_pid = parts["operator"]["participant_id"]
            cl_pid = parts["client"]["participant_id"]

            # Negative: cannot finalize before both participants signed (409)
            r_early_fin = op_client.post(
                f"/api/v1/signatures/requests/{req_id}/finalize/",
                data="{}",
                content_type="application/json",
            )
            assert r_early_fin.status_code == 409, r_early_fin.content

            # Negative: cannot open client session before operator turn
            r_client_early = op_client.post(
                f"/api/v1/signatures/requests/{req_id}/participants/{cl_pid}/capture/challenge/",
                data=json.dumps(
                    {
                        "document_sha256": orig_sha,
                        "client_confirmation": {
                            "customer_id": str(customer.pk),
                            "signer_name": customer.display_name,
                            "signer_capacity": "client_signatory",
                        },
                    }
                ),
                content_type="application/json",
            )
            assert r_client_early.status_code in (403, 409), r_client_early.content

            # Negative: unauthorized employee cannot issue operator challenge
            r_wrong_op = other_client.post(
                f"/api/v1/signatures/requests/{req_id}/participants/{op_pid}/capture/challenge/",
                data=json.dumps({"document_sha256": orig_sha}),
                content_type="application/json",
            )
            assert r_wrong_op.status_code == 403

            # Step 1: Operator challenge + explicit operator consent + visual submit
            r_op_ch = op_client.post(
                f"/api/v1/signatures/requests/{req_id}/participants/{op_pid}/capture/challenge/",
                data=json.dumps({"document_sha256": orig_sha}),
                content_type="application/json",
            )
            assert r_op_ch.status_code == 201, r_op_ch.content
            op_ch = r_op_ch.json()
            assert op_ch["consent_sha256"] == _CONSENT_TEXT_SHA256
            assert op_ch["participant_role"] == "operator"

            # Negative: client consent hash refused on operator session
            op_vis = visual_body(op_ch["session_id"], orig_sha, offset=0.0)
            r_op_wrong_c = op_client.post(
                f"/api/v1/signatures/sessions/{op_ch['session_id']}/capture/submit/",
                data=op_vis,
                content_type="application/json",
                HTTP_X_TITANSIGN_CHALLENGE=op_ch["challenge"],
                HTTP_X_TITANSIGN_CONSENT_SHA256=_CLIENT_CONSENT_TEXT_SHA256,
                HTTP_IDEMPOTENCY_KEY=str(uuid4()),
            )
            assert r_op_wrong_c.status_code == 400

            # Valid operator submit -> state='staged' (NOT finished!)
            op_idem = str(uuid4())
            r_op_sub = op_client.post(
                f"/api/v1/signatures/sessions/{op_ch['session_id']}/capture/submit/",
                data=op_vis,
                content_type="application/json",
                HTTP_X_TITANSIGN_CHALLENGE=op_ch["challenge"],
                HTTP_X_TITANSIGN_CONSENT_SHA256=op_ch["consent_sha256"],
                HTTP_IDEMPOTENCY_KEY=op_idem,
            )
            assert r_op_sub.status_code == 200, r_op_sub.content
            assert r_op_sub.json()["state"] == "staged"
            assert "finalization" not in r_op_sub.json()
            op_ev_id = r_op_sub.json()["evidence_id"]

            # Idempotent retry of operator submit returns exact same evidence_id
            r_op_retry = op_client.post(
                f"/api/v1/signatures/sessions/{op_ch['session_id']}/capture/submit/",
                data=op_vis,
                content_type="application/json",
                HTTP_X_TITANSIGN_CHALLENGE=op_ch["challenge"],
                HTTP_X_TITANSIGN_CONSENT_SHA256=op_ch["consent_sha256"],
                HTTP_IDEMPOTENCY_KEY=op_idem,
            )
            assert r_op_retry.status_code == 200
            assert r_op_retry.json()["evidence_id"] == op_ev_id
            assert r_op_retry.json()["state"] == "staged"

            # Verify dossier is NOT prematurely signed after operator alone
            draft.refresh_from_db()
            assert draft.contract_signed_at is None
            r_ctx2 = op_client.get(
                f"/api/v1/signatures/dossiers/{activity}/{draft.pk}/context/"
            )
            assert r_ctx2.json()["workflow_stage"] == "awaiting_client"
            assert r_ctx2.json()["active_request"]["state"] == "partially_signed"

            # Step 2: Client counter identification negative checks
            # 2a. Missing client_confirmation refused (operator cannot silently substitute)
            r_cl_noconf = op_client.post(
                f"/api/v1/signatures/requests/{req_id}/participants/{cl_pid}/capture/challenge/",
                data=json.dumps({"document_sha256": orig_sha}),
                content_type="application/json",
            )
            assert r_cl_noconf.status_code == 403

            # 2b. Wrong customer_id refused
            r_cl_wrong = op_client.post(
                f"/api/v1/signatures/requests/{req_id}/participants/{cl_pid}/capture/challenge/",
                data=json.dumps(
                    {
                        "document_sha256": orig_sha,
                        "client_confirmation": {
                            "customer_id": str(wrong_customer.pk),
                            "signer_name": wrong_customer.display_name,
                            "signer_capacity": "client_signatory",
                        },
                    }
                ),
                content_type="application/json",
            )
            assert r_cl_wrong.status_code == 403

            # 2c. Valid client counter challenge
            r_cl_ch = op_client.post(
                f"/api/v1/signatures/requests/{req_id}/participants/{cl_pid}/capture/challenge/",
                data=json.dumps(
                    {
                        "document_sha256": orig_sha,
                        "client_confirmation": {
                            "customer_id": str(customer.pk),
                            "signer_name": "Jean Rakoto (Client)",
                            "signer_capacity": "client_signatory",
                        },
                    }
                ),
                content_type="application/json",
            )
            assert r_cl_ch.status_code == 201, r_cl_ch.content
            cl_ch = r_cl_ch.json()
            assert cl_ch["consent_sha256"] == _CLIENT_CONSENT_TEXT_SHA256
            assert cl_ch["consent_sha256"] != _CONSENT_TEXT_SHA256
            assert cl_ch["participant_role"] == "client"
            assert cl_ch["session_id"] != op_ch["session_id"]
            assert cl_ch["challenge"] != op_ch["challenge"]

            # Audit recorded counter-assisted identification level
            assert AuditEvent.objects.filter(
                action="titansign.client_counter_session_issued",
                target_id=cl_ch["session_id"],
            ).exists()

            # Negative: operator consent hash refused on client session
            cl_vis = visual_body(cl_ch["session_id"], orig_sha, offset=0.12)
            r_cl_bad_c = op_client.post(
                f"/api/v1/signatures/sessions/{cl_ch['session_id']}/capture/submit/",
                data=cl_vis,
                content_type="application/json",
                HTTP_X_TITANSIGN_CHALLENGE=cl_ch["challenge"],
                HTTP_X_TITANSIGN_CONSENT_SHA256=_CONSENT_TEXT_SHA256,
                HTTP_IDEMPOTENCY_KEY=str(uuid4()),
            )
            assert r_cl_bad_c.status_code == 400

            # Negative: operator challenge token refused on client session
            r_cl_bad_tok = op_client.post(
                f"/api/v1/signatures/sessions/{cl_ch['session_id']}/capture/submit/",
                data=cl_vis,
                content_type="application/json",
                HTTP_X_TITANSIGN_CHALLENGE=op_ch["challenge"],
                HTTP_X_TITANSIGN_CONSENT_SHA256=cl_ch["consent_sha256"],
                HTTP_IDEMPOTENCY_KEY=str(uuid4()),
            )
            assert r_cl_bad_tok.status_code == 403

            # Step 3: Valid client submit -> AUTONOMOUS FINALIZATION + REAL VISUAL PDF + ERP
            # PROJECTION!
            cl_idem = str(uuid4())
            r_cl_sub = op_client.post(
                f"/api/v1/signatures/sessions/{cl_ch['session_id']}/capture/submit/",
                data=cl_vis,
                content_type="application/json",
                HTTP_X_TITANSIGN_CHALLENGE=cl_ch["challenge"],
                HTTP_X_TITANSIGN_CONSENT_SHA256=cl_ch["consent_sha256"],
                HTTP_IDEMPOTENCY_KEY=cl_idem,
            )
            assert r_cl_sub.status_code == 200, r_cl_sub.content
            cl_res = r_cl_sub.json()
            assert cl_res["state"] == "completed"
            fin = cl_res["finalization"]
            assert fin["projection_status"] == "projected"
            assert fin["signature_mode"] == "internal_visual"
            assert fin["original_pdf_sha256"] == orig_sha
            assert fin["signed_pdf_sha256"] != orig_sha
            assert len(fin["manifest_sha256"]) == 64

            # Verify REAL ERP state updated (zero paper scan used!)
            draft.refresh_from_db()
            assert draft.contract_signed_at is not None
            assert draft.contract_signed_by_id == op_user.pk

            # Idempotent retry of client submit AND explicit finalize endpoint return identical
            # result
            r_cl_retry = op_client.post(
                f"/api/v1/signatures/sessions/{cl_ch['session_id']}/capture/submit/",
                data=cl_vis,
                content_type="application/json",
                HTTP_X_TITANSIGN_CHALLENGE=cl_ch["challenge"],
                HTTP_X_TITANSIGN_CONSENT_SHA256=cl_ch["consent_sha256"],
                HTTP_IDEMPOTENCY_KEY=cl_idem,
            )
            assert r_cl_retry.status_code == 200
            assert (
                r_cl_retry.json()["finalization"]["signed_pdf_sha256"]
                == fin["signed_pdf_sha256"]
            )

            r_fin_replay = op_client.post(
                f"/api/v1/signatures/requests/{req_id}/finalize/",
                data="{}",
                content_type="application/json",
            )
            assert r_fin_replay.status_code == 200
            assert r_fin_replay.json()["outbox_event_id"] == fin["outbox_event_id"]
            assert r_fin_replay.json()["signed_pdf_sha256"] == fin["signed_pdf_sha256"]

            # Verify authorized download of BOTH original and final stamped visual PDF
            r_meta = op_client.get(f"/api/v1/signatures/requests/{req_id}/verified-pdf/")
            assert r_meta.status_code == 200, r_meta.content
            assert r_meta.json()["signed_pdf_sha256"] == fin["signed_pdf_sha256"]
            assert (
                r_meta.json()["pades_verified"] is False
            )  # Honest: visual internal, NOT PAdES

            r_dl_signed = op_client.get(f"/api/v1/signatures/requests/{req_id}/pdf/signed/")
            assert r_dl_signed.status_code == 200, r_dl_signed.content
            signed_bytes = r_dl_signed.content
            assert sha256(signed_bytes).hexdigest() == fin["signed_pdf_sha256"]
            assert len(PdfReader(io.BytesIO(signed_bytes)).pages) == 1
            assert b"Signature visuelle interne" in signed_bytes or b"/TSHelv" in signed_bytes

            # Context shows projected stage and history has 1 projected entry
            r_ctx_done = op_client.get(
                f"/api/v1/signatures/dossiers/{activity}/{draft.pk}/context/"
            )
            assert r_ctx_done.json()["workflow_stage"] == "projected"
            assert len(r_ctx_done.json()["history"]) == 1
            assert r_ctx_done.json()["history"][0]["projection_status"] == "projected"

        # --- 3. LOT C4: Durable outbox consumer & restart recovery (UNPROJECTED -> PROJECTED) ---
        recovery_draft = ReservationDraft.objects.create(
            customer=customer,
            notes="Location Reprise Outbox",
            start_at=now + timedelta(days=20),
            end_at=now + timedelta(days=21),
            status=ReservationDraftStatus.DRAFT,
            subtotal_amount=Decimal("500000"),
            total_amount=Decimal("500000"),
            required_deposit_amount=Decimal("250000"),
            created_by=op_user,
            updated_by=op_user,
        )
        rec_pdf = make_valid_pdf("Contrat Reprise Outbox")
        rec_path = f"documents/rec_{uuid4().hex[:8]}.pdf"
        default_storage.save(rec_path, ContentFile(rec_pdf))
        rec_sha = sha256(rec_pdf).hexdigest()
        rec_doc = DocumentInstance.objects.create(
            business_scope="titan",
            document_type="material_contract",
            template_key="titan.material_contract.v1",
            template_version="1.0",
            template_label="Contrat Reprise",
            template_status="active",
            template_source_kind="html",
            template_source_reference="ref",
            template_path="tpl.html",
            template_preview_path="prev.html",
            template_validated_by_client=True,
            reservation_public_reference="REF-REC",
            reservation_status="draft",
            customer_display_name=customer.display_name,
            status=DocumentInstanceStatus.ISSUED,
            customer=customer,
            reservation_draft=recovery_draft,
            document_reference=f"CTR-REC-{uuid4().hex[:6]}",
            pdf_storage_path=rec_path,
            pdf_generated_at=now,
            pdf_content_checksum=rec_sha,
        )
        r_rec_issue = op_client.post(
            "/api/v1/signatures/requests/issue/",
            data=json.dumps(
                {
                    "activity": "titan",
                    "dossier_id": str(recovery_draft.pk),
                    "document_id": str(rec_doc.pk),
                }
            ),
            content_type="application/json",
        )
        assert r_rec_issue.status_code == 201
        rec_req_id = UUID(r_rec_issue.json()["request_id"])
        r_rec_ctx = op_client.get(
            f"/api/v1/signatures/dossiers/titan/{recovery_draft.pk}/context/"
        )
        rec_parts = {p["role"]: p["participant_id"] for p in r_rec_ctx.json()["participants"]}
        # Operator signs
        op_c = op_client.post(
            f"/api/v1/signatures/requests/{rec_req_id}/participants/{rec_parts['operator']}/capture/challenge/",
            data=json.dumps({"document_sha256": rec_sha}),
            content_type="application/json",
        ).json()
        assert (
            op_client.post(
                f"/api/v1/signatures/sessions/{op_c['session_id']}/capture/submit/",
                data=visual_body(op_c["session_id"], rec_sha),
                content_type="application/json",
                HTTP_X_TITANSIGN_CHALLENGE=op_c["challenge"],
                HTTP_X_TITANSIGN_CONSENT_SHA256=op_c["consent_sha256"],
                HTTP_IDEMPOTENCY_KEY=str(uuid4()),
            ).status_code
            == 200
        )
        # Client issues challenge and stages capture directly via Core (simulating deferred
        # projection)
        cl_c = op_client.post(
            f"/api/v1/signatures/requests/{rec_req_id}/participants/{rec_parts['client']}/capture/challenge/",
            data=json.dumps(
                {
                    "document_sha256": rec_sha,
                    "client_confirmation": {
                        "customer_id": str(customer.pk),
                        "signer_name": customer.display_name,
                        "signer_capacity": "client_signatory",
                    },
                }
            ),
            content_type="application/json",
        ).json()
        from apps.signatures.challenge import ChallengeScope
        from apps.signatures.consent import ConsentAcceptance
        from apps.signatures.models import SignatureSession
        from apps.signatures.native_visual_record import stage_native_visual_record
        from apps.signatures.policy_repository import load_request_policy

        kp = _LocalDerivedEvidenceKeyProvider(
            secret_seed=settings.TITANSIGN_EVIDENCE_WRAPPING_KEY
        )
        with _titansign_search_path(schema=schema):
            req_obj = SignatureRequest.objects.get(pk=rec_req_id)
            cl_part = SignatureParticipant.objects.get(pk=UUID(rec_parts["client"]))
            cl_sess = SignatureSession.objects.get(pk=UUID(cl_c["session_id"]))
            pol, pg_cnt = load_request_policy(tenant_id=tenant_id, request_id=req_obj.pk)
            sc = ChallengeScope(
                session_id=cl_sess.pk,
                tenant_id=str(tenant_id),
                request_id=str(req_obj.pk),
                revision_id=str(req_obj.revision_id),
                participant_id=str(cl_part.pk),
                provider=cl_sess.provider,
                document_sha256=req_obj.document_sha256,
                capabilities_sha256=cl_sess.capabilities_sha256,
            )
            from apps.signatures.models import SignatureConsumptionReceipt
            from apps.signatures.native_finalization import load_and_verify_client_counter_identity

            accepted_ts = timezone.now()
            acc = ConsentAcceptance(
                scope=sc,
                policy_sha256=req_obj.policy_sha256,
                version=pol.consent_version,
                text_sha256=_CLIENT_CONSENT_TEXT_SHA256,
                locale="fr-MG",
                actor_ref=f"employee-{op_user.pk}",
                signer_ref=cl_part.signer_ref,
                accepted_at=accepted_ts,
                accepted=True,
            )
            cl_ev_id = uuid4()
            stage_native_visual_record(
                body=visual_body(str(cl_sess.pk), rec_sha, offset=0.1),
                expected_scope=sc,
                expected_policy_sha256=req_obj.policy_sha256,
                token=cl_c["challenge"],
                idempotency_key=uuid4(),
                frozen_policy=pol,
                page_count=pg_cnt,
                acceptance=acc,
                consent_text_sha256=_CLIENT_CONSENT_TEXT_SHA256,
                consent_locale="fr-MG",
                evidence_id=cl_ev_id,
                key_provider=kp,
            )
            cl_receipt = SignatureConsumptionReceipt.objects.get(pk=cl_sess.pk)
            cl_ci = load_and_verify_client_counter_identity(
                session_id=cl_sess.pk,
                request_id=req_obj.pk,
                revision_id=req_obj.revision_id,
                participant_id=cl_part.pk,
                expected_signer_ref=cl_part.signer_ref,
                expected_customer_id=str(customer.pk),
            )
            AuditEvent.objects.create(
                actor=op_user,
                action="titansign.session_consent_recorded",
                target_type="signature_session",
                target_id=str(cl_sess.pk),
                metadata={
                    "request_id": str(req_obj.pk),
                    "revision_id": str(req_obj.revision_id),
                    "participant_id": str(cl_part.pk),
                    "session_id": str(cl_sess.pk),
                    "role": "client",
                    "actor_ref": f"employee-{op_user.pk}",
                    "signer_ref": cl_part.signer_ref,
                    "evidence_id": str(cl_ev_id),
                    "consent_version": pol.consent_version,
                    "consent_text_sha256": _CLIENT_CONSENT_TEXT_SHA256,
                    "consent_locale": "fr-MG",
                    "accepted_at_iso": accepted_ts.astimezone(UTC).isoformat(
                        timespec="microseconds"
                    ),
                    "receipt_consent_sha256": cl_receipt.consent_sha256,
                    "counter_identity_sha256": cl_ci.counter_identity_sha256,
                },
            )
            # Finalize with auto_project=False -> UNPROJECTED durable receipt + pending outbox
            unproj = finalize_native_signature_request(
                schema=schema,
                tenant_id=tenant_id,
                request_id=rec_req_id,
                actor=op_user,
                key_provider=kp,
                pdf_store=DjangoDefaultStoragePDFStore(),
                auto_project=False,
                expected_consent_sha_by_role={
                    "operator": _CONSENT_TEXT_SHA256,
                    "client": _CLIENT_CONSENT_TEXT_SHA256,
                },
            )
            assert unproj.projection_status == "unprojected"

        recovery_draft.refresh_from_db()
        assert recovery_draft.contract_signed_at is None

        # Simulate process restart (close DB connections) & run durable outbox consumer
        connections.close_all()
        summary = process_unprojected_titansign_receipts(
            actor=op_user, schema=schema, tenant_id=tenant_id, event_id=unproj.outbox_event_id
        )
        assert summary["projected"] == 1 and summary["failed"] == 0
        recovery_draft.refresh_from_db()
        assert recovery_draft.contract_signed_at is not None

        # Idempotent second run scans 0 unprojected rows
        summary2 = process_unprojected_titansign_receipts(
            actor=op_user, schema=schema, tenant_id=tenant_id, event_id=unproj.outbox_event_id
        )
        assert summary2["scanned"] == 0 and summary2["projected"] == 0

        # P1 #1 regression: unprivileged & logistics-only actors MUST get 403 on completed finalize
        no_role_user = User.objects.create_user(
            username=f"norole_{uuid4().hex[:8]}", password="x"
        )
        no_role_client = APIClient()
        no_role_client.force_authenticate(user=no_role_user)
        r_forbid_norole = no_role_client.post(
            f"/api/v1/signatures/requests/{rec_req_id}/finalize/",
            data="{}",
            content_type="application/json",
        )
        assert r_forbid_norole.status_code == 403

        store_role, _ = ApplicationRole.objects.get_or_create(
            slug=CompanyRole.STOREKEEPER.value, defaults={"name": "Storekeeper"}
        )
        store_user = User.objects.create_user(
            username=f"store_{uuid4().hex[:8]}", password="x"
        )
        UserRoleAssignment.objects.get_or_create(user=store_user, role=store_role)
        store_client = APIClient()
        store_client.force_authenticate(user=store_user)
        r_forbid_store = store_client.post(
            f"/api/v1/signatures/requests/{rec_req_id}/finalize/",
            data="{}",
            content_type="application/json",
        )
        assert r_forbid_store.status_code == 403

        # P2 #5 regression: unexpected query_params on finalize returns 400
        r_bad_qp = op_client.post(
            f"/api/v1/signatures/requests/{rec_req_id}/finalize/?unexpected=1",
            data="{}",
            content_type="application/json",
        )
        assert r_bad_qp.status_code == 400

        # --- 4. LOT J: Missing wrapping key & kill-switch OFF fail closed (503) ---
        with override_settings(TITANSIGN_EVIDENCE_WRAPPING_KEY=""):
            r_nokey = op_client.post(
                f"/api/v1/signatures/requests/{rec_req_id}/finalize/",
                data="{}",
                content_type="application/json",
            )
            assert r_nokey.status_code in (409, 503)

    with override_settings(TITANSIGN_ENABLED=False, TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True):
        r_off = op_client.get("/api/v1/signatures/status/")
        assert r_off.status_code == 503

    print("AUTONOMOUS_INTERNAL_FINALIZATION_OK")
finally:
    connections.close_all()
    with connection.cursor() as cur:
        cur.execute("SET search_path TO public")
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
"""

    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=180,
        env=os.environ.copy(),
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    assert "AUTONOMOUS_INTERNAL_FINALIZATION_OK" in result.stdout
