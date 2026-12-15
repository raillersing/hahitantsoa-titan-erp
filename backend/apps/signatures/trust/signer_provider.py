"""Pluggable PDF cryptographic signer provider abstraction (LOT D & LOT J).

Strict cryptographic separation invariants:
- PDF signing keys (`TITANSIGN_PADES_*`) are STRICTLY SEPARATE from TitanSign
  evidence vault wrapping keys (`TITANSIGN_EVIDENCE_WRAPPING_KEY`,
  `TITANSIGN_EVIDENCE_KEYRING_JSON`). Any key overlap fails closed.
- Supports local PEM & PKCS#12 signers (synthetic/test PKI or future enterprise
  organizational cert) and defines fail-closed provider contracts for future
  PKCS#11/HSM, external TSP, and RFC 3161 TSA integrations.
- NEVER calls any live external CA/TSA/KMS/provider.
- NEVER generates production certificates and NEVER presents a test/self-signed
  or organizational certificate as a personal client signature or legal QES.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Protocol

from django.conf import settings

from apps.signatures.config import (
    is_external_provider_enabled,
    is_pades_seal_enabled,
    is_pades_test_pki,
)
from apps.signatures.lifecycle import SignatureLifecycleError


@dataclass(frozen=True, slots=True)
class PDFSignerMetadata:
    """Non-secret metadata describing the active PDF signing certificate & scope."""

    provider_kind: str  # "local_pem" | "local_pkcs12" | "pkcs11_hsm" | "external_tsp"
    seal_scope: str  # Always "organizational_seal" for Ergon server-side sealing
    org_name: str
    cert_subject: str
    cert_issuer: str
    cert_serial_hex: str
    cert_sha256: str
    cert_not_before_utc: datetime
    cert_not_after_utc: datetime
    is_test_pki: bool
    is_self_signed: bool


@dataclass(frozen=True, slots=True)
class ResolvedPDFSigner:
    """Resolved pyHanko signer + metadata + trust roots + optional TSA."""

    signer: object
    metadata: PDFSignerMetadata
    trust_roots_pem: tuple[bytes, ...]
    timestamper: object | None = None


class TSAProvider(Protocol):
    """Future RFC 3161 trusted timestamping abstraction (offline/disabled by default)."""

    def resolve_timestamper(self, *, tenant_id: str) -> object | None: ...


class DisabledTSAProvider:
    """Default offline TSA provider — zero outbound network calls."""

    def resolve_timestamper(self, *, tenant_id: str) -> object | None:
        return None


class PDFSignerProvider(Protocol):
    """Tenant-scoped cryptographic PDF signer provider abstraction."""

    def resolve_signer(
        self, *, tenant_id: str, profile_key: str = "default"
    ) -> ResolvedPDFSigner: ...

    def trust_roots_for_tenant(self, *, tenant_id: str) -> tuple[bytes, ...]: ...


def _assert_key_separated_from_evidence_vault(raw_signing_key_bytes: bytes) -> None:
    """Fail closed if PDF signing key material overlaps evidence vault wrapping keys."""
    evidence_single = str(getattr(settings, "TITANSIGN_EVIDENCE_WRAPPING_KEY", "") or "").strip()
    evidence_keyring = str(getattr(settings, "TITANSIGN_EVIDENCE_KEYRING_JSON", "") or "").strip()
    key_text = raw_signing_key_bytes.decode("utf-8", errors="ignore").strip()
    if evidence_single and (
        hmac.compare_digest(key_text, evidence_single) or evidence_single in key_text
    ):
        raise SignatureLifecycleError("signature_pades_key_separation_violation")
    if evidence_keyring and key_text and key_text in evidence_keyring:
        raise SignatureLifecycleError("signature_pades_key_separation_violation")


def _extract_cert_metadata(
    cert_der_or_pem: bytes,
    *,
    provider_kind: str,
    org_name: str,
    is_test_pki: bool,
) -> PDFSignerMetadata:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    if b"-----BEGIN CERTIFICATE-----" in cert_der_or_pem:
        cert = x509.load_pem_x509_certificate(cert_der_or_pem)
    else:
        cert = x509.load_der_x509_certificate(cert_der_or_pem)

    subject = cert.subject.rfc4514_string()
    issuer = cert.issuer.rfc4514_string()
    return PDFSignerMetadata(
        provider_kind=provider_kind,
        seal_scope="organizational_seal",
        org_name=org_name,
        cert_subject=subject,
        cert_issuer=issuer,
        cert_serial_hex=format(cert.serial_number, "x"),
        cert_sha256=cert.fingerprint(hashes.SHA256()).hex(),
        cert_not_before_utc=cert.not_valid_before_utc,
        cert_not_after_utc=cert.not_valid_after_utc,
        is_test_pki=is_test_pki,
        is_self_signed=(cert.subject == cert.issuer),
    )


def _split_pem_certificates(pem_bundle: bytes) -> tuple[bytes, ...]:
    marker = b"-----END CERTIFICATE-----"
    parts: list[bytes] = []
    remaining = pem_bundle
    while marker in remaining:
        chunk, remaining = remaining.split(marker, 1)
        begin_idx = chunk.find(b"-----BEGIN CERTIFICATE-----")
        if begin_idx != -1:
            parts.append(chunk[begin_idx:] + marker + b"\n")
    return tuple(parts)


class LocalPEMSignerProvider:
    """Local PEM certificate + private key organizational PAdES signer (test/internal PKI)."""

    def __init__(
        self,
        *,
        cert_pem: bytes,
        key_pem: bytes,
        trust_roots_pem: tuple[bytes, ...],
        org_name: str = "Ergon",
        key_passphrase: bytes | None = None,
        is_test_pki: bool = True,
        tsa_provider: TSAProvider | None = None,
    ) -> None:
        if type(cert_pem) is not bytes or not cert_pem.strip():
            raise SignatureLifecycleError("signature_pades_signer_unavailable")
        if type(key_pem) is not bytes or not key_pem.strip():
            raise SignatureLifecycleError("signature_pades_signer_unavailable")
        if not isinstance(trust_roots_pem, tuple) or not trust_roots_pem:
            raise SignatureLifecycleError("signature_pades_trust_roots_required")
        _assert_key_separated_from_evidence_vault(key_pem)
        self._cert_pem = cert_pem
        self._key_pem = key_pem
        self._trust_roots_pem = trust_roots_pem
        self._org_name = org_name
        self._key_passphrase = key_passphrase
        self._is_test_pki = is_test_pki
        self._tsa_provider = tsa_provider or DisabledTSAProvider()

    def trust_roots_for_tenant(self, *, tenant_id: str) -> tuple[bytes, ...]:
        return self._trust_roots_pem

    def resolve_signer(self, *, tenant_id: str, profile_key: str = "default") -> ResolvedPDFSigner:
        try:
            from asn1crypto import keys as asn1_keys
            from asn1crypto import pem as asn1_pem
            from asn1crypto import x509 as asn1_x509
            from cryptography.hazmat.primitives import serialization
            from pyhanko.sign import signers
        except ImportError:
            raise SignatureLifecycleError("signature_pades_signer_unavailable") from None

        try:
            priv_obj = serialization.load_pem_private_key(
                self._key_pem, password=self._key_passphrase
            )
            pkcs8_der = priv_obj.private_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
            asn1_key = asn1_keys.PrivateKeyInfo.load(pkcs8_der)
            cert_pems = _split_pem_certificates(self._cert_pem)
            if not cert_pems:
                raise ValueError("missing certificate PEM")
            leaf_pem = cert_pems[0]
            leaf_asn1 = asn1_x509.Certificate.load(asn1_pem.unarmor(leaf_pem)[2])
            chain_asn1 = [asn1_x509.Certificate.load(asn1_pem.unarmor(c)[2]) for c in cert_pems[1:]]
            signer = signers.SimpleSigner(
                signing_cert=leaf_asn1,
                signing_key=asn1_key,
                cert_registry=signers.SimpleCertificateStore.from_certs(chain_asn1)
                if chain_asn1
                else None,
            )
            metadata = _extract_cert_metadata(
                leaf_pem,
                provider_kind="local_pem",
                org_name=self._org_name,
                is_test_pki=self._is_test_pki,
            )
        except SignatureLifecycleError:
            raise
        except Exception:
            raise SignatureLifecycleError("signature_pades_signer_unavailable") from None

        return ResolvedPDFSigner(
            signer=signer,
            metadata=metadata,
            trust_roots_pem=self._trust_roots_pem,
            timestamper=self._tsa_provider.resolve_timestamper(tenant_id=tenant_id),
        )


class LocalPKCS12SignerProvider:
    """Password-protected PKCS#12 (.p12/.pfx) local organizational PAdES signer."""

    def __init__(
        self,
        *,
        pkcs12_path: str | Path,
        passphrase: bytes | None,
        trust_roots_pem: tuple[bytes, ...],
        org_name: str = "Ergon",
        is_test_pki: bool = True,
        tsa_provider: TSAProvider | None = None,
    ) -> None:
        self._path = Path(pkcs12_path)
        if not self._path.is_file() or self._path.is_symlink():
            raise SignatureLifecycleError("signature_pades_signer_unavailable")
        if not isinstance(trust_roots_pem, tuple) or not trust_roots_pem:
            raise SignatureLifecycleError("signature_pades_trust_roots_required")
        self._passphrase = passphrase
        self._trust_roots_pem = trust_roots_pem
        self._org_name = org_name
        self._is_test_pki = is_test_pki
        self._tsa_provider = tsa_provider or DisabledTSAProvider()

    def trust_roots_for_tenant(self, *, tenant_id: str) -> tuple[bytes, ...]:
        return self._trust_roots_pem

    def resolve_signer(self, *, tenant_id: str, profile_key: str = "default") -> ResolvedPDFSigner:
        try:
            from pyhanko.sign import signers
        except ImportError:
            raise SignatureLifecycleError("signature_pades_signer_unavailable") from None
        try:
            signer = signers.SimpleSigner.load_pkcs12(
                pfx_file=str(self._path), passphrase=self._passphrase
            )
            if signer is None or signer.signing_cert is None:
                raise SignatureLifecycleError("signature_pades_signer_unavailable")
            metadata = _extract_cert_metadata(
                signer.signing_cert.dump(),
                provider_kind="local_pkcs12",
                org_name=self._org_name,
                is_test_pki=self._is_test_pki,
            )
        except SignatureLifecycleError:
            raise
        except Exception:
            raise SignatureLifecycleError("signature_pades_signer_unavailable") from None

        return ResolvedPDFSigner(
            signer=signer,
            metadata=metadata,
            trust_roots_pem=self._trust_roots_pem,
            timestamper=self._tsa_provider.resolve_timestamper(tenant_id=tenant_id),
        )


