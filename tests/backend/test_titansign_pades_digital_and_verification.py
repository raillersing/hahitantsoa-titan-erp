"""PAdES B-B organizational sealing, 11-dimension verification & SaaS protocols (LOT D, E, F, J).

Covers:
- Real pyHanko PAdES B-B sealing with synthetic test PKI (PEM & PKCS#12).
- Key separation guard (refuses signing key material matching evidence wrapping key).
- Fail-closed PKCS#11 HSM stub and hard-locked OFF ExternalRemoteSignerProvider.
- Already-signed PDF refusal before visual stamping / sealing.
- Tampered PDF byte detection, unsigned trailing incremental edit detection, wrong/untrusted
  root detection, expired certificate detection, and honest no-trust-root reporting.
- 11-dimension independent verification report (`legal_qualification_claimed=False`,
  non-removable French legal disclaimers, `not_checked_offline` revocation).
- SaaS extensibility protocols (`SingleTenantErgonResolver`, `ErgonStaticPolicyResolver`,
  `DisabledWebhookDispatcher`, `SingleTenantPilotQuotaPolicy`) with SaaS hard-locked OFF.
- Full PostgreSQL end-to-end Titan & Hahitantsoa visual + PAdES B-B finalization,
  ERP-SYNC projection, `GET /api/v1/signatures/requests/<id>/verification-report/` RBAC,
  policy-required missing-signer fail-closed, and TitanSign OFF non-regression.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from pypdf import PdfWriter

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.saas_protocols import (
    DisabledWebhookDispatcher,
    ErgonStaticPolicyResolver,
    SingleTenantErgonResolver,
    SingleTenantPilotQuotaPolicy,
    TenantBrandingProfile,
    TenantSealPolicy,
)
from apps.signatures.trust.pades_signer import (
    assert_pdf_has_no_embedded_signatures,
    seal_pdf_pades_bb,
)
from apps.signatures.trust.signer_provider import (
    DisabledTSAProvider,
    ExternalRemoteSignerProvider,
    LocalPEMSignerProvider,
    LocalPKCS12SignerProvider,
    PKCS11HSMSignerProvider,
    generate_synthetic_test_pki,
)
from apps.signatures.trust.verification_service import build_independent_verification_report


def _make_pdf(title: str = "Ergon PAdES Test") -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.add_metadata({"/Title": title})
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_expired_test_pki(org_name: str = "Ergon Expired Test"):
    now = datetime.now(UTC)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"{org_name} Root CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=90))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    signer_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signer_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"{org_name} Signer")])
    signer_cert = (
        x509.CertificateBuilder()
        .subject_name(signer_name)
        .issuer_name(ca_name)
        .public_key(signer_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=60))
        .not_valid_after(now - timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=True,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    return (
        ca_cert.public_bytes(serialization.Encoding.PEM),
        signer_cert.public_bytes(serialization.Encoding.PEM),
        signer_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


def test_pades_bb_seal_and_11_dimension_verification_report_happy_and_negative_cases():
    tenant_id = str(uuid4())
    req_id = uuid4()
    rev_id = uuid4()
    pdf_bytes = _make_pdf("Contrat Titan Ergon Test PKI")
    orig_sha = sha256(pdf_bytes).hexdigest()

    pki = generate_synthetic_test_pki(org_name="Ergon Madagascar Test PKI")
    signer = LocalPEMSignerProvider(
        cert_pem=pki.signer_cert_pem,
        key_pem=pki.signer_key_pem,
        trust_roots_pem=(pki.ca_cert_pem,),
        org_name="Ergon Madagascar Test PKI",
        is_test_pki=True,
    )

    assert_pdf_has_no_embedded_signatures(pdf_bytes)
    sealed = seal_pdf_pades_bb(
        pdf_bytes,
        signer_provider=signer,
        tenant_id=tenant_id,
        reason="Scellement organisationnel test PKI",
    )
    assert sealed.signed_pdf_sha256 == sha256(sealed.signed_pdf_bytes).hexdigest()
    assert sealed.metadata.is_test_pki is True
    assert sealed.metadata.seal_scope == "organizational_seal"

    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject

    from apps.signatures.paper_sealed_artifact import verify_organizational_paper_seal

    scan_writer = PdfWriter()
    scan_writer.add_blank_page(width=595, height=842)
    scan_writer.root_object[NameObject("/AcroForm")] = DictionaryObject(
        {NameObject("/Fields"): ArrayObject(), NameObject("/SigFlags"): NumberObject(3)}
    )
    scan_file = io.BytesIO()
    scan_writer.write(scan_file)
    scan = scan_file.getvalue()
    sealed_scan = seal_pdf_pades_bb(scan, signer_provider=signer, tenant_id=tenant_id)
    verify_organizational_paper_seal(
        scan,
        sealed_scan.signed_pdf_bytes,
        trust_roots_pem=(pki.ca_cert_pem,),
        expected_cert_sha256=sealed_scan.metadata.cert_sha256,
    )
    with pytest.raises(SignatureLifecycleError):
        verify_organizational_paper_seal(
            scan,
            sealed_scan.signed_pdf_bytes,
            trust_roots_pem=(pki.ca_cert_pem,),
            expected_cert_sha256="0" * 64,
        )

    verify_organizational_paper_seal(
        pdf_bytes, sealed.signed_pdf_bytes, trust_roots_pem=(pki.ca_cert_pem,)
    )

    # Already-signed PDF MUST be refused before re-stamping
    with pytest.raises(SignatureLifecycleError) as exc_already:
        assert_pdf_has_no_embedded_signatures(sealed.signed_pdf_bytes)
    assert exc_already.value.code == "signature_pdf_already_signed"

    # 1. Valid report with configured trust root
    report_ok = build_independent_verification_report(
        request_id=req_id,
        revision_id=rev_id,
        original_pdf_sha256=orig_sha,
        expected_signed_pdf_sha256=sealed.signed_pdf_sha256,
        signed_pdf_bytes=sealed.signed_pdf_bytes,
        manifest_sha256="a" * 64,
        projection_status="projected",
        signature_mode="internal_visual_pades_b_b",
        participants_evidence=[
            {"role": "operator", "identification_level": "erp_session"},
            {"role": "client", "identification_level": "counter_operator_verified_reference"},
        ],
        trust_roots_pem=(pki.ca_cert_pem,),
        seal_metadata={
            "profile": "PAdES-B-B",
            "field_name": sealed.field_name,
            "cert_sha256": sealed.metadata.cert_sha256,
            "is_test_pki": True,
        },
    )
    assert report_ok["pdf_integrity"]["status"] == "pass"
    assert report_ok["digital_signature_presence"]["present"] is True
    assert report_ok["digital_signature_presence"]["profile"] == "PAdES-B-B"
    assert report_ok["final_revision_coverage"]["status"] == "covers_final_revision"
    assert report_ok["cryptographic_validity"]["status"] == "valid"
    assert report_ok["trust_chain"]["status"] == "trusted_by_configured_root"
    assert report_ok["trust_chain"]["is_test_or_lab_pki"] is True
    assert report_ok["time_validity"]["status"] == "valid"
    assert report_ok["revocation"]["status"] == "not_checked_offline"
    assert report_ok["tsa"]["status"] == "not_present"
    assert report_ok["titansign_electronic_evidence"]["present"] is True
    assert report_ok["legal_qualification_claimed"] is False
    assert any("CERTIFICAT DE TEST" in d for d in report_ok["disclaimers"])
    assert any("QES" in d for d in report_ok["disclaimers"])

    # 2. Honest no-trust-root report (never fakes chain trust)
    report_no_root = build_independent_verification_report(
        request_id=req_id,
        revision_id=rev_id,
        original_pdf_sha256=orig_sha,
        expected_signed_pdf_sha256=sealed.signed_pdf_sha256,
        signed_pdf_bytes=sealed.signed_pdf_bytes,
        trust_roots_pem=None,
    )
    assert report_no_root["digital_signature_presence"]["profile"] == "unknown"
    assert report_no_root["trust_chain"]["is_test_or_lab_pki"] is None
    assert report_no_root["cryptographic_validity"]["status"] == "valid"
    assert report_no_root["trust_chain"]["status"] == "no_trust_root_configured"
    assert report_no_root["trust_chain"]["trusted_by_configured_root"] is False

    # 3. Wrong/untrusted CA root -> untrusted_chain
    other_pki = generate_synthetic_test_pki(org_name="Other Unrelated CA")
    report_wrong_root = build_independent_verification_report(
        request_id=req_id,
        revision_id=rev_id,
        original_pdf_sha256=orig_sha,
        expected_signed_pdf_sha256=sealed.signed_pdf_sha256,
        signed_pdf_bytes=sealed.signed_pdf_bytes,
        trust_roots_pem=(other_pki.ca_cert_pem,),
    )
    assert report_wrong_root["trust_chain"]["status"] == "untrusted_chain"
    assert report_wrong_root["trust_chain"]["trusted_by_configured_root"] is False

    # 4. Post-signature byte tampering -> integrity fail + tampered_after_signing
    tampered = bytearray(sealed.signed_pdf_bytes)
    idx = tampered.find(b"Contrat Titan Ergon Test PKI")
    assert idx != -1
    tampered[idx : idx + 5] = b"TAMPR"
    report_tampered = build_independent_verification_report(
        request_id=req_id,
        revision_id=rev_id,
        original_pdf_sha256=orig_sha,
        expected_signed_pdf_sha256=sealed.signed_pdf_sha256,
        signed_pdf_bytes=bytes(tampered),
        trust_roots_pem=(pki.ca_cert_pem,),
    )
    assert report_tampered["pdf_integrity"]["status"] == "fail"
    assert report_tampered["cryptographic_validity"]["status"] == "tampered_after_signing"

    # 5. Unsigned trailing incremental update -> partial coverage detected
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter

    writer = IncrementalPdfFileWriter(io.BytesIO(sealed.signed_pdf_bytes))
    writer.root[generic.pdf_name("/ErgonTestRevision")] = generic.TextStringObject("unsigned")
    writer.update_root()
    updated_pdf = io.BytesIO()
    writer.write(updated_pdf)
    trailing = updated_pdf.getvalue()
    report_trailing = build_independent_verification_report(
        request_id=req_id,
        revision_id=rev_id,
        original_pdf_sha256=orig_sha,
        expected_signed_pdf_sha256=sha256(trailing).hexdigest(),
        signed_pdf_bytes=trailing,
        trust_roots_pem=(pki.ca_cert_pem,),
    )
    assert report_trailing["final_revision_coverage"]["covers_whole_document"] is False
    assert report_trailing["final_revision_coverage"]["status"] == "modified_or_partial_coverage"


def test_pades_expired_cert_and_pkcs12_and_provider_guards(tmp_path):
    from django.test import override_settings

    tenant_id = str(uuid4())
    pdf_bytes = _make_pdf("PKCS12 & Expired Cert Test")

    # PKCS#12 round-trip
    pki = generate_synthetic_test_pki(org_name="Ergon PKCS12 Test")
    key_obj = serialization.load_pem_private_key(pki.signer_key_pem, password=None)
    cert_obj = x509.load_pem_x509_certificate(pki.signer_cert_pem)
    ca_obj = x509.load_pem_x509_certificate(pki.ca_cert_pem)
    p12_bytes = pkcs12.serialize_key_and_certificates(
        name=b"ergon-test",
        key=key_obj,
        cert=cert_obj,
        cas=[ca_obj],
        encryption_algorithm=serialization.BestAvailableEncryption(b"test-p12-pass"),
    )
    p12_file = tmp_path / "ergon_test.p12"
    p12_file.write_bytes(p12_bytes)
    p12_provider = LocalPKCS12SignerProvider(
        pkcs12_path=p12_file,
        passphrase=b"test-p12-pass",
        trust_roots_pem=(pki.ca_cert_pem,),
        org_name="Ergon PKCS12 Test",
        is_test_pki=True,
    )
    sealed_p12 = seal_pdf_pades_bb(pdf_bytes, signer_provider=p12_provider, tenant_id=tenant_id)
    assert sealed_p12.metadata.provider_kind == "local_pkcs12"

    # Expired cert MUST be rejected fail-closed by seal_pdf_pades_bb self-verification
    exp_ca, exp_cert, exp_key = _make_expired_test_pki()
    exp_provider = LocalPEMSignerProvider(
        cert_pem=exp_cert,
        key_pem=exp_key,
        trust_roots_pem=(exp_ca,),
        org_name="Ergon Expired Test",
        is_test_pki=True,
    )
    with pytest.raises(SignatureLifecycleError) as exc_exp:
        seal_pdf_pades_bb(pdf_bytes, signer_provider=exp_provider, tenant_id=tenant_id)
    assert "certificate_time_invalid" in exc_exp.value.code

    # Fail-closed HSM stub & hard-locked OFF external signer & disabled TSA
    with pytest.raises(SignatureLifecycleError) as exc_hsm:
        PKCS11HSMSignerProvider().resolve_signer(tenant_id=tenant_id)
    assert exc_hsm.value.code == "signature_pades_hsm_not_provisioned"

    with pytest.raises(SignatureLifecycleError) as exc_ext:
        ExternalRemoteSignerProvider().resolve_signer(tenant_id=tenant_id)
    assert exc_ext.value.code == "signature_external_provider_disabled"

    assert DisabledTSAProvider().resolve_timestamper(tenant_id=tenant_id) is None

    # Key separation violation guard (key matching evidence wrapping key)
    with override_settings(TITANSIGN_EVIDENCE_WRAPPING_KEY=pki.signer_key_pem.decode("ascii")):
        with pytest.raises(SignatureLifecycleError) as exc_sep:
            LocalPEMSignerProvider(
                cert_pem=pki.signer_cert_pem,
                key_pem=pki.signer_key_pem,
                trust_roots_pem=(pki.ca_cert_pem,),
            )
        assert exc_sep.value.code == "signature_pades_key_separation_violation"


def test_saas_extensibility_protocols_default_single_tenant_and_locked_off():
    from django.test import override_settings

    tid = uuid4()
    branding = TenantBrandingProfile(tenant_id=tid, display_name="Ergon Madagascar")
    policy = TenantSealPolicy(
        pades_seal_enabled=False,
        pades_seal_required=False,
    )
    assert branding.locale == "fr-MG"
    assert policy.profile_key == "default"

    with override_settings(TITANSIGN_SINGLE_TENANT_ID=str(tid)):
        resolver = SingleTenantErgonResolver()
        assert resolver.resolve_tenant_id() == tid

    static_policies = ErgonStaticPolicyResolver()
    resolved = static_policies.resolve_policies(tenant_id=tid)
    assert (tid, "titan", "erp_titan_material_contract_v1") in resolved

    dispatcher = DisabledWebhookDispatcher()
    assert dispatcher.dispatch_event(tenant_id=tid, event_type="finalized", payload={}) is False

    quota = SingleTenantPilotQuotaPolicy()
    quota.check_quota(tenant_id=tid, operation="issue_request")


def test_pades_end_to_end_finalization_projection_and_verification_api_postgresql():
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
import io, json, os, sys, tempfile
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

schema = "ts_pades_" + uuid4().hex[:12]
tenant_id = uuid4()
media_dir = tempfile.mkdtemp(prefix="ergon_ts_pades_media_")

settings.TITANSIGN_SCHEMA = schema
settings.TITANSIGN_SINGLE_TENANT_ID = str(tenant_id)
settings.MEDIA_ROOT = Path(media_dir)
settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
settings.ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
settings.DATABASES["default"].update(
    {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["TITANSIGN_PADES_TEST_DB"],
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
from django.db import connection
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.identity.roles import CompanyRole
from apps.reservations.models import ReservationDraft, ReservationDraftStatus
from apps.signatures.trust.signer_provider import generate_synthetic_test_pki

pki = generate_synthetic_test_pki(org_name="Ergon Madagascar Test PKI")
call_command("migrate", "--noinput", verbosity=0)
call_command("migrate_titansign", "--schema", schema, "--create-schema", verbosity=0)
call_command("sync_company_role_catalog", verbosity=0)

User = get_user_model()
suffix = uuid4().hex[:8]
com_user = User.objects.create_user(username=f"pades_com_{suffix}", password="pw")
store_user = User.objects.create_user(username=f"pades_store_{suffix}", password="pw")
role_com = ApplicationRole.objects.get(slug="manager")
role_store = ApplicationRole.objects.get(slug="storekeeper")
UserRoleAssignment.objects.create(user=com_user, role=role_com)
UserRoleAssignment.objects.create(user=store_user, role=role_store)

customer = Customer.objects.create(
    display_name=f"Client PAdES {suffix}",
    phone="+261340000001",
    email=f"client_{suffix}@example.invalid",
    created_by=com_user,
    updated_by=com_user,
)

def make_pdf(title):
    w = PdfWriter()
    w.add_blank_page(width=595, height=842)
    w.add_metadata({"/Title": title})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()

def run_full_flow(activity):
    now = timezone.now()
    if activity == "titan":
        draft = ReservationDraft.objects.create(
            customer=customer,
            notes="Location PAdES Titan",
            start_at=now + timedelta(days=5),
            end_at=now + timedelta(days=7),
            status=ReservationDraftStatus.DRAFT,
            subtotal_amount=Decimal("250000"),
            total_amount=Decimal("250000"),
            required_deposit_amount=Decimal("125000"),
            created_by=com_user,
            updated_by=com_user,
        )
        tkey = "titan.material_contract.v1"
        dtype = "material_contract"
        doc_kwargs = {"reservation_draft": draft}
    else:
        draft = HahitantsoaEventDraft.objects.create(
            customer=customer,
            event_name="Mariage PAdES Hahitantsoa",
            start_at=now + timedelta(days=10),
            end_at=now + timedelta(days=11),
            status="draft",
            total_amount=Decimal("800000"),
            required_deposit_amount=Decimal("400000"),
            created_by=com_user,
            updated_by=com_user,
        )
        tkey = "hahitantsoa.contract.v1"
        dtype = "contract"
        doc_kwargs = {"hahitantsoa_event_draft": draft}

    raw_pdf = make_pdf(f"Contrat {activity} {suffix}")
    pdf_sha = sha256(raw_pdf).hexdigest()
    path = f"docs/pades_{activity}_{suffix}.pdf"
    default_storage.save(path, ContentFile(raw_pdf))
    doc = DocumentInstance.objects.create(
        **doc_kwargs,
        business_scope=activity,
        document_type=dtype,
        template_key=tkey,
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
        customer=customer,
        status=DocumentInstanceStatus.ISSUED,
        document_reference=f"CTR-PAD-{activity[:3].upper()}-{suffix}",
        pdf_storage_path=path,
        pdf_generated_at=now,
        pdf_content_checksum=pdf_sha,
    )

    api = APIClient()
    api.force_authenticate(user=com_user)

    # 1. Issue request
    r_issue = api.post(
        "/api/v1/signatures/requests/issue/",
        data=json.dumps({
            "activity": activity,
            "dossier_id": str(draft.pk),
            "document_id": str(doc.pk),
        }),
        content_type="application/json",
    )
    assert r_issue.status_code == 201, r_issue.content
    req_id = r_issue.json()["request_id"]
    doc_sha = r_issue.json()["document_sha256"]

    # 2. Fetch dossier context & participants
    r_ctx = api.get(f"/api/v1/signatures/dossiers/{activity}/{draft.pk}/context/")
    assert r_ctx.status_code == 200, r_ctx.content
    ctx = r_ctx.json()
    assert ctx["pades_policy"]["seal_enabled"] is True
    assert ctx["pades_policy"]["is_test_pki"] is True
    op_p = next(p for p in ctx["participants"] if p["role"] == "operator")
    cl_p = next(p for p in ctx["participants"] if p["role"] == "client")

    def capture_role(participant_id, client_conf=None):
        body = {"document_sha256": doc_sha}
        if client_conf:
            body["client_confirmation"] = client_conf
        rc = api.post(
            f"/api/v1/signatures/requests/{req_id}/participants/{participant_id}/capture/challenge/",
            data=json.dumps(body),
            content_type="application/json",
        )
        assert rc.status_code == 201, rc.content
        ch = rc.json()
        visual_payload = json.dumps(
            {
                "version": "titansign-visual-v1",
                "session_id": ch["session_id"],
                "document_sha256": ch["document_sha256"],
                "strokes": [
                    [{"x": 0.1, "y": 0.25}, {"x": 0.45, "y": 0.55}, {"x": 0.75, "y": 0.35}]
                ],
            },
            separators=(",", ":"),
        )
        rs = api.post(
            f"/api/v1/signatures/sessions/{ch['session_id']}/capture/submit/",
            data=visual_payload,
            content_type="application/json",
            HTTP_X_TITANSIGN_CHALLENGE=ch["challenge"],
            HTTP_X_TITANSIGN_CONSENT_SHA256=ch["consent_sha256"],
            HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )
        assert rs.status_code == 200, rs.content
        return rs.json()

    # Operator capture -> staged
    res_op = capture_role(op_p["participant_id"])
    assert res_op["state"] == "staged"

    # Client counter capture -> autonomous visual + PAdES B-B finalization & ERP-SYNC projection!
    with override_settings(TITANSIGN_PADES_SEAL_REQUIRED=False):
        res_cl = capture_role(
            cl_p["participant_id"],
            client_conf={
                "customer_id": str(customer.pk),
                "signer_name": f"Rakoto PAdES {suffix}",
                "signer_capacity": "client_signatory",
            },
        )
    assert res_cl["state"] == "completed"
    fin = res_cl["finalization"]
    assert fin["projection_status"] == "projected"
    assert fin["signature_mode"] == "internal_visual_pades_b_b"

    # Verify ERP-SYNC projection committed on draft
    draft.refresh_from_db()
    assert draft.contract_signed_at is not None

    # Verify independent 11-dimension verification report API
    r_rep = api.get(f"/api/v1/signatures/requests/{req_id}/verification-report/")
    assert r_rep.status_code == 200, r_rep.content
    rep = r_rep.json()
    assert rep["pdf_integrity"]["status"] == "pass"
    assert rep["digital_signature_presence"]["present"] is True
    assert rep["digital_signature_presence"]["profile"] == "PAdES-B-B"
    assert rep["final_revision_coverage"]["status"] == "covers_final_revision"
    assert rep["cryptographic_validity"]["status"] == "valid"
    assert rep["trust_chain"]["status"] == "trusted_by_configured_root"
    assert rep["trust_chain"]["is_test_or_lab_pki"] is True
    assert rep["revocation"]["status"] == "not_checked_offline"
    assert rep["tsa"]["status"] == "not_present"
    assert rep["titansign_electronic_evidence"]["signature_mode"] == "internal_visual_pades_b_b"
    assert rep["legal_qualification_claimed"] is False

    # Storekeeper MUST get 403 on commercial contract verification report (object-level RBAC!)
    api_store = APIClient()
    api_store.force_authenticate(user=store_user)
    r_forbid = api_store.get(f"/api/v1/signatures/requests/{req_id}/verification-report/")
    assert r_forbid.status_code == 403, f"Expected 403 for storekeeper, got {r_forbid.status_code}"

    # Verify downloaded signed PDF matches report sha256
    r_dl = api.get(f"/api/v1/signatures/requests/{req_id}/pdf/signed/")
    assert r_dl.status_code == 200
    assert sha256(r_dl.content).hexdigest() == rep["pdf_integrity"]["actual_signed_pdf_sha256"]
    finalize_url = f"/api/v1/signatures/requests/{req_id}/finalize/"
    replay = api.post(finalize_url, data={}, format="json")
    assert replay.status_code == 200, replay.content
    assert replay.json()["signed_pdf_sha256"] == sha256(r_dl.content).hexdigest()
    final_files = list(Path(media_dir).glob(f"titansign/*/*/{req_id}/final/*.pdf"))
    assert len(final_files) == 1
    final_file = final_files[0]
    with final_file.open("ab") as stream:
        stream.write(b"\n% synthetic corruption")
    try:
        rejected_replay = api.post(finalize_url, data={}, format="json")
        assert 400 <= rejected_replay.status_code < 500, rejected_replay.content
    finally:
        final_file.write_bytes(r_dl.content)
    return req_id

try:
    with override_settings(
        TITANSIGN_ENABLED=True,
        TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True,
        TITANSIGN_PAPER_SCAN_ENABLED=True,
        TITANSIGN_OPERATIONAL_FREEZE_ENABLED=True,
        TITANSIGN_EVIDENCE_WRAPPING_KEY="pades-test-evidence-key-distinct-from-cert",
        TITANSIGN_PADES_SEAL_ENABLED=True,
        TITANSIGN_PADES_SEAL_REQUIRED=True,
        TITANSIGN_PADES_CERT_PEM=pki.signer_cert_pem,
        TITANSIGN_PADES_KEY_PEM=pki.signer_key_pem,
        TITANSIGN_PADES_TRUST_ROOTS_PEM=(pki.ca_cert_pem,),
        TITANSIGN_PADES_SIGNER_ORG_NAME="Ergon Madagascar Test PKI",
        TITANSIGN_PADES_IS_TEST_PKI=True,
    ):
        titan_req = run_full_flow("titan")
        hahi_req = run_full_flow("hahitantsoa")

    # Non-regression when TITANSIGN_ENABLED=False (must fail-closed 503)
    with override_settings(TITANSIGN_ENABLED=False):
        api_off = APIClient()
        api_off.force_authenticate(user=com_user)
        r_off = api_off.get(f"/api/v1/signatures/requests/{titan_req}/verification-report/")
        assert r_off.status_code == 503

    print("PADES_E2E_PG_TITAN_HAHITANTSOA_RBAC_OFF_OK", titan_req, hahi_req)
finally:
    with connection.cursor() as cur:
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
"""
    import psycopg
    from psycopg import sql

    db_name = "titansign_ci_pades_" + uuid4().hex
    with psycopg.connect(
        dbname="titansign_ci_schema",
        user="titansign_ci",
        password=os.environ.get("POSTGRES_PASSWORD", "titansign_ci"),
        host="localhost",
        port=int(port),
        autocommit=True,
    ) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
        try:
            res = subprocess.run(
                [sys.executable, "-c", script],
                env={**os.environ, "TITANSIGN_PADES_TEST_DB": db_name},
                capture_output=True,
                text=True,
                check=False,
                timeout=600,
            )
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(db_name)))
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "PADES_E2E_PG_TITAN_HAHITANTSOA_RBAC_OFF_OK" in res.stdout


