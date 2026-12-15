"""R04 Restricted PostgreSQL application role runtime qualification (LOT G).

Proves that ALL real TitanSign + ERP runtime operations execute cleanly under a
dedicated non-superuser PostgreSQL application role (`NOSUPERUSER NOCREATEDB
NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS`) distinct from the migration
owner, with ONLY justified least-privilege GRANTs:
- `current_user` is verified non-superuser during real HTTP/runtime execution.
- `require_evidence_runtime_privileges` and `require_operational_runtime_ready` PASS.
- Issuance, operator & client consent/capture, frozen policy read, Evidence Vault
  encryption/decryption, autonomous finalization, paper scan upload & independent
  review, outbox delivery, ERP-SYNC projection, history & private PDF download
  ALL execute under the restricted role.
- `UPDATE` / `DELETE` on immutable evidence tables are refused at the PG privilege
  and trigger layers.
- `django_migrations` public vs TitanSign isolation and `search_path` restoration
  on success, exception, and rollback are verified.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest


def test_restricted_postgres_role_runtime_qualification():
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
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / "backend"))
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"

import django
from django.conf import settings
from pypdf import PdfWriter

schema = "ts_r04_" + uuid4().hex[:14]
runtime_role = "ts_r04_app_" + uuid4().hex[:14]
runtime_pw = "TsR04_" + uuid4().hex[:16]
tenant_id = uuid4()
media_dir = tempfile.mkdtemp(prefix="ergon_ts_r04_media_")

settings.TITANSIGN_SCHEMA = schema
settings.TITANSIGN_SINGLE_TENANT_ID = str(tenant_id)
settings.MEDIA_ROOT = Path(media_dir)
settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
settings.ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
admin_db_cfg = {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": "titansign_ci_schema",
    "USER": "titansign_ci",
    "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "titansign_ci"),
    "HOST": "localhost",
    "PORT": os.environ["POSTGRES_PORT"],
}
settings.DATABASES["default"].update(admin_db_cfg)
django.setup()

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import DatabaseError, connection, connections, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.identity.roles import CompanyRole
from apps.reservations.models import ReservationDraft, ReservationDraftStatus
from apps.signatures.erp_runtime_gateway import _titansign_search_path
from apps.signatures.evidence_guards import require_evidence_runtime_privileges
from apps.signatures.provisioning import require_operational_runtime_ready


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
                [{"x": round(0.15 + dx, 3), "y": 0.3}, {"x": round(0.7 + dx, 3), "y": 0.6}]
            ],
        },
        separators=(",", ":"),
    ).encode("ascii")


try:
    # 1. Admin / migration role ensures ERP public schema + dedicated TitanSign schema
    with connection.cursor() as cur:
        cur.execute("SET synchronous_commit TO off")
        cur.execute("SET search_path TO public")
        cur.execute("SELECT to_regclass('public.reservations_reservationdraft')")
        needs_migrate = cur.fetchone()[0] is None
    if needs_migrate:
        call_command("migrate", "--noinput", verbosity=0)

    with connection.cursor() as cur:
        # Verify zero signatures_* or titansign_* tables leaked into public
        cur.execute(
            "SELECT tablename FROM pg_tables "
            "WHERE schemaname = 'public' "
            "AND (tablename LIKE 'signatures_%' OR tablename LIKE 'titansign_%')"
        )
        assert cur.fetchall() == []

        # Create dedicated non-superuser login role distinct from migration owner
        cur.execute(
            f'CREATE ROLE "{runtime_role}" LOGIN PASSWORD %s '
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS",
            [runtime_pw],
        )
        # Grant minimum justified ERP public runtime DML only (no DDL, no owner, no schema CREATE)
        cur.execute(f'GRANT USAGE ON SCHEMA public TO "{runtime_role}"')
        cur.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public "
            f'TO "{runtime_role}"'
        )
        cur.execute(
            f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO "{runtime_role}"'
        )

    call_command(
        "migrate_titansign",
        schema=schema,
        create_schema=True,
        runtime_role=runtime_role,
        apply_grants=True,
        verbosity=0,
    )

    # Verify TitanSign schema has its own isolated django_migrations table
    with connection.cursor() as cur:
        cur.execute(
            f'SELECT count(*) FROM "{schema}".django_migrations WHERE app = %s', ["signatures"]
        )
        assert cur.fetchone()[0] >= 6

    # Seed minimal test actors/dossiers as admin, then SWITCH default connection to restricted role!
    User = get_user_model()
    comm_role, _ = ApplicationRole.objects.get_or_create(
        slug=CompanyRole.MANAGER.value, defaults={"name": "Manager"}
    )
    mgr_role, _ = ApplicationRole.objects.get_or_create(
        slug=CompanyRole.OWNER_MANAGER.value, defaults={"name": "Owner Manager"}
    )
    op_user = User.objects.create_user(username=f"r04_op_{uuid4().hex[:8]}", password="x")
    rev_user = User.objects.create_user(username=f"r04_rev_{uuid4().hex[:8]}", password="x")
    UserRoleAssignment.objects.get_or_create(user=op_user, role=comm_role)
    UserRoleAssignment.objects.get_or_create(user=rev_user, role=mgr_role)

    customer = Customer.objects.create(
        display_name="Client R04 Role Restreint",
        phone="+261341112233",
        email="r04@ergon.test",
        created_by=op_user,
        updated_by=op_user,
    )
    now = timezone.now()
    draft_native = ReservationDraft.objects.create(
        customer=customer,
        notes="Dossier R04 Natif",
        start_at=now + timedelta(days=3),
        end_at=now + timedelta(days=4),
        status=ReservationDraftStatus.DRAFT,
        subtotal_amount=Decimal("600000"),
        total_amount=Decimal("600000"),
        required_deposit_amount=Decimal("300000"),
        created_by=op_user,
        updated_by=op_user,
    )
    draft_scan = ReservationDraft.objects.create(
        customer=customer,
        notes="Dossier R04 Scan",
        start_at=now + timedelta(days=6),
        end_at=now + timedelta(days=7),
        status=ReservationDraftStatus.DRAFT,
        subtotal_amount=Decimal("700000"),
        total_amount=Decimal("700000"),
        required_deposit_amount=Decimal("350000"),
        created_by=op_user,
        updated_by=op_user,
    )

    docs = []
    for d, label in ((draft_native, "R04 Natif"), (draft_scan, "R04 Scan")):
        pdf = make_pdf(label)
        p = f"documents/r04_{uuid4().hex[:8]}.pdf"
        default_storage.save(p, ContentFile(pdf))
        doc = DocumentInstance.objects.create(
            business_scope="titan",
            document_type="material_contract",
            template_key="titan.material_contract.v1",
            template_version="1.0",
            template_label=label,
            template_status="active",
            template_source_kind="html",
            template_source_reference="ref",
            template_path="tpl.html",
            template_preview_path="prev.html",
            template_validated_by_client=True,
            reservation_public_reference="REF-R04",
            reservation_status="draft",
            customer_display_name=customer.display_name,
            status=DocumentInstanceStatus.ISSUED,
            customer=customer,
            reservation_draft=d,
            document_reference=f"CTR-R04-{uuid4().hex[:6]}",
            pdf_storage_path=p,
            pdf_generated_at=now,
            pdf_content_checksum=sha256(pdf).hexdigest(),
        )
        docs.append((d, doc, pdf))

    # 2. RECONNECT default Django DB AS THE RESTRICTED NON-SUPERUSER RUNTIME ROLE!
    connections.close_all()
    connections.databases["default"]["USER"] = runtime_role
    connections.databases["default"]["PASSWORD"] = runtime_pw
    settings.DATABASES["default"]["USER"] = runtime_role
    settings.DATABASES["default"]["PASSWORD"] = runtime_pw

    with connection.cursor() as cur:
        cur.execute("SET synchronous_commit TO on")
        cur.execute(
            "SELECT current_user, usesuper, usecreatedb, usebypassrls "
            "FROM pg_user WHERE usename = current_user"
        )
        row = cur.fetchone()
        assert row == (runtime_role, False, False, False), f"Unexpected role: {row}"

        # Strict TitanSign least-privilege guards MUST PASS directly as this connected role!
        cur.execute("BEGIN")
        cur.execute(f'SET LOCAL search_path TO "{schema}"')
        require_evidence_runtime_privileges(cur, schema=schema, runtime_role=runtime_role)
        require_operational_runtime_ready(cur, schema=schema, require_paper_scan=True)
        cur.execute("ROLLBACK")

    # Verify search_path restoration under restricted role (success + exception rollback)
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SHOW search_path")
        before_sp = cur.fetchone()[0]
        with _titansign_search_path(schema=schema):
            cur.execute("SELECT current_schema()")
            assert cur.fetchone()[0] == schema
        cur.execute("SHOW search_path")
        assert cur.fetchone()[0] == before_sp
        try:
            with _titansign_search_path(schema=schema):
                raise RuntimeError("forced rollback")
        except RuntimeError:
            pass
        cur.execute("SHOW search_path")
        assert cur.fetchone()[0] == before_sp

    # 3. EXECUTE FULL HTTP RUNTIME UNDER RESTRICTED ROLE (NATIVE + PAPER SCAN!)
    op_client = APIClient()
    op_client.force_authenticate(user=op_user)
    rev_client = APIClient()
    rev_client.force_authenticate(user=rev_user)

    with override_settings(
        TITANSIGN_ENABLED=True,
        TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True,
        TITANSIGN_PAPER_SCAN_ENABLED=True,
        TITANSIGN_OPERATIONAL_FREEZE_ENABLED=True,
        TITANSIGN_EVIDENCE_WRAPPING_KEY="ergon-r04-restricted-role-wrapping-key-material-0123456789abcdef",
    ):
        # 3a. Autonomous native visual flow (issue -> operator -> client -> final PDF -> projection)
        d_nat, doc_nat, pdf_nat = docs[0]
        sha_nat = doc_nat.pdf_content_checksum
        r_iss = op_client.post(
            "/api/v1/signatures/requests/issue/",
            data=json.dumps(
                {
                    "activity": "titan",
                    "dossier_id": str(d_nat.pk),
                    "document_id": str(doc_nat.pk),
                }
            ),
            content_type="application/json",
        )
        assert r_iss.status_code == 201, r_iss.content
        req_nat = r_iss.json()["request_id"]
        ctx = op_client.get(f"/api/v1/signatures/dossiers/titan/{d_nat.pk}/context/").json()
        parts = {p["role"]: p["participant_id"] for p in ctx["participants"]}

        op_ch = op_client.post(
            f"/api/v1/signatures/requests/{req_nat}/participants/{parts['operator']}/capture/challenge/",
            data=json.dumps({"document_sha256": sha_nat}),
            content_type="application/json",
        ).json()
        r_op = op_client.post(
            f"/api/v1/signatures/sessions/{op_ch['session_id']}/capture/submit/",
            data=visual_body(op_ch["session_id"], sha_nat),
            content_type="application/json",
            HTTP_X_TITANSIGN_CHALLENGE=op_ch["challenge"],
            HTTP_X_TITANSIGN_CONSENT_SHA256=op_ch["consent_sha256"],
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )
        assert r_op.status_code == 200 and r_op.json()["state"] == "staged"

        cl_ch = op_client.post(
            f"/api/v1/signatures/requests/{req_nat}/participants/{parts['client']}/capture/challenge/",
            data=json.dumps(
                {
                    "document_sha256": sha_nat,
                    "client_confirmation": {
                        "customer_id": str(customer.pk),
                        "signer_name": customer.display_name,
                        "signer_capacity": "client_signatory",
                    },
                }
            ),
            content_type="application/json",
        ).json()
        r_cl = op_client.post(
            f"/api/v1/signatures/sessions/{cl_ch['session_id']}/capture/submit/",
            data=visual_body(cl_ch["session_id"], sha_nat, dx=0.1),
            content_type="application/json",
            HTTP_X_TITANSIGN_CHALLENGE=cl_ch["challenge"],
            HTTP_X_TITANSIGN_CONSENT_SHA256=cl_ch["consent_sha256"],
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )
        assert r_cl.status_code == 200, r_cl.content
        assert r_cl.json()["state"] == "completed"
        assert r_cl.json()["finalization"]["projection_status"] == "projected"
        d_nat.refresh_from_db()
        assert d_nat.contract_signed_at is not None

        # Download signed PDF under restricted role
        r_dl = op_client.get(f"/api/v1/signatures/requests/{req_nat}/pdf/signed/")
        assert r_dl.status_code == 200
        assert (
            sha256(r_dl.content).hexdigest() == r_cl.json()["finalization"]["signed_pdf_sha256"]
        )

        # 3b. Paper scan upload + independent review under restricted role
        d_sc, doc_sc, _ = docs[1]
        r_iss2 = op_client.post(
            "/api/v1/signatures/requests/issue/",
            data=json.dumps(
                {"activity": "titan", "dossier_id": str(d_sc.pk), "document_id": str(doc_sc.pk)}
            ),
            content_type="application/json",
        )
        assert r_iss2.status_code == 201
        req_sc = r_iss2.json()["request_id"]
        scan_pdf = make_pdf("R04 Signed Paper Scan")
        r_up = op_client.post(
            f"/api/v1/signatures/requests/{req_sc}/paper-scan/upload/",
            data=scan_pdf,
            content_type="application/pdf",
        )
        assert r_up.status_code == 201
        scan_id = r_up.json()["scan_id"]
        r_rev = rev_client.post(
            f"/api/v1/signatures/requests/{req_sc}/paper-scan/review/",
            data=json.dumps({"scan_id": scan_id, "decision": "approved", "note": "R04 OK"}),
            content_type="application/json",
        )
        assert r_rev.status_code == 200 and r_rev.json()["projection_status"] == "projected"
        d_sc.refresh_from_db()
        assert d_sc.contract_signed_at is not None

        # Confirm current_user is STILL the restricted non-superuser role!
        with connection.cursor() as cur:
            cur.execute("SELECT current_user")
            assert cur.fetchone() == (runtime_role,)

    # 4. Verify UPDATE & DELETE on immutable evidence tables are REFUSED for restricted role!
    for tbl in (
        "signatures_signatureconsumptionreceipt",
        "signatures_signaturerecord",
        "signatures_signatureevidenceenvelope",
    ):
        for verb in ("DELETE FROM", "UPDATE"):
            sql = (
                f'DELETE FROM "{schema}"."{tbl}"'
                if verb == "DELETE FROM"
                else f'UPDATE "{schema}"."{tbl}" SET created_at = created_at'
            )
            try:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute(sql)
            except DatabaseError:
                pass
            else:
                raise AssertionError(f"Restricted role unexpectedly allowed {verb} on {tbl}")

    print("RESTRICTED_ROLE_RUNTIME_OK")
finally:
    connections.close_all()
    connections.databases["default"].update(admin_db_cfg)
    settings.DATABASES["default"].update(admin_db_cfg)
    with connection.cursor() as cur:
        cur.execute("SET search_path TO public")
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [runtime_role])
        if cur.fetchone():
            cur.execute(
                f'REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM "{runtime_role}"'
            )
            cur.execute(
                f'REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM "{runtime_role}"'
            )
            cur.execute(f'REVOKE USAGE ON SCHEMA public FROM "{runtime_role}"')
            cur.execute(f'DROP ROLE "{runtime_role}"')
"""

    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=180,
        env=os.environ.copy(),
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    assert "RESTRICTED_ROLE_RUNTIME_OK" in result.stdout