class PKCS11HSMSignerProvider:
    """Future PKCS#11 / HSM organizational signer contract (fail-closed until provisioned)."""

    def trust_roots_for_tenant(self, *, tenant_id: str) -> tuple[bytes, ...]:
        raise SignatureLifecycleError("signature_pades_hsm_not_provisioned")

    def resolve_signer(self, *, tenant_id: str, profile_key: str = "default") -> ResolvedPDFSigner:
        raise SignatureLifecycleError("signature_pades_hsm_not_provisioned")


class ExternalRemoteSignerProvider:
    """Future external TSP/CA remote signer contract (hard-locked OFF)."""

    def trust_roots_for_tenant(self, *, tenant_id: str) -> tuple[bytes, ...]:
        raise SignatureLifecycleError("signature_external_provider_disabled")

    def resolve_signer(self, *, tenant_id: str, profile_key: str = "default") -> ResolvedPDFSigner:
        if not is_external_provider_enabled():
            raise SignatureLifecycleError("signature_external_provider_disabled")
        raise SignatureLifecycleError("signature_external_provider_disabled")


@dataclass(frozen=True, slots=True)
class SyntheticTestPKI:
    """Ephemeral synthetic lab PKI for automated tests & demonstration ONLY (NEVER production)."""

    ca_cert_pem: bytes
    signer_cert_pem: bytes
    signer_key_pem: bytes
    ca_subject: str
    signer_subject: str
    signer_cert_sha256: str