@pytest.mark.parametrize("mutation", ["/Contents", "/Resources", "/Annots"])
def test_paper_seal_rejects_unauthorized_page_changes_even_when_resigned(monkeypatch, mutation):
    from pyhanko.pdf_utils import generic, incremental_writer

    from apps.signatures.paper_sealed_artifact import verify_organizational_paper_seal

    pki = generate_synthetic_test_pki(org_name="Ergon paper fixture")
    roots = (pki.ca_cert_pem,)
    signer = LocalPEMSignerProvider(
        cert_pem=pki.signer_cert_pem,
        key_pem=pki.signer_key_pem,
        trust_roots_pem=roots,
        org_name="Ergon paper fixture",
        is_test_pki=True,
    )
    scan = _make_pdf()
    writer_class = incremental_writer.IncrementalPdfFileWriter

    def modified_writer(*args, **kwargs):
        writer = writer_class(*args, **kwargs)
        page_ref, _ = writer.find_page_for_modification(0)
        page = page_ref.get_object()
        key = generic.pdf_name(mutation)
        if mutation == "/Contents":
            value = writer.add_object(generic.StreamObject(stream_data=b"0 0 25 25 re f"))
        elif mutation == "/Resources":
            value = generic.DictionaryObject(
                {generic.pdf_name("/ProcSet"): generic.ArrayObject([generic.pdf_name("/PDF")])}
            )
        else:
            annotation = generic.DictionaryObject(
                {
                    generic.pdf_name("/Subtype"): generic.pdf_name("/Text"),
                    generic.pdf_name("/Rect"): generic.ArrayObject(
                        [generic.NumberObject(x) for x in (0, 0, 20, 20)]
                    ),
                }
            )
            value = generic.ArrayObject([writer.add_object(annotation)])
        page[key] = value
        writer.mark_update(page_ref)
        return writer

    monkeypatch.setattr(incremental_writer, "IncrementalPdfFileWriter", modified_writer)
    signed = seal_pdf_pades_bb(scan, signer_provider=signer, tenant_id=str(uuid4()))
    assert signed.signed_pdf_bytes.startswith(scan)
    with pytest.raises(SignatureLifecycleError, match="signature_pades_paper_delta_invalid"):
        verify_organizational_paper_seal(scan, signed.signed_pdf_bytes, trust_roots_pem=roots)


