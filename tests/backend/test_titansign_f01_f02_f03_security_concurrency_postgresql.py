"""Real PostgreSQL security & concurrency qualification for F01, F02, and F03.

Qualifies on real PostgreSQL 17/18 + Django runtime (zero mocked core, zero artificial delays):
- F01: Immutable consent verification at finalization (mandatory expected_consent_sha_by_role,
  frozen policy consent_version check, recomputed consent_fingerprint & receipt.fingerprint
  equality, refusal of missing/divergent/tampered consent proofs, capture-time check preserved).
- F02: Durable counter-assisted client signer identity bound to session, consent, evidence,
  and final PDF (authorized representative whose name differs from customer display_name with
  French accents preserved via WinAnsiEncoding, explicit counter-assisted level never claiming
  independent auth or QES, fail-closed refusal on tampered/missing counter identity).
- F03: Canonical global lock order (Draft -> Document -> Request -> Participant -> Session)
  under real multi-threaded PostgreSQL contention with threading.Barrier(2):
  1) Final participant submit vs explicit POST /finalize/ (0 deadlocks 40P01)
  2) Final participant submit vs invalidate_obsolete (0 deadlocks 40P01, strict serialization)
  3) Explicit POST /finalize/ vs process_unprojected_titansign_receipts (0 deadlocks 40P01)
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest


def test_f01_f02_f03_consent_identity_and_lock_order_concurrency_postgresql():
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
import threading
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

schema = "ts_f0123_" + uuid4().hex[:12]
tenant_id = uuid4()
media_dir = tempfile.mkdtemp(prefix="ergon_ts_f0123_media_")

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
from django.core.files.storage import FileSystemStorage
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

import apps.signatures.erp_runtime_gateway as erp_rt_gw
import django.core.files.storage as dj_storage
from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.identity.roles import CompanyRole
from apps.reservations.models import ReservationDraft, ReservationDraftStatus
from apps.signatures.challenge import ChallengeScope
from apps.signatures.consent import ConsentAcceptance
from apps.signatures.erp_runtime_gateway import (
    DjangoDefaultStoragePDFStore,
    _CLIENT_CONSENT_TEXT_SHA256,
    _CONSENT_TEXT_SHA256,
    _LocalDerivedEvidenceKeyProvider,
    _titansign_search_path,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.management.commands.process_titansign_outbox import (
    process_unprojected_titansign_receipts,
)
from apps.signatures.models import (
    SignatureConsumptionReceipt,
    SignatureParticipant,
    SignatureRequest,
    SignatureSession,
)
from apps.signatures.native_finalization import (
    CLIENT_IDENTIFICATION_LEVEL,
    finalize_native_signature_request,
    load_and_verify_client_counter_identity,
)
from apps.signatures.native_visual_record import stage_native_visual_record
from apps.signatures.policy_repository import load_request_policy


def make_pdf(title: str) -> bytes:
    w = PdfWriter()
    w.add_blank_page(width=595, height=842)
    w.add_metadata({"/Title": title})
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def visual_body(session_id: str, doc_sha: str, dx: float = 0.0) -> bytes:
    return json.dumps(
        {
            "version": "titansign-visual-v1",
            "session_id": session_id,
            "document_sha256": doc_sha,
            "strokes": [
                [{"x": round(0.15 + dx, 3), "y": 0.3}, {"x": round(0.75 + dx, 3), "y": 0.65}]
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

    call_command("migrate_titansign", schema=schema, create_schema=True, verbosity=0)

    iso_storage = FileSystemStorage(location=media_dir)
    dj_storage.default_storage = iso_storage
    erp_rt_gw.default_storage = iso_storage

    User = get_user_model()
    mgr_role, _ = ApplicationRole.objects.get_or_create(
        slug=CompanyRole.OWNER_MANAGER.value, defaults={"name": "Owner Manager"}
    )
    op_user = User.objects.create_user(username=f"f0123_op_{uuid4().hex[:8]}", password="x")
    rev_user = User.objects.create_user(username=f"f0123_rev_{uuid4().hex[:8]}", password="x")
    UserRoleAssignment.objects.get_or_create(user=op_user, role=mgr_role)
    UserRoleAssignment.objects.get_or_create(user=rev_user, role=mgr_role)

    company_name = "Société Ergon Événements SARL"
    rep_name = "Élodie Rasoamanana-Andria"
    customer = Customer.objects.create(
        display_name=company_name,
        phone="+261340008811",
        email=f"ergon-f0123-{uuid4().hex[:6]}@ergon.test",
        created_by=op_user,
        updated_by=op_user,
    )

    with connection.cursor() as cur:
        cur.execute("SET synchronous_commit TO on")

    def make_client(user=op_user):
        c = APIClient()
        c.force_authenticate(user=user)
        return c

    def seed_titan_contract(label: str):
        now = timezone.now()
        draft = ReservationDraft.objects.create(
            customer=customer,
            notes=f"F0123 {label}",
            start_at=now + timedelta(days=30),
            end_at=now + timedelta(days=31),
            status=ReservationDraftStatus.DRAFT,
            subtotal_amount=Decimal("500000"),
            total_amount=Decimal("500000"),
            required_deposit_amount=Decimal("250000"),
            created_by=op_user,
            updated_by=op_user,
        )
        pdf_bytes = make_pdf(f"Contract {label}")
        rel_path = f"documents/f0123_{label}_{uuid4().hex[:6]}.pdf"
        iso_storage.save(rel_path, ContentFile(pdf_bytes))
        doc = DocumentInstance.objects.create(
            business_scope="titan",
            document_type="material_contract",
            template_key="titan.material_contract.v1",
            template_version="1.0",
            template_label="Contrat Titan",
            template_status="active",
            template_source_kind="html",
            template_source_reference="ref",
            template_path="tpl.html",
            template_preview_path="prev.html",
            template_validated_by_client=True,
            reservation_public_reference=f"REF-{label}-{uuid4().hex[:4]}",
            reservation_status="draft",
            customer_display_name=customer.display_name,
            status=DocumentInstanceStatus.ISSUED,
            customer=customer,
            reservation_draft=draft,
            document_reference=f"CTR-{label}-{uuid4().hex[:6]}",
            pdf_storage_path=rel_path,
            pdf_generated_at=now,
            pdf_content_checksum=sha256(pdf_bytes).hexdigest(),
        )
        return draft, doc

    def issue_and_stage_operator(client, draft, doc):
        r_iss = client.post(
            "/api/v1/signatures/requests/issue/",
            data=json.dumps(
                {
                    "activity": "titan",
                    "dossier_id": str(draft.pk),
                    "document_id": str(doc.pk),
                }
            ),
            content_type="application/json",
        )
        assert r_iss.status_code == 201, r_iss.content
        req_id = UUID(r_iss.json()["request_id"])
        rev_id = UUID(r_iss.json()["revision_id"])
        doc_sha = r_iss.json()["document_sha256"]
        with _titansign_search_path(schema=schema):
            parts = {
                p.role: str(p.pk)
                for p in SignatureParticipant.objects.filter(request_id=req_id).order_by(
                    "position"
                )
            }
        r_op_ch = client.post(
            f"/api/v1/signatures/requests/{req_id}/participants/{parts['operator']}"
            "/capture/challenge/",
            data=json.dumps({"document_sha256": doc_sha}),
            content_type="application/json",
        )
        assert r_op_ch.status_code == 201, r_op_ch.content
        op_ch = r_op_ch.json()
        r_op_sub = client.post(
            f"/api/v1/signatures/sessions/{op_ch['session_id']}/capture/submit/",
            data=visual_body(op_ch["session_id"], doc_sha),
            content_type="application/json",
            HTTP_X_TITANSIGN_CHALLENGE=op_ch["challenge"],
            HTTP_X_TITANSIGN_CONSENT_SHA256=op_ch["consent_sha256"],
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )
        assert r_op_sub.status_code == 200, r_op_sub.content
        return req_id, rev_id, doc_sha, parts, op_ch["session_id"]

    wrapping_key = "ergon-f0123-security-concurrency-key-0123456789abcdef0123456789"
    kp = _LocalDerivedEvidenceKeyProvider(secret_seed=wrapping_key)

    with override_settings(
        TITANSIGN_ENABLED=True,
        TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True,
        TITANSIGN_PAPER_SCAN_ENABLED=True,
        TITANSIGN_OPERATIONAL_FREEZE_ENABLED=True,
        TITANSIGN_EVIDENCE_WRAPPING_KEY=wrapping_key,
    ):
        api = make_client()

        # =====================================================================
        # 1. F02 POSITIVE: Authorized representative with accented name != company
        # =====================================================================
        d_f02, doc_f02 = seed_titan_contract("F02-REP")
        req_f02, rev_f02, sha_f02, parts_f02, _ = issue_and_stage_operator(api, d_f02, doc_f02)

        r_cl_ch = api.post(
            f"/api/v1/signatures/requests/{req_f02}/participants/{parts_f02['client']}"
            "/capture/challenge/",
            data=json.dumps(
                {
                    "document_sha256": sha_f02,
                    "client_confirmation": {
                        "customer_id": str(customer.pk),
                        "signer_name": rep_name,
                        "signer_capacity": "authorized_representative",
                    },
                }
            ),
            content_type="application/json",
        )
        assert r_cl_ch.status_code == 201, r_cl_ch.content
        cl_ch = r_cl_ch.json()

        # Verify capture-time wrong consent header is still refused (400)
        r_bad_cap = api.post(
            f"/api/v1/signatures/sessions/{cl_ch['session_id']}/capture/submit/",
            data=visual_body(cl_ch["session_id"], sha_f02, dx=0.05),
            content_type="application/json",
            HTTP_X_TITANSIGN_CHALLENGE=cl_ch["challenge"],
            HTTP_X_TITANSIGN_CONSENT_SHA256="f" * 64,
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )
        assert r_bad_cap.status_code == 400

        # P2 #2: A different authorized employee MUST NOT submit op_user's counter session (403)
        other_api = make_client(user=rev_user)
        r_other_op = other_api.post(
            f"/api/v1/signatures/sessions/{cl_ch['session_id']}/capture/submit/",
            data=visual_body(cl_ch["session_id"], sha_f02, dx=0.05),
            content_type="application/json",
            HTTP_X_TITANSIGN_CHALLENGE=cl_ch["challenge"],
            HTTP_X_TITANSIGN_CONSENT_SHA256=cl_ch["consent_sha256"],
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )
        assert r_other_op.status_code == 403

        # Valid client representative submit -> autonomous finalization & projection
        r_cl_sub = api.post(
            f"/api/v1/signatures/sessions/{cl_ch['session_id']}/capture/submit/",
            data=visual_body(cl_ch["session_id"], sha_f02, dx=0.05),
            content_type="application/json",
            HTTP_X_TITANSIGN_CHALLENGE=cl_ch["challenge"],
            HTTP_X_TITANSIGN_CONSENT_SHA256=cl_ch["consent_sha256"],
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )
        assert r_cl_sub.status_code == 200, r_cl_sub.content
        assert r_cl_sub.json()["state"] == "completed"
        assert r_cl_sub.json()["finalization"]["projection_status"] == "projected"

        # Verify all 7 F02 traceability fields in durable AuditEvents
        ev_issued = AuditEvent.objects.get(
            action="titansign.client_counter_session_issued",
            target_id=cl_ch["session_id"],
        )
        ev_consent = AuditEvent.objects.get(
            action="titansign.session_consent_recorded",
            target_id=cl_ch["session_id"],
        )
        ev_final = AuditEvent.objects.get(
            action="titansign.native_finalization_completed",
            target_id=str(req_f02),
        )
        assert ev_issued.metadata["client_customer_id"] == str(customer.pk)
        assert ev_issued.metadata["client_customer_display_name"] == company_name
        assert ev_issued.metadata["client_signer_name"] == rep_name
        assert ev_issued.metadata["client_signer_capacity"] == "authorized_representative"
        assert ev_issued.metadata["assisted_by_actor_ref"] == f"employee-{op_user.pk}"
        assert ev_issued.metadata["identification_level"] == CLIENT_IDENTIFICATION_LEVEL
        assert ev_issued.metadata["request_id"] == str(req_f02)
        assert ev_issued.metadata["revision_id"] == str(rev_f02)
        assert ev_issued.metadata["session_id"] == cl_ch["session_id"]
        assert (
            ev_consent.metadata["counter_identity_sha256"]
            == ev_issued.metadata["counter_identity_sha256"]
        )
        client_fin_entry = next(
            e for e in ev_final.metadata["participants"] if e["role"] == "client"
        )
        assert client_fin_entry["client_signer_name"] == rep_name
        assert client_fin_entry["client_signer_capacity"] == "authorized_representative"
        assert client_fin_entry["client_customer_display_name"] == company_name
        assert client_fin_entry["identification_level"] == CLIENT_IDENTIFICATION_LEVEL

        # Download final PDF via HTTP and verify accented representative name + capacity
        r_pdf = api.get(
            f"/api/v1/signatures/requests/{req_f02}/pdf/signed/",
            HTTP_ACCEPT="application/pdf",
        )
        assert r_pdf.status_code == 200
        pdf_text = PdfReader(io.BytesIO(r_pdf.content)).pages[0].extract_text()
        assert rep_name in pdf_text, f"Missing representative name in PDF: {pdf_text!r}"
        assert "Représentant autorisé" in pdf_text, pdf_text
        assert company_name in pdf_text, pdf_text
        assert "Assisté au comptoir" in pdf_text, pdf_text
        assert "Signature visuelle interne" in pdf_text, pdf_text
        # Verify full UTC timestamp preserved without right-truncation (P2 #3)
        assert pdf_text.rstrip().endswith("Z"), f"Timestamp clipped in PDF: {pdf_text!r}"
        assert "QES" not in pdf_text and "PAdES" not in pdf_text

        # =====================================================================
        # 2. F01 & F02 NEGATIVES: Tampered/missing consent & tampered identity
        # =====================================================================
        d_neg, doc_neg = seed_titan_contract("F01-F02-NEG")
        req_neg, _, sha_neg, parts_neg, op_sess_neg = issue_and_stage_operator(
            api, d_neg, doc_neg
        )
        r_cl_neg = api.post(
            f"/api/v1/signatures/requests/{req_neg}/participants/{parts_neg['client']}"
            "/capture/challenge/",
            data=json.dumps(
                {
                    "document_sha256": sha_neg,
                    "client_confirmation": {
                        "customer_id": str(customer.pk),
                        "signer_name": rep_name,
                        "signer_capacity": "legal_representative",
                    },
                }
            ),
            content_type="application/json",
        )
        assert r_cl_neg.status_code == 201
        cl_neg = r_cl_neg.json()

        # F02 negative: tampering client_signer_name in AuditEvent MUST make submit fail closed
        ev_tamper = AuditEvent.objects.get(
            action="titansign.client_counter_session_issued",
            target_id=cl_neg["session_id"],
        )
        orig_meta = dict(ev_tamper.metadata)
        ev_tamper.metadata = {**orig_meta, "client_signer_name": "Imposteur Modifié"}
        ev_tamper.save(update_fields=["metadata"])
        r_tamper_sub = api.post(
            f"/api/v1/signatures/sessions/{cl_neg['session_id']}/capture/submit/",
            data=visual_body(cl_neg["session_id"], sha_neg, dx=0.05),
            content_type="application/json",
            HTTP_X_TITANSIGN_CHALLENGE=cl_neg["challenge"],
            HTTP_X_TITANSIGN_CONSENT_SHA256=cl_neg["consent_sha256"],
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )
        assert r_tamper_sub.status_code == 403
        # Restore valid metadata and stage client directly (without auto-finalize) to test F01
        ev_tamper.metadata = orig_meta
        ev_tamper.save(update_fields=["metadata"])

        with _titansign_search_path(schema=schema):
            with transaction.atomic():
                req_obj = SignatureRequest.objects.get(pk=req_neg)
                cl_part = SignatureParticipant.objects.get(pk=UUID(parts_neg["client"]))
                cl_sess = SignatureSession.objects.get(pk=UUID(cl_neg["session_id"]))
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
                acc_ts = timezone.now()
                acc = ConsentAcceptance(
                    scope=sc,
                    policy_sha256=req_obj.policy_sha256,
                    version=pol.consent_version,
                    text_sha256=_CLIENT_CONSENT_TEXT_SHA256,
                    locale="fr-MG",
                    actor_ref=f"employee-{op_user.pk}",
                    signer_ref=cl_part.signer_ref,
                    accepted_at=acc_ts,
                    accepted=True,
                )
                cl_ev_id = uuid4()
                stage_native_visual_record(
                    body=visual_body(str(cl_sess.pk), sha_neg, dx=0.05),
                    expected_scope=sc,
                    expected_policy_sha256=req_obj.policy_sha256,
                    token=cl_neg["challenge"],
                    idempotency_key=uuid4(),
                    frozen_policy=pol,
                    page_count=pg_cnt,
                    acceptance=acc,
                    consent_text_sha256=_CLIENT_CONSENT_TEXT_SHA256,
                    consent_locale="fr-MG",
                    evidence_id=cl_ev_id,
                    key_provider=kp,
                )
                cl_rcpt = SignatureConsumptionReceipt.objects.get(pk=cl_sess.pk)
                cl_ci = load_and_verify_client_counter_identity(
                    session_id=cl_sess.pk,
                    request_id=req_obj.pk,
                    revision_id=req_obj.revision_id,
                    participant_id=cl_part.pk,
                    expected_signer_ref=cl_part.signer_ref,
                    expected_customer_id=str(customer.pk),
                )
                cl_consent_ev = AuditEvent.objects.create(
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
                        "accepted_at_iso": acc_ts.astimezone(UTC).isoformat(
                            timespec="microseconds"
                        ),
                        "receipt_consent_sha256": cl_rcpt.consent_sha256,
                        "counter_identity_sha256": cl_ci.counter_identity_sha256,
                    },
                )

        # F01 neg 1: expected_consent_sha_by_role=None MUST fail closed
        for bad_map in (
            None,
            {"operator": _CONSENT_TEXT_SHA256},
            {"operator": "0" * 64, "client": _CLIENT_CONSENT_TEXT_SHA256},
            {"operator": _CONSENT_TEXT_SHA256, "client": "1" * 64},
        ):
            with _titansign_search_path(schema=schema):
                try:
                    finalize_native_signature_request(
                        schema=schema,
                        tenant_id=tenant_id,
                        request_id=req_neg,
                        actor=op_user,
                        key_provider=kp,
                        pdf_store=DjangoDefaultStoragePDFStore(),
                        auto_project=True,
                        expected_consent_sha_by_role=bad_map,
                    )
                except SignatureLifecycleError as exc:
                    assert exc.code == "signature_consent_required", exc.code
                else:
                    raise AssertionError(f"Expected consent refusal for {bad_map!r}")

        # F01 neg 2: tampered AuditEvent consent_version / accepted_at_iso / actor_ref -> refused!
        orig_cl_meta = dict(cl_consent_ev.metadata)
        for mutation, expected_err in (
            ({"consent_version": "v99"}, "signature_consent_required"),
            ({"accepted_at_iso": "2020-01-01T00:00:00.000000+00:00"}, "signature_consent_required"),
            ({"actor_ref": "employee-999999"}, "signature_employee_access_denied"),
            ({"consent_text_sha256": "a" * 64}, "signature_consent_required"),
        ):
            cl_consent_ev.metadata = {**orig_cl_meta, **mutation}
            cl_consent_ev.save(update_fields=["metadata"])
            with _titansign_search_path(schema=schema):
                try:
                    finalize_native_signature_request(
                        schema=schema,
                        tenant_id=tenant_id,
                        request_id=req_neg,
                        actor=op_user,
                        key_provider=kp,
                        pdf_store=DjangoDefaultStoragePDFStore(),
                        auto_project=True,
                        expected_consent_sha_by_role={
                            "operator": _CONSENT_TEXT_SHA256,
                            "client": _CLIENT_CONSENT_TEXT_SHA256,
                        },
                    )
                except SignatureLifecycleError as exc:
                    assert exc.code == expected_err, (mutation, exc.code)
                else:
                    raise AssertionError(f"Expected consent refusal for {mutation!r}")
        cl_consent_ev.metadata = orig_cl_meta
        cl_consent_ev.save(update_fields=["metadata"])

        # F02 neg 2: tampered counter_identity at finalization MUST fail closed
        ev_tamper.metadata = {**orig_meta, "client_signer_capacity": "client_signatory"}
        ev_tamper.save(update_fields=["metadata"])
        with _titansign_search_path(schema=schema):
            try:
                finalize_native_signature_request(
                    schema=schema,
                    tenant_id=tenant_id,
                    request_id=req_neg,
                    actor=op_user,
                    key_provider=kp,
                    pdf_store=DjangoDefaultStoragePDFStore(),
                    auto_project=True,
                    expected_consent_sha_by_role={
                        "operator": _CONSENT_TEXT_SHA256,
                        "client": _CLIENT_CONSENT_TEXT_SHA256,
                    },
                )
            except SignatureLifecycleError as exc:
                assert exc.code == "signature_employee_access_denied", exc.code
            else:
                raise AssertionError("Expected F02 counter identity refusal at finalize")
        ev_tamper.metadata = orig_meta
        ev_tamper.save(update_fields=["metadata"])

        # Restore -> explicit HTTP /finalize/ succeeds cleanly!
        r_fin_ok = api.post(
            f"/api/v1/signatures/requests/{req_neg}/finalize/",
            data="{}",
            content_type="application/json",
        )
        assert r_fin_ok.status_code == 200, r_fin_ok.content
        assert r_fin_ok.json()["projection_status"] == "projected"

        # =====================================================================
        # 3. F03 REAL POSTGRESQL MULTI-THREAD CONCURRENCY (ZERO 40P01 DEADLOCKS)
        # =====================================================================
        def assert_no_deadlock(errors):
            for err in errors:
                msg = str(err).lower()
                assert "deadlock" not in msg and "40p01" not in msg, f"PG DEADLOCK: {err!r}"

        # Race 1: Final participant submit() vs explicit POST /finalize/ (Barrier(2))
        d_r1, doc_r1 = seed_titan_contract("F03-RACE1")
        req_r1, _, sha_r1, parts_r1, _ = issue_and_stage_operator(api, d_r1, doc_r1)
        r_cl_r1 = api.post(
            f"/api/v1/signatures/requests/{req_r1}/participants/{parts_r1['client']}"
            "/capture/challenge/",
            data=json.dumps(
                {
                    "document_sha256": sha_r1,
                    "client_confirmation": {
                        "customer_id": str(customer.pk),
                        "signer_name": rep_name,
                        "signer_capacity": "authorized_representative",
                    },
                }
            ),
            content_type="application/json",
        )
        assert r_cl_r1.status_code == 201
        cl_r1 = r_cl_r1.json()
        b1 = threading.Barrier(2)
        res1, err1 = {}, []

        def t_submit_r1():
            try:
                c = make_client()
                b1.wait(timeout=15)
                resp = c.post(
                    f"/api/v1/signatures/sessions/{cl_r1['session_id']}/capture/submit/",
                    data=visual_body(cl_r1["session_id"], sha_r1, dx=0.04),
                    content_type="application/json",
                    HTTP_X_TITANSIGN_CHALLENGE=cl_r1["challenge"],
                    HTTP_X_TITANSIGN_CONSENT_SHA256=cl_r1["consent_sha256"],
                    HTTP_IDEMPOTENCY_KEY=str(uuid4()),
                )
                res1["submit"] = resp.status_code
            except Exception as exc:
                err1.append(exc)
            finally:
                connections.close_all()

        def t_finalize_r1():
            try:
                c = make_client()
                b1.wait(timeout=15)
                resp = c.post(
                    f"/api/v1/signatures/requests/{req_r1}/finalize/",
                    data="{}",
                    content_type="application/json",
                )
                res1["finalize"] = resp.status_code
            except Exception as exc:
                err1.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=t_submit_r1), threading.Thread(target=t_finalize_r1)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            assert not t.is_alive()
        assert_no_deadlock(err1)
        assert not err1, err1
        assert res1["submit"] == 200, res1
        assert res1["finalize"] in (200, 409), res1
        d_r1.refresh_from_db()
        assert d_r1.contract_signed_at is not None

        # Race 2: Final participant submit() vs real invalidate_obsolete (real newer revision!)
        d_r2, doc_r2 = seed_titan_contract("F03-RACE2")
        req_r2, rev_r2, sha_r2, parts_r2, _ = issue_and_stage_operator(api, d_r2, doc_r2)
        r_cl_r2 = api.post(
            f"/api/v1/signatures/requests/{req_r2}/participants/{parts_r2['client']}"
            "/capture/challenge/",
            data=json.dumps(
                {
                    "document_sha256": sha_r2,
                    "client_confirmation": {
                        "customer_id": str(customer.pk),
                        "signer_name": rep_name,
                        "signer_capacity": "authorized_representative",
                    },
                }
            ),
            content_type="application/json",
        )
        assert r_cl_r2.status_code == 201
        cl_r2 = r_cl_r2.json()

        # Issue a genuine newer contract document & revision in the SAME family on d_r2
        now_r2 = timezone.now()
        new_pdf_r2 = make_pdf("Contract F03-RACE2-NEWER")
        new_rel_r2 = f"documents/f0123_r2_new_{uuid4().hex[:6]}.pdf"
        iso_storage.save(new_rel_r2, ContentFile(new_pdf_r2))
        doc_r2_new = DocumentInstance.objects.create(
            business_scope="titan",
            document_type="material_contract",
            template_key="titan.material_contract.v1",
            template_version="1.0",
            template_label="Contrat Titan",
            template_status="active",
            template_source_kind="html",
            template_source_reference="ref",
            template_path="tpl.html",
            template_preview_path="prev.html",
            template_validated_by_client=True,
            reservation_public_reference=f"REF-R2-NEW-{uuid4().hex[:4]}",
            reservation_status="draft",
            customer_display_name=customer.display_name,
            status=DocumentInstanceStatus.ISSUED,
            customer=customer,
            reservation_draft=d_r2,
            document_reference=f"CTR-R2-NEW-{uuid4().hex[:6]}",
            pdf_storage_path=new_rel_r2,
            pdf_generated_at=now_r2,
            pdf_content_checksum=sha256(new_pdf_r2).hexdigest(),
        )
        r_new_iss = api.post(
            "/api/v1/signatures/requests/issue/",
            data=json.dumps(
                {
                    "activity": "titan",
                    "dossier_id": str(d_r2.pk),
                    "document_id": str(doc_r2_new.pk),
                }
            ),
            content_type="application/json",
        )
        assert r_new_iss.status_code == 201, r_new_iss.content
        new_rev_r2 = r_new_iss.json()["revision_id"]

        b2 = threading.Barrier(2)
        res2, err2 = {}, []

        def t_submit_r2():
            try:
                c = make_client()
                b2.wait(timeout=15)
                resp = c.post(
                    f"/api/v1/signatures/sessions/{cl_r2['session_id']}/capture/submit/",
                    data=visual_body(cl_r2["session_id"], sha_r2, dx=0.06),
                    content_type="application/json",
                    HTTP_X_TITANSIGN_CHALLENGE=cl_r2["challenge"],
                    HTTP_X_TITANSIGN_CONSENT_SHA256=cl_r2["consent_sha256"],
                    HTTP_IDEMPOTENCY_KEY=str(uuid4()),
                )
                res2["submit"] = resp.status_code
            except Exception as exc:
                err2.append(exc)
            finally:
                connections.close_all()

        def t_invalidate_r2():
            try:
                c = make_client()
                b2.wait(timeout=15)
                resp = c.post(
                    "/api/v1/signatures/requests/invalidate-obsolete/",
                    data=json.dumps(
                        {
                            "activity": "titan",
                            "dossier_id": str(d_r2.pk),
                            "current_revision_id": new_rev_r2,
                            "superseded_revision_ids": [str(rev_r2)],
                        }
                    ),
                    content_type="application/json",
                )
                res2["invalidate"] = resp.status_code
            except Exception as exc:
                err2.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=t_submit_r2), threading.Thread(target=t_invalidate_r2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            assert not t.is_alive()
        assert_no_deadlock(err2)
        assert not err2, err2
        assert res2["invalidate"] == 200, res2
        with _titansign_search_path(schema=schema):
            final_state_r2 = SignatureRequest.objects.get(pk=req_r2).state
        d_r2.refresh_from_db()
        if final_state_r2 == "completed":
            assert d_r2.contract_signed_at is not None
        else:
            assert final_state_r2 == "cancelled", final_state_r2
            assert res2["submit"] in (403, 409), res2
            assert d_r2.contract_signed_at is None

        # Race 4: upload_paper_scan vs invalidate_obsolete (P1 #1 lock-order proof)
        d_r4, doc_r4 = seed_titan_contract("F03-RACE4")
        r_iss_r4 = api.post(
            "/api/v1/signatures/requests/issue/",
            data=json.dumps(
                {"activity": "titan", "dossier_id": str(d_r4.pk), "document_id": str(doc_r4.pk)}
            ),
            content_type="application/json",
        )
        assert r_iss_r4.status_code == 201
        req_r4 = UUID(r_iss_r4.json()["request_id"])
        rev_r4 = r_iss_r4.json()["revision_id"]
        new_pdf_r4 = make_pdf("Contract F03-RACE4-NEWER")
        new_rel_r4 = f"documents/f0123_r4_new_{uuid4().hex[:6]}.pdf"
        iso_storage.save(new_rel_r4, ContentFile(new_pdf_r4))
        doc_r4_new = DocumentInstance.objects.create(
            business_scope="titan",
            document_type="material_contract",
            template_key="titan.material_contract.v1",
            template_version="1.0",
            template_label="Contrat Titan",
            template_status="active",
            template_source_kind="html",
            template_source_reference="ref",
            template_path="tpl.html",
            template_preview_path="prev.html",
            template_validated_by_client=True,
            reservation_public_reference=f"REF-R4-NEW-{uuid4().hex[:4]}",
            reservation_status="draft",
            customer_display_name=customer.display_name,
            status=DocumentInstanceStatus.ISSUED,
            customer=customer,
            reservation_draft=d_r4,
            document_reference=f"CTR-R4-NEW-{uuid4().hex[:6]}",
            pdf_storage_path=new_rel_r4,
            pdf_generated_at=timezone.now(),
            pdf_content_checksum=sha256(new_pdf_r4).hexdigest(),
        )
        r_new_r4 = api.post(
            "/api/v1/signatures/requests/issue/",
            data=json.dumps(
                {
                    "activity": "titan",
                    "dossier_id": str(d_r4.pk),
                    "document_id": str(doc_r4_new.pk),
                }
            ),
            content_type="application/json",
        )
        assert r_new_r4.status_code == 201
        new_rev_r4 = r_new_r4.json()["revision_id"]
        scan_r4_bytes = make_pdf("Signed Scan R4")

        b4 = threading.Barrier(2)
        res4, err4 = {}, []

        def t_upload_r4():
            try:
                c = make_client()
                b4.wait(timeout=15)
                resp = c.post(
                    f"/api/v1/signatures/requests/{req_r4}/paper-scan/upload/",
                    data=scan_r4_bytes,
                    content_type="application/pdf",
                )
                res4["upload"] = resp.status_code
            except Exception as exc:
                err4.append(exc)
            finally:
                connections.close_all()

        def t_inv_r4():
            try:
                c = make_client()
                b4.wait(timeout=15)
                resp = c.post(
                    "/api/v1/signatures/requests/invalidate-obsolete/",
                    data=json.dumps(
                        {
                            "activity": "titan",
                            "dossier_id": str(d_r4.pk),
                            "current_revision_id": new_rev_r4,
                            "superseded_revision_ids": [rev_r4],
                        }
                    ),
                    content_type="application/json",
                )
                res4["invalidate"] = resp.status_code
            except Exception as exc:
                err4.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=t_upload_r4), threading.Thread(target=t_inv_r4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            assert not t.is_alive()
        assert_no_deadlock(err4)
        assert not err4, err4
        assert res4["invalidate"] == 200 and res4["upload"] in (201, 409), res4

        # Race 5: review_paper_scan vs idempotent upload_paper_scan replay (P1 #2 lock-order proof)
        d_r5, doc_r5 = seed_titan_contract("F03-RACE5")
        r_iss_r5 = api.post(
            "/api/v1/signatures/requests/issue/",
            data=json.dumps(
                {"activity": "titan", "dossier_id": str(d_r5.pk), "document_id": str(doc_r5.pk)}
            ),
            content_type="application/json",
        )
        assert r_iss_r5.status_code == 201
        req_r5 = UUID(r_iss_r5.json()["request_id"])
        scan_r5_bytes = make_pdf("Signed Scan R5")
        r_up_r5 = api.post(
            f"/api/v1/signatures/requests/{req_r5}/paper-scan/upload/",
            data=scan_r5_bytes,
            content_type="application/pdf",
        )
        assert r_up_r5.status_code == 201
        scan_r5_id = r_up_r5.json()["scan_id"]

        b5 = threading.Barrier(2)
        res5, err5 = {}, []

        def t_review_r5():
            try:
                c = make_client(user=rev_user)
                b5.wait(timeout=15)
                resp = c.post(
                    f"/api/v1/signatures/requests/{req_r5}/paper-scan/review/",
                    data=json.dumps(
                        {"scan_id": scan_r5_id, "decision": "approved", "note": "Race 5 OK"}
                    ),
                    content_type="application/json",
                )
                res5["review"] = resp.status_code
            except Exception as exc:
                err5.append(exc)
            finally:
                connections.close_all()

        def t_reupload_r5():
            try:
                c = make_client(user=op_user)
                b5.wait(timeout=15)
                resp = c.post(
                    f"/api/v1/signatures/requests/{req_r5}/paper-scan/upload/",
                    data=scan_r5_bytes,
                    content_type="application/pdf",
                )
                res5["reupload"] = resp.status_code
            except Exception as exc:
                err5.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=t_review_r5), threading.Thread(target=t_reupload_r5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            assert not t.is_alive()
        assert_no_deadlock(err5)
        assert not err5, err5
        assert res5["review"] == 200 and res5["reupload"] in (201, 409), res5
        d_r5.refresh_from_db()
        assert d_r5.contract_signed_at is not None

        # Race 3: Explicit POST /finalize/ vs process_unprojected_titansign_receipts (Barrier(2))
        d_r3, doc_r3 = seed_titan_contract("F03-RACE3")
        req_r3, _, sha_r3, parts_r3, _ = issue_and_stage_operator(api, d_r3, doc_r3)
        r_cl_r3 = api.post(
            f"/api/v1/signatures/requests/{req_r3}/participants/{parts_r3['client']}"
            "/capture/challenge/",
            data=json.dumps(
                {
                    "document_sha256": sha_r3,
                    "client_confirmation": {
                        "customer_id": str(customer.pk),
                        "signer_name": rep_name,
                        "signer_capacity": "client_signatory",
                    },
                }
            ),
            content_type="application/json",
        )
        assert r_cl_r3.status_code == 201
        cl_r3 = r_cl_r3.json()
        with _titansign_search_path(schema=schema):
            with transaction.atomic():
                req3_obj = SignatureRequest.objects.get(pk=req_r3)
                cl3_part = SignatureParticipant.objects.get(pk=UUID(parts_r3["client"]))
                cl3_sess = SignatureSession.objects.get(pk=UUID(cl_r3["session_id"]))
                pol3, pg3 = load_request_policy(tenant_id=tenant_id, request_id=req3_obj.pk)
                sc3 = ChallengeScope(
                    session_id=cl3_sess.pk,
                    tenant_id=str(tenant_id),
                    request_id=str(req3_obj.pk),
                    revision_id=str(req3_obj.revision_id),
                    participant_id=str(cl3_part.pk),
                    provider=cl3_sess.provider,
                    document_sha256=req3_obj.document_sha256,
                    capabilities_sha256=cl3_sess.capabilities_sha256,
                )
                acc3_ts = timezone.now()
                acc3 = ConsentAcceptance(
                    scope=sc3,
                    policy_sha256=req3_obj.policy_sha256,
                    version=pol3.consent_version,
                    text_sha256=_CLIENT_CONSENT_TEXT_SHA256,
                    locale="fr-MG",
                    actor_ref=f"employee-{op_user.pk}",
                    signer_ref=cl3_part.signer_ref,
                    accepted_at=acc3_ts,
                    accepted=True,
                )
                cl3_ev_id = uuid4()
                stage_native_visual_record(
                    body=visual_body(str(cl3_sess.pk), sha_r3, dx=0.07),
                    expected_scope=sc3,
                    expected_policy_sha256=req3_obj.policy_sha256,
                    token=cl_r3["challenge"],
                    idempotency_key=uuid4(),
                    frozen_policy=pol3,
                    page_count=pg3,
                    acceptance=acc3,
                    consent_text_sha256=_CLIENT_CONSENT_TEXT_SHA256,
                    consent_locale="fr-MG",
                    evidence_id=cl3_ev_id,
                    key_provider=kp,
                )
                cl3_rcpt = SignatureConsumptionReceipt.objects.get(pk=cl3_sess.pk)
                cl3_ci = load_and_verify_client_counter_identity(
                    session_id=cl3_sess.pk,
                    request_id=req3_obj.pk,
                    revision_id=req3_obj.revision_id,
                    participant_id=cl3_part.pk,
                    expected_signer_ref=cl3_part.signer_ref,
                    expected_customer_id=str(customer.pk),
                )
                AuditEvent.objects.create(
                    actor=op_user,
                    action="titansign.session_consent_recorded",
                    target_type="signature_session",
                    target_id=str(cl3_sess.pk),
                    metadata={
                        "request_id": str(req3_obj.pk),
                        "revision_id": str(req3_obj.revision_id),
                        "participant_id": str(cl3_part.pk),
                        "session_id": str(cl3_sess.pk),
                        "role": "client",
                        "actor_ref": f"employee-{op_user.pk}",
                        "signer_ref": cl3_part.signer_ref,
                        "evidence_id": str(cl3_ev_id),
                        "consent_version": pol3.consent_version,
                        "consent_text_sha256": _CLIENT_CONSENT_TEXT_SHA256,
                        "consent_locale": "fr-MG",
                        "accepted_at_iso": acc3_ts.astimezone(UTC).isoformat(
                            timespec="microseconds"
                        ),
                        "receipt_consent_sha256": cl3_rcpt.consent_sha256,
                        "counter_identity_sha256": cl3_ci.counter_identity_sha256,
                    },
                )
                unproj3 = finalize_native_signature_request(
                    schema=schema,
                    tenant_id=tenant_id,
                    request_id=req_r3,
                    actor=op_user,
                    key_provider=kp,
                    pdf_store=DjangoDefaultStoragePDFStore(),
                    auto_project=False,
                    expected_consent_sha_by_role={
                        "operator": _CONSENT_TEXT_SHA256,
                        "client": _CLIENT_CONSENT_TEXT_SHA256,
                    },
                )

        b3 = threading.Barrier(2)
        res3, err3 = {}, []

        def t_finalize_r3():
            try:
                c = make_client()
                b3.wait(timeout=15)
                resp = c.post(
                    f"/api/v1/signatures/requests/{req_r3}/finalize/",
                    data="{}",
                    content_type="application/json",
                )
                res3["finalize"] = resp.status_code
            except Exception as exc:
                err3.append(exc)
            finally:
                connections.close_all()

        def t_outbox_r3():
            try:
                b3.wait(timeout=15)
                res3["outbox"] = process_unprojected_titansign_receipts(
                    actor=op_user,
                    schema=schema,
                    tenant_id=tenant_id,
                    event_id=unproj3.outbox_event_id,
                )
            except Exception as exc:
                err3.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=t_finalize_r3), threading.Thread(target=t_outbox_r3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            assert not t.is_alive()
        assert_no_deadlock(err3)
        assert not err3, err3
        assert res3["finalize"] == 200, res3
        assert res3["outbox"]["projected"] == 1 and res3["outbox"]["failed"] == 0, res3
        d_r3.refresh_from_db()
        assert d_r3.contract_signed_at is not None

    print("F01_F02_F03_SECURITY_AND_CONCURRENCY_POSTGRESQL_OK")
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
    assert "F01_F02_F03_SECURITY_AND_CONCURRENCY_POSTGRESQL_OK" in result.stdout
