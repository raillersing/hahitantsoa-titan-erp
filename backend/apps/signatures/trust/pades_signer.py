"""Incremental PAdES B-B organizational PDF sealing using pyHanko (LOT D & LOT E).

Security invariants:
- Produces an organizational cryptographic PDF seal (PAdES B-B via `SigSeedSubFilter.PADES`
  and SHA-256) clearly labelled as an organizational seal — NEVER presented as a personal
  client certificate or legally qualified signature (QES).
- Refuses to silently mutate or re-stamp an already cryptographically signed PDF.
- Immediately self-verifies the sealed PDF bytes offline via `verify_pdf_pades_strict`
  against configured trust roots before returning; any self-verification failure fails closed.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from hashlib import sha256

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.pdf_limits import PDFLimitError, has_basic_pdf_envelope, resolve_pdf_limit
from apps.signatures.trust.pyhanko_verifier import (
    PyHankoVerificationResult,
    verify_pdf_pades_strict,
)
from apps.signatures.trust.signer_provider import PDFSignerMetadata, PDFSignerProvider


@dataclass(frozen=True, slots=True)
class PAdESSealResult:
    signed_pdf_bytes: bytes
    signed_pdf_sha256: str
    field_name: str
    metadata: PDFSignerMetadata
    verification: PyHankoVerificationResult


def assert_pdf_has_no_embedded_signatures(pdf_bytes: bytes) -> None:
    """Fail closed if the input PDF already carries an embedded cryptographic signature."""
    try:
        from pyhanko.pdf_utils.reader import PdfFileReader
    except ImportError:
        raise SignatureLifecycleError("signature_pades_signer_unavailable") from None
    try:
        reader = PdfFileReader(io.BytesIO(pdf_bytes), strict=False)
        existing = list(reader.embedded_signatures)
    except Exception:
        raise SignatureLifecycleError("signature_pdf_readback_invalid") from None
    if existing:
        raise SignatureLifecycleError("signature_pdf_already_signed")


def seal_pdf_pades_bb(
    pdf_bytes: bytes,
    *,
    signer_provider: PDFSignerProvider,
    tenant_id: str,
    reason: str = "Scellement cryptographique organisationnel Ergon (PAdES B-B)",
    location: str = "Antananarivo, Madagascar",
    field_name: str = "ErgonOrgSeal",
    profile_key: str = "default",
    tenant_max_pdf_bytes: int | None = None,
) -> PAdESSealResult:
    """Apply an incremental PAdES B-B organizational seal and immediately self-verify it."""
    try:
        limit = resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
    except PDFLimitError:
        raise SignatureLifecycleError("signature_pdf_limit_invalid") from None

    if (
        type(pdf_bytes) is not bytes
        or not 0 < len(pdf_bytes) <= limit
        or not has_basic_pdf_envelope(pdf_bytes)
    ):
        raise SignatureLifecycleError("signature_pdf_readback_invalid")

    # Never silently alter or overwrite an already cryptographically signed PDF.
    assert_pdf_has_no_embedded_signatures(pdf_bytes)

    resolved = signer_provider.resolve_signer(tenant_id=tenant_id, profile_key=profile_key)

    try:
        from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
        from pyhanko.sign import fields, signers
        from pyhanko.sign.fields import SigSeedSubFilter
    except ImportError:
        raise SignatureLifecycleError("signature_pades_signer_unavailable") from None

    try:
        writer = IncrementalPdfFileWriter(io.BytesIO(pdf_bytes), strict=False)
        fields.append_signature_field(writer, sig_field_spec=fields.SigFieldSpec(field_name))
        meta = signers.PdfSignatureMetadata(
            field_name=field_name,
            md_algorithm="sha256",
            subfilter=SigSeedSubFilter.PADES,
            reason=reason,
            location=location,
        )
        pdf_signer = signers.PdfSigner(
            signature_meta=meta,
            signer=resolved.signer,
            timestamper=resolved.timestamper,
        )
        out = io.BytesIO()
        pdf_signer.sign_pdf(writer, output=out)
        sealed_bytes = out.getvalue()
    except SignatureLifecycleError:
        raise
    except Exception:
        raise SignatureLifecycleError("signature_pades_signing_failed") from None

    if not sealed_bytes or len(sealed_bytes) > limit or not has_basic_pdf_envelope(sealed_bytes):
        raise SignatureLifecycleError("signature_pades_signing_failed")

    # Mandatory fail-closed immediate offline self-verification against pinned trust roots.
    verification = verify_pdf_pades_strict(
        sealed_bytes,
        trust_roots_pem=resolved.trust_roots_pem,
        expected_min_signatures=1,
        tenant_max_pdf_bytes=tenant_max_pdf_bytes,
    )
    if not verification.verified:
        raise SignatureLifecycleError(f"signature_pades_failed:{verification.reason}")

    return PAdESSealResult(
        signed_pdf_bytes=sealed_bytes,
        signed_pdf_sha256=sha256(sealed_bytes).hexdigest(),
        field_name=field_name,
        metadata=resolved.metadata,
        verification=verification,
    )