def generate_synthetic_test_pki(
    *,
    org_name: str = "Ergon",
    not_valid_before: datetime | None = None,
    not_valid_after: datetime | None = None,
) -> SyntheticTestPKI:
    """Generate a synthetic CA + organizational seal cert strictly labelled TEST LAB ONLY."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.now(UTC)
    valid_from = not_valid_before or (now - timedelta(minutes=5))
    valid_until = not_valid_after or (now + timedelta(days=30))

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "MG"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, f"{org_name} TEST LAB PKI"),
            x509.NameAttribute(
                NameOID.COMMON_NAME, f"{org_name} Synthetic Test Root CA (NON QUALIFIED)"
            ),
        ]
    )
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from - timedelta(days=1))
        .not_valid_after(max(valid_until + timedelta(days=365), now + timedelta(days=365)))
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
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
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )

    signer_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signer_name = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "MG"),
            x509.NameAttribute(
                NameOID.ORGANIZATION_NAME, f"{org_name} (Organizational Seal — TEST)"
            ),
            x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "TitanSign Test Lab Only"),
            x509.NameAttribute(
                NameOID.COMMON_NAME, f"{org_name} Organizational PDF Seal (TEST ONLY)"
            ),
        ]
    )
    signer_cert = (
        x509.CertificateBuilder()
        .subject_name(signer_name)
        .issuer_name(ca_name)
        .public_key(signer_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_until)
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
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION]), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(signer_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_pem = ca_cert.public_bytes(serialization.Encoding.PEM)
    signer_pem = signer_cert.public_bytes(serialization.Encoding.PEM)
    key_pem = signer_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return SyntheticTestPKI(
        ca_cert_pem=ca_pem,
        signer_cert_pem=signer_pem,
        signer_key_pem=key_pem,
        ca_subject=ca_cert.subject.rfc4514_string(),
        signer_subject=signer_cert.subject.rfc4514_string(),
        signer_cert_sha256=sha256(signer_cert.public_bytes(serialization.Encoding.DER)).hexdigest(),
    )


def load_runtime_trust_roots_pem() -> tuple[bytes, ...] | None:
    """Resolve pinned PAdES trust root PEMs from Django settings (returns None if unset)."""
    raw = getattr(settings, "TITANSIGN_PADES_TRUST_ROOTS_PEM", "")
    if isinstance(raw, (tuple, list)):
        roots = tuple(r if isinstance(r, bytes) else str(r).encode("utf-8") for r in raw if r)
        return roots or None
    if isinstance(raw, bytes):
        parsed = _split_pem_certificates(raw)
        return parsed or None
    if isinstance(raw, str) and raw.strip():
        normalized = raw.replace("\\n", "\n").encode("utf-8")
        parsed = _split_pem_certificates(normalized)
        return parsed or None
    return None


def build_runtime_pdf_signer_provider() -> PDFSignerProvider | None:
    """Resolve active PDF signer provider from Django settings (None when PAdES seal is OFF)."""
    if not is_pades_seal_enabled():
        return None

    roots = load_runtime_trust_roots_pem()
    if not roots:
        raise SignatureLifecycleError("signature_pades_trust_roots_required")

    org_name = str(getattr(settings, "TITANSIGN_PADES_SIGNER_ORG_NAME", "Ergon") or "Ergon")
    test_pki = is_pades_test_pki()

    pkcs12_path = str(getattr(settings, "TITANSIGN_PADES_PKCS12_PATH", "") or "").strip()
    if pkcs12_path:
        raw_pass = str(getattr(settings, "TITANSIGN_PADES_PKCS12_PASSPHRASE", "") or "")
        return LocalPKCS12SignerProvider(
            pkcs12_path=pkcs12_path,
            passphrase=raw_pass.encode("utf-8") if raw_pass else None,
            trust_roots_pem=roots,
            org_name=org_name,
            is_test_pki=test_pki,
        )

    raw_cert = getattr(settings, "TITANSIGN_PADES_CERT_PEM", "")
    raw_key = getattr(settings, "TITANSIGN_PADES_KEY_PEM", "")
    cert_bytes = (
        raw_cert
        if isinstance(raw_cert, bytes)
        else str(raw_cert or "").replace("\\n", "\n").encode("utf-8")
    )
    key_bytes = (
        raw_key
        if isinstance(raw_key, bytes)
        else str(raw_key or "").replace("\\n", "\n").encode("utf-8")
    )
    if not cert_bytes.strip() or not key_bytes.strip():
        raise SignatureLifecycleError("signature_pades_signer_unavailable")

    raw_pass = str(getattr(settings, "TITANSIGN_PADES_KEY_PASSPHRASE", "") or "")
    return LocalPEMSignerProvider(
        cert_pem=cert_bytes,
        key_pem=key_bytes,
        trust_roots_pem=roots,
        org_name=org_name,
        key_passphrase=raw_pass.encode("utf-8") if raw_pass else None,
        is_test_pki=test_pki,
    )