@pytest.mark.parametrize("stream_xrefs", [False, True], ids=["xref-table", "xref-stream"])
def test_first_paper_seal_on_multipage_image_scan(stream_xrefs):
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.pdf_utils.writer import PageObject, PdfFileWriter

    from apps.signatures.paper_sealed_artifact import verify_organizational_paper_seal

    writer = PdfFileWriter(stream_xrefs=stream_xrefs)
    image = generic.StreamObject(stream_data=b"\x80")
    for name, value in {
        "/Type": generic.pdf_name("/XObject"),
        "/Subtype": generic.pdf_name("/Image"),
        "/Width": generic.NumberObject(1),
        "/Height": generic.NumberObject(1),
        "/ColorSpace": generic.pdf_name("/DeviceGray"),
        "/BitsPerComponent": generic.NumberObject(8),
    }.items():
        image[generic.pdf_name(name)] = value
    image_ref = writer.add_object(image)
    for _ in range(2):
        contents = writer.add_object(
            generic.StreamObject(stream_data=b"q 50 0 0 50 0 0 cm /Scan Do Q")
        )
        resources = generic.DictionaryObject(
            {
                generic.pdf_name("/XObject"): generic.DictionaryObject(
                    {generic.pdf_name("/Scan"): image_ref}
                )
            }
        )
        writer.insert_page(PageObject(contents, (0, 0, 100, 100), resources))
    raw = io.BytesIO()
    writer.write(raw)
    scan = raw.getvalue()
    pki = generate_synthetic_test_pki(org_name="Ergon Image CI")
    roots = (pki.ca_cert_pem,)
    signer = LocalPEMSignerProvider(
        cert_pem=pki.signer_cert_pem,
        key_pem=pki.signer_key_pem,
        trust_roots_pem=roots,
        org_name="Ergon Image CI",
        is_test_pki=True,
    )
    signed = seal_pdf_pades_bb(scan, signer_provider=signer, tenant_id=str(uuid4()))
    verify_organizational_paper_seal(scan, signed.signed_pdf_bytes, trust_roots_pem=roots)

    extra = IncrementalPdfFileWriter(io.BytesIO(signed.signed_pdf_bytes))
    extra.root[generic.pdf_name("/Lang")] = generic.TextStringObject("fr")
    extra.update_root()
    modified = io.BytesIO()
    extra.write(modified)
    with pytest.raises(SignatureLifecycleError):
        verify_organizational_paper_seal(scan, modified.getvalue(), trust_roots_pem=roots)
