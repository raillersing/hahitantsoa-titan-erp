"""Strict offline pyHanko PAdES verification & detailed inspection adapter.

Security invariants:
- Strictly offline: `ValidationContext(allow_fetching=False)` — zero live OCSP,
  CRL, AIA, KMS, or external network calls.
- Fail-closed tamper detection: `pyHanko` may keep `status.valid=True` even
  when PDF bytes were modified after signing (`status.intact=False`,
  `status.bottom_line=False`). Strict verification ALWAYS requires:
      `status.intact and status.valid and status.trusted and status.bottom_line`
  (never trusts `status.valid` alone).
- Explicitly separates cryptographic integrity, final revision coverage,
  certificate identity, trust chain status, time validity, offline revocation
  status (`not_checked_offline`), and TSA presence.
- Does NOT constitute legal eIDAS/QES qualification without accredited CA/TSA
  and human legal sign-off.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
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
    covers_whole_document: bool = False
    modification_level: str = "unknown"
    signer_issuer: str | None = None
    cert_serial_hex: str | None = None
    cert_sha256: str | None = None
    cert_not_before_utc: datetime | None = None
    cert_not_after_utc: datetime | None = None
    is_self_signed: bool = False
    trust_chain_status: str = "untrusted_chain"
    time_validity_status: str = "unknown"
    revocation_status: str = "not_checked_offline"
    tsa_present: bool = False
    tsa_valid: bool | None = None
    tsa_time_utc: datetime | None = None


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


def _extract_detail(
    sig: object,
    status: object,
    *,
    has_trust_roots: bool,
) -> PyHankoSignatureDetail:
    field_name = str(getattr(sig, "field_name", "") or "")
    intact = bool(getattr(status, "intact", False))
    valid = bool(getattr(status, "valid", False))
    trusted = bool(getattr(status, "trusted", False)) if has_trust_roots else False
    bottom_line = bool(getattr(status, "bottom_line", False)) if has_trust_roots else False

    coverage = getattr(status, "coverage", None)
    covers_whole_document = False
    if coverage is not None:
        cov_name = getattr(coverage, "name", str(coverage)).upper()
        covers_whole_document = cov_name in {"ENTIRE_FILE", "ENTIRE_SIGNED_DATA"}
    elif intact and getattr(status, "modification_level", None) is not None:
        mod_name = getattr(status.modification_level, "name", "").upper()
        covers_whole_document = mod_name == "NONE"

    mod_lvl = getattr(status, "modification_level", None)
    modification_level = (
        getattr(mod_lvl, "name", str(mod_lvl)).lower() if mod_lvl is not None else "unknown"
    )
    if not intact:
        covers_whole_document = False

    signing_cert = getattr(status, "signing_cert", None)
    subject: str | None = None
    issuer: str | None = None
    serial_hex: str | None = None
    cert_sha256: str | None = None
    not_before: datetime | None = None
    not_after: datetime | None = None
    is_self_signed = False
    time_validity_status = "unknown"

    if signing_cert is not None:
        subject = signing_cert.subject.human_friendly
        issuer = signing_cert.issuer.human_friendly
        serial_hex = format(int(signing_cert.serial_number), "x")
        cert_sha256 = sha256(signing_cert.dump()).hexdigest()
        is_self_signed = signing_cert.subject == signing_cert.issuer
        try:
            not_before = signing_cert.not_valid_before
            not_after = signing_cert.not_valid_after
            now_utc = datetime.now(UTC)
            nb = not_before.astimezone(UTC) if not_before.tzinfo else not_before.replace(tzinfo=UTC)
            na = not_after.astimezone(UTC) if not_after.tzinfo else not_after.replace(tzinfo=UTC)
            if now_utc < nb:
                time_validity_status = "not_yet_valid"
            elif now_utc > na:
                time_validity_status = "expired"
            else:
                time_validity_status = "valid"
        except Exception:
            time_validity_status = "unknown"

    signing_time = getattr(status, "signer_reported_dt", None)
    ts_validity = getattr(status, "timestamp_validity", None)
    tsa_present = ts_validity is not None
    tsa_valid = (
        bool(getattr(ts_validity, "trusted", False) and getattr(ts_validity, "intact", False))
        if tsa_present
        else None
    )
    tsa_time = getattr(ts_validity, "timestamp", None) if tsa_present else None

    if not has_trust_roots:
        trust_chain_status = "no_trust_root_configured"
    elif trusted:
        trust_chain_status = "trusted_by_configured_root"
    elif time_validity_status in {"expired", "not_yet_valid"}:
        trust_chain_status = "expired_or_not_yet_valid"
    else:
        trust_chain_status = "untrusted_chain"

    return PyHankoSignatureDetail(
        field_name=field_name,
        intact=intact,
        valid=valid,
        trusted=trusted,
        bottom_line=bottom_line,
        signer_subject=subject,
        signing_time_utc=signing_time,
        covers_whole_document=covers_whole_document,
        modification_level=modification_level,
        signer_issuer=issuer,
        cert_serial_hex=serial_hex,
        cert_sha256=cert_sha256,
        cert_not_before_utc=not_before,
        cert_not_after_utc=not_after,
        is_self_signed=is_self_signed,
        trust_chain_status=trust_chain_status,
        time_validity_status=time_validity_status,
        revocation_status="not_checked_offline",
        tsa_present=tsa_present,
        tsa_valid=tsa_valid,
        tsa_time_utc=tsa_time,
    )


def inspect_pdf_pades_detailed(
    pdf_bytes: bytes,
    *,
    trust_roots_pem: tuple[bytes, ...] | None = None,
    expected_min_signatures: int = 1,
    tenant_max_pdf_bytes: int | None = None,
) -> PyHankoVerificationResult:
    """Inspect embedded PDF signatures offline with optional trust roots.

    Never claims chain trust when no trust roots are configured.
    """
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

    has_roots = bool(trust_roots_pem)
    roots = _load_trust_roots(trust_roots_pem) if has_roots else []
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
                    trust_chain_status="no_trust_root_configured"
                    if not has_roots
                    else "untrusted_chain",
                )
            )
            first_failure = first_failure or "signature_validation_error"
            continue

        detail = _extract_detail(sig, status, has_trust_roots=has_roots)
        details.append(detail)
        # CRITICAL SECURITY INVARIANT: never trust `valid` alone!
        if not detail.intact:
            first_failure = first_failure or "document_modified_after_signature"
        elif not detail.valid:
            first_failure = first_failure or "invalid_cryptographic_signature"
        elif not has_roots:
            first_failure = first_failure or "no_trust_root_configured"
        elif detail.time_validity_status in {"expired", "not_yet_valid"}:
            first_failure = first_failure or "certificate_time_invalid"
        elif not detail.trusted:
            first_failure = first_failure or "untrusted_signer_certificate"
        elif not detail.covers_whole_document:
            first_failure = first_failure or "signature_does_not_cover_final_revision"
        elif not detail.bottom_line:
            first_failure = first_failure or "signature_bottom_line_rejected"

    verified = has_roots and first_failure is None and len(details) >= expected_min_signatures
    return PyHankoVerificationResult(
        verified=verified,
        reason="ok" if verified else (first_failure or "signature_rejected"),
        sha256_hex=digest,
        signature_count=len(details),
        signatures=tuple(details),
    )


def verify_pdf_pades_strict(
    pdf_bytes: bytes,
    *,
    trust_roots_pem: tuple[bytes, ...],
    expected_min_signatures: int = 1,
    tenant_max_pdf_bytes: int | None = None,
) -> PyHankoVerificationResult:
    """Strictly verify embedded PDF PAdES signatures offline against pinned trust roots."""
    if not isinstance(trust_roots_pem, tuple) or not trust_roots_pem:
        raise SignatureLifecycleError("signature_pades_trust_roots_required")
    return inspect_pdf_pades_detailed(
        pdf_bytes,
        trust_roots_pem=trust_roots_pem,
        expected_min_signatures=expected_min_signatures,
        tenant_max_pdf_bytes=tenant_max_pdf_bytes,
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
