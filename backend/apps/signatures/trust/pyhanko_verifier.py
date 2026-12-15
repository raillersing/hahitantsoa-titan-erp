"""Strict offline pyHanko PAdES verification adapter (synthetic/internal trust roots).

Security invariants:
- Strictly offline: `ValidationContext(allow_fetching=False)` — zero live OCSP,
  CRL, AIA, KMS, or external network calls.
- Fail-closed tamper detection: `pyHanko` may keep `status.valid=True` even
  when PDF bytes were modified after signing (`status.intact=False`,
  `status.bottom_line=False`). This adapter ALWAYS requires:
      `status.intact and status.valid and status.trusted and status.bottom_line`
  (never trusts `status.valid` alone).
- Does NOT constitute legal eIDAS/QES qualification without accredited CA/TSA
  and human legal sign-off.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.pdf_limits import PDFLimitError, has_basic_pdf_envelope, resolve_pdf_limit


@dataclass(frozen=True, slots=True)
class PyHankoSignatureDetail:
    field_name: str
    intact: bool
    valid: bool
    trusted: bool
    bottom_line: bool
    signer_subject: str | None
    signing_time_utc: datetime | None


@dataclass(frozen=True, slots=True)
class PyHankoVerificationResult:
    verified: bool
    reason: str
    sha256_hex: str
    signature_count: int
    signatures: tuple[PyHankoSignatureDetail, ...]


def _load_trust_roots(trust_roots_pem: tuple[bytes, ...]):
    from asn1crypto import pem as asn1_pem
    from asn1crypto import x509 as asn1_x509

    if not isinstance(trust_roots_pem, tuple) or not trust_roots_pem:
        raise SignatureLifecycleError("signature_pades_trust_roots_required")
    roots = []
    for raw in trust_roots_pem:
        if type(raw) is not bytes or not raw.strip():
            raise SignatureLifecycleError("signature_pades_trust_roots_invalid")
        try:
            der_bytes = asn1_pem.unarmor(raw)[2] if asn1_pem.detect(raw) else raw
            roots.append(asn1_x509.Certificate.load(der_bytes))
        except Exception:
            raise SignatureLifecycleError("signature_pades_trust_roots_invalid") from None
    return roots


def verify_pdf_pades_strict(
    pdf_bytes: bytes,
    *,
    trust_roots_pem: tuple[bytes, ...],
    expected_min_signatures: int = 1,
    tenant_max_pdf_bytes: int | None = None,
) -> PyHankoVerificationResult:
    """Strictly verify embedded PDF PAdES signatures offline against pinned trust roots."""
    if type(expected_min_signatures) is not int or expected_min_signatures < 1:
        raise SignatureLifecycleError("signature_pades_invalid_min_signatures")
    try:
        limit = resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
    except PDFLimitError:
        raise SignatureLifecycleError("signature_pdf_limit_invalid") from None

    if type(pdf_bytes) is not bytes or not 0 < len(pdf_bytes) <= limit:
        return PyHankoVerificationResult(
            verified=False,
            reason="invalid_pdf_size",
            sha256_hex="",
            signature_count=0,
            signatures=(),
        )
    digest = sha256(pdf_bytes).hexdigest()
    if not has_basic_pdf_envelope(pdf_bytes):
        return PyHankoVerificationResult(
            verified=False,
            reason="invalid_pdf",
            sha256_hex=digest,
            signature_count=0,
            signatures=(),
        )

    try:
        from pyhanko.pdf_utils.reader import PdfFileReader
        from pyhanko.sign.validation import validate_pdf_signature
        from pyhanko_certvalidator import ValidationContext
    except ImportError:
        return PyHankoVerificationResult(
            verified=False,
            reason="verifier_unavailable",
            sha256_hex=digest,
            signature_count=0,
            signatures=(),
        )

    roots = _load_trust_roots(trust_roots_pem)
    # Strictly offline ValidationContext: zero live OCSP/CRL/HTTP/KMS calls.
    vc = ValidationContext(trust_roots=roots, allow_fetching=False)

    try:
        reader = PdfFileReader(io.BytesIO(pdf_bytes), strict=False)
        embedded = list(reader.embedded_signatures)
    except Exception:
        return PyHankoVerificationResult(
            verified=False,
            reason="invalid_pdf",
            sha256_hex=digest,
            signature_count=0,
            signatures=(),
        )

    if len(embedded) < expected_min_signatures:
        return PyHankoVerificationResult(
            verified=False,
            reason="no_embedded_signature" if not embedded else "insufficient_signatures",
            sha256_hex=digest,
            signature_count=len(embedded),
            signatures=(),
        )

    details: list[PyHankoSignatureDetail] = []
    first_failure: str | None = None
    for sig in embedded:
        field_name = str(getattr(sig, "field_name", "") or "")
        try:
            status = validate_pdf_signature(sig, vc)
        except Exception:
            details.append(
                PyHankoSignatureDetail(
                    field_name=field_name,
                    intact=False,
                    valid=False,
                    trusted=False,
                    bottom_line=False,
                    signer_subject=None,
                    signing_time_utc=None,
                )
            )
            first_failure = first_failure or "signature_validation_error"
            continue

        intact = bool(getattr(status, "intact", False))
        valid = bool(getattr(status, "valid", False))
        trusted = bool(getattr(status, "trusted", False))
        bottom_line = bool(getattr(status, "bottom_line", False))
        signing_cert = getattr(status, "signing_cert", None)
        subject = signing_cert.subject.human_friendly if signing_cert is not None else None
        signing_time = getattr(status, "signer_reported_dt", None)

        details.append(
            PyHankoSignatureDetail(
                field_name=field_name,
                intact=intact,
                valid=valid,
                trusted=trusted,
                bottom_line=bottom_line,
                signer_subject=subject,
                signing_time_utc=signing_time,
            )
        )
        # CRITICAL SECURITY INVARIANT: never trust `valid` alone!
        if not intact:
            first_failure = first_failure or "document_modified_after_signature"
        elif not valid:
            first_failure = first_failure or "invalid_cryptographic_signature"
        elif not trusted:
            first_failure = first_failure or "untrusted_signer_certificate"
        elif not bottom_line:
            first_failure = first_failure or "signature_bottom_line_rejected"

    verified = first_failure is None and len(details) >= expected_min_signatures
    return PyHankoVerificationResult(
        verified=verified,
        reason="ok" if verified else (first_failure or "signature_rejected"),
        sha256_hex=digest,
        signature_count=len(details),
        signatures=tuple(details),
    )


def make_strict_pyhanko_callback(
    *,
    trust_roots_pem: tuple[bytes, ...],
    expected_min_signatures: int = 1,
    tenant_max_pdf_bytes: int | None = None,
) -> Callable[[bytes, bytes, object, object], None]:
    """Return a fail-closed callback usable in `verify_operational_finalization_binding`."""
    _load_trust_roots(trust_roots_pem)

    def _verify(original_pdf: bytes, signed_pdf: bytes, revision: object, binding: object) -> None:
        if original_pdf == signed_pdf:
            raise SignatureLifecycleError("signature_pades_unchanged_pdf")
        result = verify_pdf_pades_strict(
            signed_pdf,
            trust_roots_pem=trust_roots_pem,
            expected_min_signatures=expected_min_signatures,
            tenant_max_pdf_bytes=tenant_max_pdf_bytes,
        )
        if not result.verified:
            raise SignatureLifecycleError(f"signature_pades_failed:{result.reason}")

    return _verify
