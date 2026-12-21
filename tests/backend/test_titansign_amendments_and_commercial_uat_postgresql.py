"""R02 Full Commercial UAT & LOT F Amendments (V1/V2/V3) via TitanSign on PostgreSQL.

Exercises the COMPLETE real ERP-SYNC + DEC-009 + TitanSign lifecycle for BOTH
Titan and Hahitantsoa on real PostgreSQL without synthetic receipts or mocks:
1. Create dossier.
2. Issue Proforma P1 -> modify & P2 -> modify & P3 -> select accepted proforma
   (confirm proforma is refused for signature).
3. Prepare bound Initial Contract V1 -> modify before signing -> invalidate
   obsolete TitanSign request on retired V1.
4. Autonomous internal visual signature (operator + client) on current V1 ->
   real visual final PDF -> manifest -> outbox -> ERP-SYNC projection
   creating real `ContractRevisionApplication(revision=1)` + `contract_signed_at`.
5. Deposit payment + availability revalidation + real confirmation.
6. Amendment V2 (`prepare_titan_signed_amendment` / `prepare_hahitantsoa_signed_amendment`):
   signed & applied via **autonomous internal visual signature** (`revision=2`).
7. Amendment V3 (same-amount item swap!): signed & applied via **independent
   TitanSign paper-scan upload & review** (`revision=3`, refusing self-review,
   original-PDF-as-scan, and obsolete revision; retaining V1 & V2 versions).
8. Final invoice, balance payment, preparation sheet, outbound `delivery_note`
   handover signed via TitanSign, return inventory validation & `return_note`
   handover signed via TitanSign (`shared.return_note.v1`), and final closeout!
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("pades", [False, True], ids=["visual-and-paper", "pades"])
def test_full_commercial_lifecycle_titan_and_hahitantsoa_postgresql(pades):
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
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

sys.path.insert(0, str(Path.cwd() / "backend"))
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"

import django
from django.conf import settings
from pypdf import PdfReader, PdfWriter

schema = "ts_r02_" + uuid4().hex[:14]
tenant_id = uuid4()
media_dir = tempfile.mkdtemp(prefix="ergon_ts_r02_media_")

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

from apps.billing.models import BillingInvoice, BillingInvoiceSourceKind, BillingInvoiceStatus
from apps.customers.models import Customer
from apps.documents.contract_hahitantsoa_amendment import prepare_hahitantsoa_signed_amendment
from apps.documents.contract_revision_binding import prepare_initial_contract_proposal
from apps.documents.contract_scan_review import review_paper_contract_scan
from apps.documents.contract_titan_amendment import prepare_titan_signed_amendment
from apps.documents.models import (
    ContractRevisionApplication,
    DocumentInstance,
    UploadedAttachment,
)
from apps.documents.pdf import DocumentPDFGenerator
from apps.documents.runtime import generate_document_instance_html
from apps.documents.services import (
    create_document_instance_from_hahitantsoa_event_draft,
    create_document_instance_from_reservation_draft,
    generate_document_instance_pdf,
)
from apps.hahitantsoa.closeout import closeout_hahitantsoa_event_draft
from apps.hahitantsoa.models import (
    HahitantsoaEventDraft,
    HahitantsoaEventDraftAmendmentRequestLine,
    HahitantsoaEventDraftLine,
)
from apps.hahitantsoa.services import (
    confirm_hahitantsoa_event_draft,
    create_hahitantsoa_event_draft_amendment_request,
)
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.identity.roles import CompanyRole
from apps.inventory.models import InventoryItem
from apps.inventory.services import (
    create_inventory_return_operation,
    get_current_inventory_stock,
    issue_delivery_note_stock,
    validate_inventory_return_operation,
)
from apps.logistics.models import (
    LogisticsEventStatus,
    LogisticsEventType,
    LogisticsOperationKind,
)
from apps.logistics.services import (
    add_item_line_to_logistics_event,
    create_delivery_note_from_handover_event,
    create_logistics_event,
    transition_logistics_event_status,
)
from apps.payments.models import PaymentKind, PaymentMethod
from apps.payments.services import record_confirmed_deposit
from apps.reservations.closeout import closeout_reservation_draft
from apps.reservations.confirmation import confirm_reservation_draft
from apps.reservations.models import ReservationDraft, ReservationDraftLine


class _PyPDFDeterministicGenerator(DocumentPDFGenerator):
    def generate_pdf(self, html_content: str) -> bytes:
        w = PdfWriter()
        w.add_blank_page(width=595, height=842)
        w.add_metadata({"/Title": sha256(html_content.encode("utf-8")).hexdigest()[:32]})
        buf = io.BytesIO()
        w.write(buf)
        return buf.getvalue()


def proposal_doc_id(prop) -> UUID:
    payload = json.loads(bytes(prop.canonical_content).decode("utf-8"))
    body = payload.get("content") if isinstance(payload.get("content"), dict) else payload
    return UUID(body["artifacts"]["identity"]["document_id"])


def make_distinct_scan_pdf(label: str) -> bytes:
    w = PdfWriter()
    w.add_blank_page(width=595, height=842)
    w.add_metadata({"/Title": f"PaperScan-{label}-{uuid4().hex[:8]}"})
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
                [{"x": round(0.12 + dx, 3), "y": 0.25}, {"x": round(0.72 + dx, 3), "y": 0.65}]
            ],
        },
        separators=(",", ":"),
    ).encode("ascii")


def sign_autonomously(op_client, *, activity, draft, doc, customer, event_id=None):
    issue_payload = {
        "activity": activity,
        "dossier_id": str(draft.pk),
        "document_id": str(doc.pk),
    }
    if event_id is not None:
        issue_payload["event_id"] = str(event_id)
    r_iss = op_client.post(
        "/api/v1/signatures/requests/issue/",
        data=json.dumps(issue_payload),
        content_type="application/json",
    )
    assert r_iss.status_code == 201, f"issue failed ({doc.template_key}): {r_iss.content}"
    req_id = r_iss.json()["request_id"]
    doc_sha = r_iss.json()["document_sha256"]

    # Query participants directly from context or models
    from apps.signatures.erp_runtime_gateway import _titansign_search_path
    from apps.signatures.models import SignatureParticipant

    with _titansign_search_path(schema=schema):
        parts = {
            p.role: str(p.pk)
            for p in SignatureParticipant.objects.filter(request_id=UUID(req_id)).order_by(
                "position"
            )
        }

    op_ch = op_client.post(
        f"/api/v1/signatures/requests/{req_id}/participants/{parts['operator']}/capture/challenge/",
        data=json.dumps({"document_sha256": doc_sha}),
        content_type="application/json",
    )
    assert op_ch.status_code == 201, op_ch.content
    op_ch_j = op_ch.json()
    r_op = op_client.post(
        f"/api/v1/signatures/sessions/{op_ch_j['session_id']}/capture/submit/",
        data=visual_body(op_ch_j["session_id"], doc_sha, 0.0),
        content_type="application/json",
        HTTP_X_TITANSIGN_CHALLENGE=op_ch_j["challenge"],
        HTTP_X_TITANSIGN_CONSENT_SHA256=op_ch_j["consent_sha256"],
        HTTP_IDEMPOTENCY_KEY=str(uuid4()),
    )
    assert r_op.status_code == 200 and r_op.json()["state"] == "staged", r_op.content

    cl_ch = op_client.post(
        f"/api/v1/signatures/requests/{req_id}/participants/{parts['client']}/capture/challenge/",
        data=json.dumps(
            {
                "document_sha256": doc_sha,
                "client_confirmation": {
                    "customer_id": str(customer.pk),
                    "signer_name": customer.display_name,
                    "signer_capacity": "client_signatory",
                },
            }
        ),
        content_type="application/json",
    )
    assert cl_ch.status_code == 201, cl_ch.content
    cl_ch_j = cl_ch.json()
    r_cl = op_client.post(
        f"/api/v1/signatures/sessions/{cl_ch_j['session_id']}/capture/submit/",
        data=visual_body(cl_ch_j["session_id"], doc_sha, 0.14),
        content_type="application/json",
        HTTP_X_TITANSIGN_CHALLENGE=cl_ch_j["challenge"],
        HTTP_X_TITANSIGN_CONSENT_SHA256=cl_ch_j["consent_sha256"],
        HTTP_IDEMPOTENCY_KEY=str(uuid4()),
    )
    assert r_cl.status_code == 200, r_cl.content
    body = r_cl.json()
    assert body["state"] == "completed"
    assert body["finalization"]["projection_status"] == "projected"
    return req_id, body["finalization"]


try:
    with connection.cursor() as cur:
        cur.execute("SET synchronous_commit TO off")
        cur.execute("SET search_path TO public")
        cur.execute("SELECT to_regclass('public.reservations_reservationdraft')")
        needs_migrate = cur.fetchone()[0] is None
    if needs_migrate:
        call_command("migrate", "--noinput", verbosity=0)

    call_command("migrate_titansign", schema=schema, create_schema=True, verbosity=0)

    # Bind local isolated FileSystemStorage to avoid polluting workspace media
    import apps.documents.runtime as doc_rt
    import django.core.files.storage as dj_storage

    iso_storage = FileSystemStorage(location=media_dir)
    doc_rt.default_storage = iso_storage
    dj_storage.default_storage = iso_storage
    import apps.signatures.erp_runtime_gateway as erp_rt_gw

    erp_rt_gw.default_storage = iso_storage

    User = get_user_model()
    comm_role, _ = ApplicationRole.objects.get_or_create(
        slug=CompanyRole.MANAGER.value, defaults={"name": "Manager"}
    )
    mgr_role, _ = ApplicationRole.objects.get_or_create(
        slug=CompanyRole.OWNER_MANAGER.value, defaults={"name": "Owner Manager"}
    )
    log_role, _ = ApplicationRole.objects.get_or_create(
        slug=CompanyRole.LOGISTICS_MANAGER.value, defaults={"name": "Logistics"}
    )
    fin_role, _ = ApplicationRole.objects.get_or_create(
        slug=CompanyRole.ACCOUNTANT.value, defaults={"name": "Accountant"}
    )
    op_user = User.objects.create_user(username=f"r02_op_{uuid4().hex[:8]}", password="x")
    rev_user = User.objects.create_user(username=f"r02_rev_{uuid4().hex[:8]}", password="x")
    for r in (comm_role, log_role, fin_role):
        UserRoleAssignment.objects.get_or_create(user=op_user, role=r)
    for r in (mgr_role, log_role, fin_role):
        UserRoleAssignment.objects.get_or_create(user=rev_user, role=r)

    with connection.cursor() as cur:
        cur.execute("SET synchronous_commit TO on")

    op_client = APIClient()
    op_client.force_authenticate(user=op_user)
    rev_client = APIClient()
    rev_client.force_authenticate(user=rev_user)

    from apps.signatures.paper_sealed_artifact import (
        PAPER_SEALED_PROVIDER, verify_organizational_paper_seal,
    )
    from apps.signatures.trust.signer_provider import generate_synthetic_test_pki

    pades = os.environ["TS_TEST_AMENDMENT_PADES"] == "1"
    pki = generate_synthetic_test_pki(org_name="Ergon Revision CI") if pades else None
    with override_settings(
        TITANSIGN_ENABLED=True,
        TITANSIGN_PADES_SEAL_ENABLED=pades,
        TITANSIGN_PADES_SEAL_REQUIRED=pades,
        TITANSIGN_PAPER_PADES_ENABLED=pades,
        TITANSIGN_PADES_CERT_PEM=pki.signer_cert_pem if pki else "",
        TITANSIGN_PADES_KEY_PEM=pki.signer_key_pem if pki else "",
        TITANSIGN_PADES_TRUST_ROOTS_PEM=(pki.ca_cert_pem,) if pki else (),
        TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True,
        TITANSIGN_PAPER_SCAN_ENABLED=True,
        TITANSIGN_OPERATIONAL_FREEZE_ENABLED=True,
        TITANSIGN_EVIDENCE_WRAPPING_KEY="ergon-r02-commercial-uat-wrapping-key-material-0123456789abcdef",
        DOCUMENT_PDF_GENERATOR_CLASS="__main__._PyPDFDeterministicGenerator",
    ):
        for scope in ("titan", "hahitantsoa"):
            customer = Customer.objects.create(
                display_name=f"Client UAT {scope.upper()}",
                phone="+261342220001",
                email=f"uat-{scope}@ergon.test",
                created_by=op_user,
                updated_by=op_user,
            )
            chairs = InventoryItem.objects.create(
                name=f"Chaise-{scope}-{uuid4().hex[:4]}",
                code=f"CH-{uuid4().hex[:6].upper()}",
                kind="material",
                reported_inventory_quantity=50,
                rental_price=Decimal("50000.00"),
                is_active=True,
                created_by=op_user,
                updated_by=op_user,
            )
            tables = InventoryItem.objects.create(
                name=f"Table-{scope}-{uuid4().hex[:4]}",
                code=f"TB-{uuid4().hex[:6].upper()}",
                kind="material",
                reported_inventory_quantity=30,
                rental_price=Decimal("50000.00"),
                is_active=True,
                created_by=op_user,
                updated_by=op_user,
            )
            day_offset = 10 + (uuid4().int % 900)
            base_day = (
                timezone.localtime(timezone.now()) + timedelta(days=day_offset)
            ).replace(hour=10, minute=0, second=0, microsecond=0)
            while base_day.weekday() == 6:
                base_day += timedelta(days=1)
            start = base_day
            end = start + timedelta(hours=8)

            # 1. Create dossier
            if scope == "titan":
                draft = ReservationDraft.objects.create(
                    customer=customer,
                    start_at=start,
                    end_at=end,
                    subtotal_amount=Decimal("1000000.00"),
                    total_amount=Decimal("1000000.00"),
                    required_deposit_amount=Decimal("250000.00"),
                    created_by=op_user,
                )
                line_ch = ReservationDraftLine.objects.create(
                    reservation_draft=draft,
                    inventory_item=chairs,
                    quantity=20,
                    unit_rental_price=Decimal("50000.00"),
                    created_by=op_user,
                )
                owner = {"reservation_draft": draft}
                proforma_tpl = "titan.proforma.v1"
            else:
                draft = HahitantsoaEventDraft.objects.create(
                    customer=customer,
                    event_name=f"UAT Gala {uuid4().hex[:4]}",
                    rental_type="logistics",
                    space_rental_amount=Decimal("500000.00"),
                    logistics_amount=Decimal("500000.00"),
                    total_amount=Decimal("1000000.00"),
                    required_deposit_amount=Decimal("250000.00"),
                    start_at=start,
                    end_at=end,
                    created_by=op_user,
                )
                line_ch = HahitantsoaEventDraftLine.objects.create(
                    event_draft=draft,
                    inventory_item=chairs,
                    quantity=10,
                    unit_rental_price=Decimal("50000.00"),
                    created_by=op_user,
                )
                owner = {"hahitantsoa_event_draft": draft}
                proforma_tpl = "hahitantsoa.proforma.v1"

            # 2. Proformas P1 -> P2 -> P3 (and confirm proforma is refused for signature!)
            proformas = []
            for p_idx in (1, 2, 3):
                if scope == "titan":
                    p_doc = create_document_instance_from_reservation_draft(
                        reservation_draft=draft,
                        template_key=proforma_tpl,
                        actor=op_user,
                        notes=f"Proforma P{p_idx}",
                    )
                else:
                    p_doc = create_document_instance_from_hahitantsoa_event_draft(
                        event_draft=draft,
                        template_key=proforma_tpl,
                        actor=op_user,
                        notes=f"Proforma P{p_idx}",
                    )
                p_doc = generate_document_instance_html(
                    document_instance=p_doc, actor=op_user
                ).document_instance
                generate_document_instance_pdf(document_instance=p_doc, actor=op_user)
                proformas.append(p_doc)
            assert len(proformas) == 3
            r_prof_refuse = op_client.post(
                "/api/v1/signatures/requests/issue/",
                data=json.dumps(
                    {
                        "activity": scope,
                        "dossier_id": str(draft.pk),
                        "document_id": str(proformas[-1].pk),
                    }
                ),
                content_type="application/json",
            )
            assert r_prof_refuse.status_code == 409

            # 3. Initial Contract V1 from accepted P3 proforma -> issue request -> modify before
            # signing -> invalidate old request
            v1_old_prop = prepare_initial_contract_proposal(
                scope=scope, dossier_id=draft.pk, actor=op_user, proforma_id=proformas[-1].pk
            )
            v1_old_doc = DocumentInstance.objects.get(pk=proposal_doc_id(v1_old_prop))
            r_old_iss = op_client.post(
                "/api/v1/signatures/requests/issue/",
                data=json.dumps(
                    {
                        "activity": scope,
                        "dossier_id": str(draft.pk),
                        "document_id": str(v1_old_doc.pk),
                    }
                ),
                content_type="application/json",
            )
            assert r_old_iss.status_code == 201
            old_rev_id = r_old_iss.json()["revision_id"]
            old_req_id = r_old_iss.json()["request_id"]

            # Modify before signing -> replace unsigned initial V1 proposal!
            if scope == "titan":
                line_ch.quantity = 18
                line_ch.save(update_fields=["quantity"])
                draft.subtotal_amount = Decimal("900000.00")
                draft.total_amount = Decimal("900000.00")
                draft.required_deposit_amount = Decimal("225000.00")
                draft.save(
                    update_fields=["subtotal_amount", "total_amount", "required_deposit_amount"]
                )
            else:
                line_ch.quantity = 8
                line_ch.save(update_fields=["quantity"])
                draft.logistics_amount = Decimal("400000.00")
                draft.total_amount = Decimal("900000.00")
                draft.required_deposit_amount = Decimal("225000.00")
                draft.save(
                    update_fields=[
                        "logistics_amount",
                        "total_amount",
                        "required_deposit_amount",
                    ]
                )

            v1_prop = prepare_initial_contract_proposal(
                scope=scope,
                dossier_id=draft.pk,
                replace_proposal_id=v1_old_prop.pk,
                replacement_reason="Ajustement quantités avant signature client",
                actor=op_user,
            )
            v1_doc = DocumentInstance.objects.get(pk=proposal_doc_id(v1_prop))

            # 4. Autonomous internal visual signature on current V1 + invalidation of old V1
            # request!
            v1_req_id, v1_fin = sign_autonomously(
                op_client, activity=scope, draft=draft, doc=v1_doc, customer=customer
            )
            r_inv = op_client.post(
                "/api/v1/signatures/requests/invalidate-obsolete/",
                data=json.dumps(
                    {
                        "activity": scope,
                        "dossier_id": str(draft.pk),
                        "current_revision_id": str(
                            op_client.get(
                                f"/api/v1/signatures/requests/{v1_req_id}/verified-pdf/"
                            ).json()["revision_id"]
                        ),
                        "superseded_revision_ids": [old_rev_id],
                    }
                ),
                content_type="application/json",
            )
            assert r_inv.status_code == 200, r_inv.content
            assert old_req_id in r_inv.json()["cancelled_request_ids"]

            # Verify REAL ERP-SYNC ContractRevisionApplication(revision=1) + contract_signed_at!
            v1_app = ContractRevisionApplication.objects.get(**owner, revision_number=1)
            assert v1_app.provider == "titansign_native_visual"
            assert v1_app.signed_pdf_sha256 == v1_fin["signed_pdf_sha256"]
            draft.refresh_from_db()
            assert draft.contract_signed_at is not None

            # 5. Deposit payment + availability revalidation + real confirmation!
            record_confirmed_deposit(
                actor=op_user,
                payment_method=PaymentMethod.CASH,
                amount=Decimal("225000.00"),
                idempotency_key=f"r02-dep-{scope}-{draft.pk}",
                payment_kind=PaymentKind.DEPOSIT,
                **owner,
            )
            draft.refresh_from_db()
            if draft.status != "confirmed":
                if scope == "titan":
                    confirm_reservation_draft(reservation_draft=draft, actor=op_user)
                else:
                    confirm_hahitantsoa_event_draft(event_draft=draft, actor=op_user)
                draft.refresh_from_db()
            assert draft.status == "confirmed"

            # 6. Amendment V2 (add 2 chairs -> total 1,000,000 Ar, deposit 250,000 Ar):
            # settle complementary 25,000 Ar deposit per ERP-SYNC rule, then sign AUTONOMOUSLY!
            record_confirmed_deposit(
                actor=op_user,
                payment_method=PaymentMethod.CASH,
                amount=Decimal("25000.00"),
                idempotency_key=f"r02-dep-v2-{scope}-{draft.pk}",
                payment_kind=PaymentKind.DEPOSIT,
                **owner,
            )
            if scope == "titan":
                v2_prop = prepare_titan_signed_amendment(
                    dossier_id=draft.pk,
                    request={
                        "reason": "Ajout 2 chaises V2",
                        "notes": "Avenant V2 autonome",
                        "lines": [
                            {"inventory_item_id": str(chairs.pk), "quantity": 20, "notes": ""}
                        ],
                    },
                    actor=op_user,
                )
            else:
                req_v2 = create_hahitantsoa_event_draft_amendment_request(
                    event_draft=draft,
                    actor=op_user,
                    reason="Ajout 2 chaises V2",
                    notes="V2 autonome",
                ).amendment_request
                HahitantsoaEventDraftAmendmentRequestLine.objects.create(
                    amendment_request=req_v2,
                    inventory_item=chairs,
                    quantity=10,
                    created_by=op_user,
                    updated_by=op_user,
                )
                v2_prop = prepare_hahitantsoa_signed_amendment(
                    dossier_id=draft.pk, request_id=req_v2.pk, actor=op_user
                )
            v2_doc = DocumentInstance.objects.get(pk=proposal_doc_id(v2_prop))
            _, v2_fin = sign_autonomously(
                op_client, activity=scope, draft=draft, doc=v2_doc, customer=customer
            )
            v2_app = ContractRevisionApplication.objects.get(**owner, revision_number=2)
            assert v2_app.predecessor_application_id == v1_app.pk
            assert v2_app.provider == "titansign_native_visual"
            assert v2_app.signed_pdf_sha256 == v2_fin["signed_pdf_sha256"]
            if pades:
                assert v2_fin["signature_mode"] == "internal_visual_pades_b_b"
                assert v1_fin["signature_mode"] == "internal_visual_pades_b_b"
            draft.refresh_from_db()
            assert draft.total_amount == Decimal("1000000.00")

            # 7. Amendment V3 (SAME-AMOUNT ITEM SWAP: swap 4 chairs for 4 tables -> still
            # 1,000,000 Ar!)
            # Signed via INDEPENDENT PAPER-SCAN UPLOAD & REVIEW!
            if scope == "titan":
                v3_prop = prepare_titan_signed_amendment(
                    dossier_id=draft.pk,
                    request={
                        "reason": "Échange matériel montant constant V3",
                        "notes": "4 chaises remplacées par 4 tables",
                        "lines": [
                            {"inventory_item_id": str(chairs.pk), "quantity": 16, "notes": ""},
                            {"inventory_item_id": str(tables.pk), "quantity": 4, "notes": ""},
                        ],
                    },
                    actor=op_user,
                )
            else:
                req_v3 = create_hahitantsoa_event_draft_amendment_request(
                    event_draft=draft,
                    actor=op_user,
                    reason="Échange montant constant V3",
                    notes="4 chaises -> 4 tables",
                ).amendment_request
                HahitantsoaEventDraftAmendmentRequestLine.objects.create(
                    amendment_request=req_v3,
                    inventory_item=chairs,
                    quantity=6,
                    created_by=op_user,
                    updated_by=op_user,
                )
                HahitantsoaEventDraftAmendmentRequestLine.objects.create(
                    amendment_request=req_v3,
                    inventory_item=tables,
                    quantity=4,
                    created_by=op_user,
                    updated_by=op_user,
                )
                v3_prop = prepare_hahitantsoa_signed_amendment(
                    dossier_id=draft.pk, request_id=req_v3.pk, actor=op_user
                )
            v3_doc = DocumentInstance.objects.get(pk=proposal_doc_id(v3_prop))
            r_v3_iss = op_client.post(
                "/api/v1/signatures/requests/issue/",
                data=json.dumps(
                    {
                        "activity": scope,
                        "dossier_id": str(draft.pk),
                        "document_id": str(v3_doc.pk),
                    }
                ),
                content_type="application/json",
            )
            assert r_v3_iss.status_code == 201, r_v3_iss.content
            v3_req_id = r_v3_iss.json()["request_id"]

            # Negative: uploading unsigned original PDF as scan is refused (409)
            with iso_storage.open(v3_doc.pdf_storage_path, "rb") as fh:
                v3_orig_bytes = fh.read()
            r_same = op_client.post(
                f"/api/v1/signatures/requests/{v3_req_id}/paper-scan/upload/",
                data=v3_orig_bytes,
                content_type="application/pdf",
            )
            assert r_same.status_code == 409

            # Valid distinct scan upload
            v3_scan = make_distinct_scan_pdf(f"{scope}-v3")
            r_up = op_client.post(
                f"/api/v1/signatures/requests/{v3_req_id}/paper-scan/upload/",
                data=v3_scan,
                content_type="application/pdf",
            )
            assert r_up.status_code == 201
            v3_scan_id = r_up.json()["scan_id"]

            # Negative: self-review refused (403)
            r_self = op_client.post(
                f"/api/v1/signatures/requests/{v3_req_id}/paper-scan/review/",
                data=json.dumps(
                    {"scan_id": v3_scan_id, "decision": "approved", "note": "self"}
                ),
                content_type="application/json",
            )
            assert r_self.status_code == 403

            # Negative (#1005): paper-scan amendment WITHOUT ERP-SYNC ContractScanReview MUST fail
            r_no_1005 = rev_client.post(
                f"/api/v1/signatures/requests/{v3_req_id}/paper-scan/review/",
                data=json.dumps(
                    {"scan_id": v3_scan_id, "decision": "approved", "note": "missing 1005"}
                ),
                content_type="application/json",
            )
            assert r_no_1005.status_code == 409

            # Record real #1005 UploadedAttachment + ContractScanReview on the exact scan PDF
            v3_scan_sha = sha256(v3_scan).hexdigest()
            att_path = f"private_attachments/r02_{scope}_{uuid4().hex[:8]}.pdf"
            iso_storage.save(att_path, ContentFile(v3_scan))
            v3_att = UploadedAttachment.objects.create(
                category="OTHER",
                original_name=f"v3-{scope}.pdf",
                content_type="application/pdf",
                size_bytes=len(v3_scan),
                sha256=v3_scan_sha,
                customer=customer,
                created_by=op_user,
                **owner,
            )
            v3_att.file.name = att_path
            v3_att.save(update_fields=["file"])
            v3_att.file.storage = iso_storage
            import apps.documents.contract_scan_review as csr_mod

            orig_read = csr_mod.read_contract_artifact
            csr_mod.read_contract_artifact = (
                lambda *, storage, path: orig_read(storage=iso_storage, path=path)
            )
            try:
                review_paper_contract_scan(
                    scope=scope,
                    dossier_id=draft.pk,
                    proposal_id=v3_prop.pk,
                    attachment_id=v3_att.pk,
                    expected_scan_sha256=v3_scan_sha,
                    expected_proposal_sha256=v3_prop.content_sha256,
                    approved=True,
                    compared_all_pages=True,
                    signer_identity_checked=True,
                    review_note="V3 conforme vérifié",
                    actor=rev_user,
                )
            finally:
                csr_mod.read_contract_artifact = orig_read

            # Distinct reviewer approves -> real #1005 V3 ERP-SYNC application (UUID operation_id)!
            r_rev = rev_client.post(
                f"/api/v1/signatures/requests/{v3_req_id}/paper-scan/review/",
                data=json.dumps(
                    {"scan_id": v3_scan_id, "decision": "approved", "note": "V3 conforme"}
                ),
                content_type="application/json",
            )
            assert r_rev.status_code == 200, r_rev.content
            assert r_rev.json()["projection_status"] == "projected"

            v3_app = ContractRevisionApplication.objects.get(**owner, revision_number=3)
            assert v3_app.predecessor_application_id == v2_app.pk
            assert v3_app.provider == (PAPER_SEALED_PROVIDER if pades else "manual_paper_scan")
            if pades:
                pdf = rev_client.get(f"/api/v1/signatures/requests/{v3_req_id}/pdf/signed/")
                assert pdf.status_code == 200
                assert sha256(pdf.content).hexdigest() == v3_app.signed_pdf_sha256
                verify_organizational_paper_seal(
                    v3_scan, pdf.content, trust_roots_pem=(pki.ca_cert_pem,)
                )
            assert ContractRevisionApplication.objects.filter(**owner).count() == 3
            draft.refresh_from_db()
            assert draft.total_amount == Decimal("1000000.00")  # Same-amount swap preserved!

            # 8. Balance payment (750,000 Ar -> total paid 1,000,000 Ar) + Final invoice (settled)
            record_confirmed_deposit(
                actor=op_user,
                payment_method=PaymentMethod.CASH,
                amount=Decimal("750000.00"),
                idempotency_key=f"r02-bal-{scope}-{draft.pk}",
                payment_kind=PaymentKind.BALANCE,
                **owner,
            )
            if scope == "titan":
                inv_doc = create_document_instance_from_reservation_draft(
                    reservation_draft=draft, template_key="titan.invoice.v1", actor=op_user
                )
            else:
                inv_doc = create_document_instance_from_hahitantsoa_event_draft(
                    event_draft=draft, template_key="hahitantsoa.invoice.v1", actor=op_user
                )
            inv_doc = generate_document_instance_html(
                document_instance=inv_doc, actor=op_user
            ).document_instance
            generate_document_instance_pdf(document_instance=inv_doc, actor=op_user)
            inv = BillingInvoice.objects.get(
                **owner, source_kind=BillingInvoiceSourceKind.COMMERCIAL_CLOSEOUT
            )
            assert inv.invoice_status == BillingInvoiceStatus.SETTLED

            # 9. Outbound handover delivery_note -> real stock issue + signed autonomously via
            # TitanSign!
            out_chairs = 16 if scope == "titan" else 6
            out_tables = 4
            out_ev = create_logistics_event(
                actor=op_user,
                event_type=LogisticsEventType.HANDOVER,
                operation=LogisticsOperationKind.OUTBOUND,
                scheduled_at=start - timedelta(hours=1),
                signature_required=True,
                **owner,
            )
            add_item_line_to_logistics_event(
                actor=op_user, event=out_ev, inventory_item=chairs, quantity=out_chairs
            )
            add_item_line_to_logistics_event(
                actor=op_user, event=out_ev, inventory_item=tables, quantity=out_tables
            )
            out_ev = transition_logistics_event_status(
                actor=op_user, event=out_ev, new_status=LogisticsEventStatus.DISPATCHED
            )
            out_ev = transition_logistics_event_status(
                actor=op_user,
                event=out_ev,
                new_status=LogisticsEventStatus.COMPLETED,
                executed_at=timezone.now(),
            )
            deliv_doc = create_delivery_note_from_handover_event(actor=op_user, event=out_ev)
            deliv_doc = generate_document_instance_html(
                document_instance=deliv_doc, actor=op_user
            ).document_instance
            generate_document_instance_pdf(document_instance=deliv_doc, actor=op_user)
            out_ev.document_instance = deliv_doc
            out_ev.save(update_fields=["document_instance"])
            issue_delivery_note_stock(
                document_instance=deliv_doc, actor=op_user, logistics_event=out_ev
            )
            with transaction.atomic():
                assert (
                    get_current_inventory_stock(inventory_item_id=chairs.id) == 50 - out_chairs
                )
                assert (
                    get_current_inventory_stock(inventory_item_id=tables.id) == 30 - out_tables
                )
            assert deliv_doc.effective_contract_application_id == v3_app.pk
            sign_autonomously(
                op_client,
                activity=scope,
                draft=draft,
                doc=deliv_doc,
                customer=customer,
                event_id=out_ev.pk,
            )
            out_ev.refresh_from_db()
            assert out_ev.signature_status == "received"
            assert out_ev.signed_at is not None
            assert out_ev.signed_document_file

            # 10. Return inventory + return_note handover signed autonomously via TitanSign!
            ret_op = create_inventory_return_operation(
                actor=op_user,
                notes="Retour intégral UAT",
                idempotency_key=f"r02-ret-{scope}-{draft.pk}",
                lines=[
                    {
                        "inventory_item_id": chairs.id,
                        "expected_quantity": out_chairs,
                        "conforming_quantity": out_chairs,
                        "breakage_quantity": 0,
                    },
                    {
                        "inventory_item_id": tables.id,
                        "expected_quantity": out_tables,
                        "conforming_quantity": out_tables,
                        "breakage_quantity": 0,
                    },
                ],
                **owner,
            )
            validate_inventory_return_operation(actor=op_user, return_operation=ret_op)
            with transaction.atomic():
                assert get_current_inventory_stock(inventory_item_id=chairs.id) == 50
                assert get_current_inventory_stock(inventory_item_id=tables.id) == 30

            ret_ev = create_logistics_event(
                actor=op_user,
                event_type=LogisticsEventType.HANDOVER,
                operation=LogisticsOperationKind.RETURN,
                scheduled_at=end + timedelta(hours=1),
                signature_required=True,
                **owner,
            )
            add_item_line_to_logistics_event(
                actor=op_user, event=ret_ev, inventory_item=chairs, quantity=out_chairs
            )
            add_item_line_to_logistics_event(
                actor=op_user, event=ret_ev, inventory_item=tables, quantity=out_tables
            )
            ret_ev = transition_logistics_event_status(
                actor=op_user, event=ret_ev, new_status=LogisticsEventStatus.DISPATCHED
            )
            ret_ev = transition_logistics_event_status(
                actor=op_user,
                event=ret_ev,
                new_status=LogisticsEventStatus.COMPLETED,
                executed_at=timezone.now(),
            )
            if scope == "titan":
                ret_doc = create_document_instance_from_reservation_draft(
                    reservation_draft=draft, template_key="shared.return_note.v1", actor=op_user
                )
            else:
                ret_doc = create_document_instance_from_hahitantsoa_event_draft(
                    event_draft=draft, template_key="shared.return_note.v1", actor=op_user
                )
            ret_doc = generate_document_instance_html(
                document_instance=ret_doc, actor=op_user
            ).document_instance
            generate_document_instance_pdf(document_instance=ret_doc, actor=op_user)
            ret_ev.document_instance = ret_doc
            ret_ev.save(update_fields=["document_instance"])
            sign_autonomously(
                op_client,
                activity=scope,
                draft=draft,
                doc=ret_doc,
                customer=customer,
                event_id=ret_ev.pk,
            )
            ret_ev.refresh_from_db()
            assert ret_ev.signature_status == "received"
            assert ret_ev.signed_at is not None
            assert ret_ev.signed_document_file

            # 11. Final closeout!
            if scope == "titan":
                closeout = closeout_reservation_draft(reservation_draft=draft, actor=op_user)
            else:
                closeout = closeout_hahitantsoa_event_draft(event_draft=draft, actor=op_user)
            assert closeout.closeout_status == "closed"
            assert closeout.closed_at is not None

            # Verify chronological evidence history has ALL 5 projected signatures (V1, V2, V3,
            # BL, BR)!
            r_hist = op_client.get(f"/api/v1/signatures/dossiers/{scope}/{draft.pk}/history/")
            assert r_hist.status_code == 200
            entries = r_hist.json()["entries"]
            assert len(entries) == 5, (
                f"{scope} expected 5 projected signatures, got {len(entries)}"
            )
            assert all(e["projection_status"] == "projected" for e in entries)

    print("FULL_COMMERCIAL_UAT_TITAN_AND_HAHITANTSOA_OK")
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
        env={**os.environ, "TS_TEST_AMENDMENT_PADES": "1" if pades else "0"},
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    assert "FULL_COMMERCIAL_UAT_TITAN_AND_HAHITANTSOA_OK" in result.stdout
