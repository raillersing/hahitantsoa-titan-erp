"""Reviewed paper evidence and its immutable organizational seal.

The scan remains the human-reviewed evidence. The final artifact must be an
incremental derivative of those exact bytes, with one full-file PAdES seal.
No claim of personal certificate, historical trust, or legal qualification.
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable
from hashlib import sha256
from hmac import compare_digest
from uuid import UUID

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.pdf_limits import PDFLimitError, has_basic_pdf_envelope, resolve_pdf_limit

PAPER_SEALED_PROVIDER = "titansign_paper_scan_pades"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ERROR = "signature_pdf_readback_invalid"


def _digest(value: object) -> bool:
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


def final_paper_storage_path(
    *, tenant_id: UUID, revision_id: UUID, request_id: UUID, final_sha256: str
) -> str:
    if any(
        not isinstance(v, UUID) or not v.int for v in (tenant_id, revision_id, request_id)
    ) or not _digest(final_sha256):
        raise SignatureLifecycleError(_ERROR)
    return f"titansign/{tenant_id}/{revision_id}/{request_id}/final/{final_sha256}.pdf"


def require_paper_seal_policy(policy: object, *, runtime_required: bool) -> bool:
    """Only explicit immutable v2 policy may authorize a newly sealed paper path.

    Legacy requests remain unsealed unless runtime requires a seal, in which
    case they must be re-issued under the new frozen policy. Never infer a new
    requirement from a mutable runtime flag for a historical request.
    """
    required = getattr(policy, "pades_seal_required", None)
    if required is None:
        if runtime_required:
            raise SignatureLifecycleError("signature_pades_policy_reissue_required")
        return False
    if type(required) is not bool:
        raise SignatureLifecycleError("signature_policy_unavailable")
    return required


def verify_paper_artifact_pair(
    *,
    scan_bytes: bytes,
    final_bytes: bytes,
    scan_sha256: str,
    final_sha256: str,
    scan_size_bytes: int,
    require_seal: bool,
    verify_seal: Callable[[bytes, bytes], None] | None = None,
) -> None:
    """Verify two immutable byte streams and enforce exact incremental ancestry.

    A distinct final artifact always requires a trusted cryptographic verifier;
    an unsealed artifact must be byte-identical to the reviewed scan.
    """
    try:
        limit = resolve_pdf_limit()
    except PDFLimitError:
        raise SignatureLifecycleError("signature_pdf_limit_invalid") from None
    if (
        type(require_seal) is not bool
        or type(scan_size_bytes) is not int
        or not 0 < scan_size_bytes <= limit
    ):
        raise SignatureLifecycleError(_ERROR)
    for raw, digest in ((scan_bytes, scan_sha256), (final_bytes, final_sha256)):
        if (
            type(raw) is not bytes
            or not 0 < len(raw) <= limit
            or not _digest(digest)
            or not has_basic_pdf_envelope(raw)
            or not compare_digest(sha256(raw).hexdigest(), digest)
        ):
            raise SignatureLifecycleError(_ERROR)
    if len(scan_bytes) != scan_size_bytes:
        raise SignatureLifecycleError(_ERROR)
    if compare_digest(scan_sha256, final_sha256):
        if require_seal or scan_bytes != final_bytes:
            raise SignatureLifecycleError("signature_pades_seal_required")
        return
    if not require_seal:
        raise SignatureLifecycleError("signature_pades_policy_mismatch")
    if len(final_bytes) <= len(scan_bytes) or not final_bytes.startswith(scan_bytes):
        raise SignatureLifecycleError(_ERROR)
    if not callable(verify_seal):
        raise SignatureLifecycleError("signature_pades_signer_unavailable")
    verify_seal(scan_bytes, final_bytes)


def verify_organizational_paper_seal(
    scan_bytes: bytes,
    final_bytes: bytes,
    *,
    trust_roots_pem: tuple[bytes, ...],
    expected_cert_sha256: str | None = None,
) -> None:
    """Offline verification of the incremental paper seal, including full coverage.

    Trust is evaluated against supplied roots *now*; this is not historical PKI
    validation. Reject an existing signature on the scan and any additional seal.
    """
    from apps.signatures.trust.pyhanko_verifier import verify_pdf_pades_strict

    if not final_bytes.startswith(scan_bytes) or len(final_bytes) <= len(scan_bytes):
        raise SignatureLifecycleError("signature_pades_paper_delta_invalid")

    try:
        from pyhanko.pdf_utils.reader import PdfFileReader

        from apps.signatures.trust.paper_diff import review_paper_seal_delta

        scan_reader = PdfFileReader(io.BytesIO(scan_bytes), strict=True)
        final_reader = PdfFileReader(io.BytesIO(final_bytes), strict=True)
        signatures = list(final_reader.embedded_signatures)
        if list(scan_reader.embedded_signatures) or len(signatures) != 1:
            raise SignatureLifecycleError("signature_pdf_already_signed")
        sig = signatures[0]
        if (
            str(sig.sig_object.get("/SubFilter")) != "/ETSI.CAdES.detached"
            or sig.evaluate_signature_coverage().name != "ENTIRE_FILE"
        ):
            raise SignatureLifecycleError("signature_pdf_pades_verification_failed")
        # Prefix alone is insufficient: incremental updates can replace page objects.
        # Review the delta from the actual scan revision, not the signed revision.
        base_count = scan_reader.xrefs.total_revisions
        if (
            type(base_count) is not int
            or base_count < 1
            or (final_reader.xrefs.total_revisions != base_count + 1)
        ):
            raise SignatureLifecycleError("signature_pades_paper_delta_invalid")
        diff = review_paper_seal_delta(final_reader, base_count - 1, sig.field_name)
        level = getattr(getattr(diff, "modification_level", None), "name", None)
        changed_fields = getattr(diff, "changed_form_fields", None)
        if (
            level not in {"NONE", "LTA_UPDATES", "FORM_FILLING"}
            or not isinstance(changed_fields, (set, frozenset))
            or not changed_fields.issubset({sig.field_name})
        ):
            raise SignatureLifecycleError("signature_pades_paper_delta_invalid")
    except ImportError:
        raise SignatureLifecycleError("signature_pades_signer_unavailable") from None
    except SignatureLifecycleError:
        raise
    except Exception:
        raise SignatureLifecycleError("signature_pdf_pades_verification_failed") from None
    result = verify_pdf_pades_strict(final_bytes, trust_roots_pem=trust_roots_pem)
    if (
        not result.verified
        or result.signature_count != 1
        or len(result.signatures) != 1
        or not result.signatures[0].covers_whole_document
        or (
            expected_cert_sha256 is not None
            and (
                not _digest(expected_cert_sha256)
                or result.signatures[0].cert_sha256 != expected_cert_sha256
            )
        )
    ):
        raise SignatureLifecycleError("signature_pdf_pades_verification_failed")


def write_verified_immutable(store: object, *, path: str, raw: bytes) -> None:
    """Write once, then always read back; identical retry is safe, mutation is not."""
    try:
        store.write_immutable(path, raw)
    except FileExistsError:
        pass
    except Exception:
        raise SignatureLifecycleError("signature_pdf_storage_unavailable") from None
    try:
        existing = store.read_bytes(path)
    except Exception:
        raise SignatureLifecycleError(_ERROR) from None
    if type(existing) is not bytes or existing != raw:
        raise SignatureLifecycleError(_ERROR)
