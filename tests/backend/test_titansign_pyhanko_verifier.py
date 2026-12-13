"""Strict offline pyHanko PAdES verifier tests with synthetic in-memory certificates."""

from __future__ import annotations

import builtins
import io
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest

from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_finalization import verify_operational_finalization_binding
from apps.signatures.operational_issuance import OperationalTarget
from apps.signatures.operational_revision_store import OperationalRevision
from apps.signatures.outbox_store import OutboxCandidate
from apps.signatures.trust.pyhanko_verifier import (
    make_strict_pyhanko_callback,
    verify_pdf_pades_strict,
)


def _minimal_pdf() -> bytes:
    """Deterministic minimal valid 1-page PDF (no external library needed)."""
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>\nendobj\n",
    ]
    buf = bytearray(b"%PDF-1.7\n")
    offsets = []
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    trailer = f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    buf.extend(trailer.encode("ascii"))
    return bytes(buf)


def _generate_synthetic_ca_and_signer(cn_prefix: str = "ErgonSynthetic"):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.now(UTC)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"{cn_prefix} Root CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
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
    signer_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"{cn_prefix} Signer")])
    signer_cert = (
        x509.CertificateBuilder()
        .subject_name(signer_name)
        .issuer_name(ca_name)
        .public_key(signer_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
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
    ca_pem = ca_cert.public_bytes(serialization.Encoding.PEM)
    signer_pem = signer_cert.public_bytes(serialization.Encoding.PEM)
    signer_key_pem = signer_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return ca_pem, signer_pem, signer_key_pem


def _sign_pdf_synthetic(
    pdf_bytes: bytes, *, ca_pem: bytes, signer_pem: bytes, signer_key_pem: bytes
) -> bytes:
    from asn1crypto import keys as asn1_keys
    from asn1crypto import pem as asn1_pem
    from asn1crypto import x509 as asn1_x509
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    _, _, cert_der = asn1_pem.unarmor(signer_pem)
    _, _, ca_der = asn1_pem.unarmor(ca_pem)
    _, _, key_der = asn1_pem.unarmor(signer_key_pem)
    cert_registry = SimpleCertificateStore()
    cert_registry.register(asn1_x509.Certificate.load(ca_der))
    signer = signers.SimpleSigner(
        signing_cert=asn1_x509.Certificate.load(cert_der),
        signing_key=asn1_keys.PrivateKeyInfo.load(key_der),
        cert_registry=cert_registry,
    )
    writer = IncrementalPdfFileWriter(io.BytesIO(pdf_bytes))
    out = io.BytesIO()
    signers.sign_pdf(
        writer,
        signers.PdfSignatureMetadata(field_name="TitanSignErgon"),
        signer=signer,
        output=out,
    )
    return out.getvalue()


def test_pyhanko_verifier_rejects_invalid_and_empty_inputs():
    dummy_root = (b"synthetic-root-placeholder",)
    res_bad = verify_pdf_pades_strict(b"not-a-pdf", trust_roots_pem=dummy_root)
    assert res_bad.verified is False
    assert res_bad.reason == "invalid_pdf"

    res_empty = verify_pdf_pades_strict(b"", trust_roots_pem=dummy_root)
    assert res_empty.verified is False
    assert res_empty.reason == "invalid_pdf_size"

    with pytest.raises(SignatureLifecycleError, match="signature_pades_invalid_min_signatures"):
        verify_pdf_pades_strict(
            _minimal_pdf(), trust_roots_pem=dummy_root, expected_min_signatures=0
        )


def test_pyhanko_verifier_fail_closed_when_dependency_missing(monkeypatch):
    dummy_root = (b"synthetic-root-placeholder",)
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("pyhanko"):
            raise ImportError("simulated missing pyhanko")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    res = verify_pdf_pades_strict(_minimal_pdf(), trust_roots_pem=dummy_root)
    assert res.verified is False
    assert res.reason == "verifier_unavailable"


def test_pyhanko_strict_verifier_valid_tampered_untrusted_and_callback():
    pytest.importorskip("pyhanko")
    pytest.importorskip("cryptography")
    orig_pdf = _minimal_pdf()
    ca_pem, signer_pem, signer_key_pem = _generate_synthetic_ca_and_signer("ErgonTrusted")
    other_ca_pem, _, _ = _generate_synthetic_ca_and_signer("ErgonUntrusted")

    # 1. Unsigned PDF rejected
    unsigned_res = verify_pdf_pades_strict(orig_pdf, trust_roots_pem=(ca_pem,))
    assert unsigned_res.verified is False
    assert unsigned_res.reason == "no_embedded_signature"

    # 2. Valid signed PDF accepted
    signed_pdf = _sign_pdf_synthetic(
        orig_pdf, ca_pem=ca_pem, signer_pem=signer_pem, signer_key_pem=signer_key_pem
    )
    valid_res = verify_pdf_pades_strict(signed_pdf, trust_roots_pem=(ca_pem,))
    assert valid_res.verified is True
    assert valid_res.reason == "ok"
    assert valid_res.signature_count == 1
    assert valid_res.signatures[0].intact is True
    assert valid_res.signatures[0].valid is True
    assert valid_res.signatures[0].trusted is True
    assert valid_res.signatures[0].bottom_line is True

    # 3. Tampered PDF bytes MUST be rejected even if pyHanko keeps status.valid=True
    tampered_pdf = signed_pdf.replace(b"/MediaBox [0 0 612 792]", b"/MediaBox [0 0 612 793]", 1)
    assert tampered_pdf != signed_pdf
    tampered_res = verify_pdf_pades_strict(tampered_pdf, trust_roots_pem=(ca_pem,))
    assert tampered_res.verified is False
    assert tampered_res.reason == "document_modified_after_signature"
    assert tampered_res.signatures[0].intact is False
    assert tampered_res.signatures[0].bottom_line is False

    # 4. Untrusted CA root MUST be rejected
    untrusted_res = verify_pdf_pades_strict(signed_pdf, trust_roots_pem=(other_ca_pem,))
    assert untrusted_res.verified is False
    assert untrusted_res.reason == "untrusted_signer_certificate"
    assert untrusted_res.signatures[0].trusted is False
    assert untrusted_res.signatures[0].bottom_line is False

    # 5. Direct integration with operational_finalization.verify_operational_finalization_binding
    tenant_id = uuid4()
    revision_id = uuid4()
    request_id = uuid4()
    orig_sha = sha256(orig_pdf).hexdigest()
    signed_sha = sha256(signed_pdf).hexdigest()
    revision = OperationalRevision(
        target=OperationalTarget(
            tenant_id=tenant_id,
            activity="titan",
            dossier_id=uuid4(),
            document_id=uuid4(),
            revision_id=revision_id,
            event_id=uuid4(),
        ),
        template_key="titan.delivery_note.v1",
        application_id=uuid4(),
        pdf_sha256=orig_sha,
        pdf_bytes=orig_pdf,
    )
    binding = FinalizationBinding(
        tenant_id=tenant_id,
        request_id=request_id,
        revision_id=revision_id,
        original_sha256=orig_sha,
        policy_sha256="a" * 64,
        final_sha256=signed_sha,
        roles=(
            ExpectedRoleEvidence(
                participant_id=uuid4(),
                role="client",
                evidence_id=uuid4(),
                manifest_sha256="b" * 64,
                key_ref="ergon-v1",
            ),
        ),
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
    callback = make_strict_pyhanko_callback(trust_roots_pem=(ca_pem,))
    receipt = verify_operational_finalization_binding(
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=signed_pdf,
        verify_signed_pdf=callback,
    )
    assert receipt.signed_pdf_sha256 == signed_sha

    tampered_sha = sha256(tampered_pdf).hexdigest()
    tampered_binding = FinalizationBinding(
        tenant_id=tenant_id,
        request_id=request_id,
        revision_id=revision_id,
        original_sha256=orig_sha,
        policy_sha256="a" * 64,
        final_sha256=tampered_sha,
        roles=binding.roles,
    )
    tampered_cand = OutboxCandidate(
        event_id=candidate.event_id,
        tenant_id=tenant_id,
        request_id=request_id,
        revision_id=revision_id,
        original_sha256=orig_sha,
        final_sha256=tampered_sha,
        manifest_sha256=finalization_manifest(tampered_binding),
    )
    with pytest.raises(
        SignatureLifecycleError, match="signature_pades_failed:document_modified_after_signature"
    ):
        verify_operational_finalization_binding(
            revision=revision,
            binding=tampered_binding,
            candidate=tampered_cand,
            signed_pdf_bytes=tampered_pdf,
            verify_signed_pdf=callback,
        )
