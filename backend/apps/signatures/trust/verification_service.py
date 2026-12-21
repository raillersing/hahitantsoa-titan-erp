"""Independent multi-dimensional PDF & TitanSign verification report service (LOT F).

Explicitly separates all 11 verification dimensions so authorized users can inspect:
1. PDF byte integrity against immutable receipt / revision digests.
2. Presence of embedded digital signature(s) (PAdES).
3. Final revision coverage (detects unsigned trailing incremental edits).
4. Certificate identity (organizational seal vs personal cert, test/lab PKI flag).
5. Cryptographic signature validity.
6. Trust chain status against configured trust roots (never fakes trust).
7. Certificate temporal validity window & signing timestamp.
8. Revocation status (explicitly `not_checked_offline` in offline mode).
9. Trusted timestamp (TSA / RFC 3161) presence & status.
10. TitanSign electronic evidence chain (manifest, roles, consent, projection).
11. Identification limits and non-removable French legal/technical disclaimers.

NEVER claims "signature valide et juridiquement qualifiée" on cryptographic checks alone.
"""

from __future__ import annotations

import hmac
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import UUID

from apps.signatures.pdf_limits import has_basic_pdf_envelope
from apps.signatures.trust.pyhanko_verifier import (
    PyHankoSignatureDetail,
    inspect_pdf_pades_detailed,
)


def _iso_or_none(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC).isoformat()
    return dt.astimezone(UTC).isoformat()


def _serialize_signature_detail(
    detail: PyHankoSignatureDetail, *, is_test_pki: bool | None, seal_scope: str
) -> dict[str, Any]:
    return {
        "field_name": detail.field_name,
        "intact": detail.intact,
        "cryptographic_valid": detail.valid,
        "trusted_by_configured_root": detail.trusted,
        "bottom_line": detail.bottom_line,
        "covers_final_revision": detail.covers_whole_document,
        "modification_level": detail.modification_level,
        "certificate_identity": {
            "subject": detail.signer_subject,
            "issuer": detail.signer_issuer,
            "serial_hex": detail.cert_serial_hex,
            "sha256": detail.cert_sha256,
            "not_before_utc": _iso_or_none(detail.cert_not_before_utc),
            "not_after_utc": _iso_or_none(detail.cert_not_after_utc),
            "is_self_signed": detail.is_self_signed,
            "seal_scope": seal_scope,
            "is_test_or_lab_pki": is_test_pki,
        },
        "trust_chain_status": detail.trust_chain_status,
        "time_validity": {
            "status": detail.time_validity_status,
            "signer_reported_time_utc": _iso_or_none(detail.signing_time_utc),
        },
        "revocation": {
            "status": detail.revocation_status,
            "detail": "Vérification strictement hors ligne (OCSP/CRL non interrogés).",
        },
        "tsa": {
            "present": detail.tsa_present,
            "valid": detail.tsa_valid,
            "time_utc": _iso_or_none(detail.tsa_time_utc),
        },
    }


def build_independent_verification_report(
    *,
    request_id: UUID,
    revision_id: UUID,
    original_pdf_sha256: str,
    expected_signed_pdf_sha256: str,
    signed_pdf_bytes: bytes,
    manifest_sha256: str | None = None,
    projection_status: str | None = None,
    signature_mode: str = "internal_visual",
    participants_evidence: list[dict[str, Any]] | None = None,
    trust_roots_pem: tuple[bytes, ...] | None = None,
    seal_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a complete, honest, multi-dimensional verification report."""
    actual_sha256 = (
        sha256(signed_pdf_bytes).hexdigest() if isinstance(signed_pdf_bytes, bytes) else ""
    )
    pdf_envelope_ok = bool(signed_pdf_bytes) and has_basic_pdf_envelope(signed_pdf_bytes)
    digest_matches_receipt = bool(actual_sha256) and hmac.compare_digest(
        actual_sha256, expected_signed_pdf_sha256
    )
    pdf_integrity_ok = pdf_envelope_ok and digest_matches_receipt

    pyhanko_res = inspect_pdf_pades_detailed(
        signed_pdf_bytes,
        trust_roots_pem=trust_roots_pem,
        expected_min_signatures=1,
    )
    sig_present = pyhanko_res.signature_count > 0
    primary = pyhanko_res.signatures[0] if pyhanko_res.signatures else None
    verified_seal = (
        seal_metadata is not None
        and pdf_integrity_ok
        and pyhanko_res.signature_count == 1
        and primary is not None
        and primary.intact
        and primary.valid
        and primary.covers_whole_document
        and seal_metadata.get("profile") == "PAdES-B-B"
        and seal_metadata.get("field_name") == primary.field_name
        and bool(primary.cert_sha256)
        and seal_metadata.get("cert_sha256") == primary.cert_sha256
    )
    test_pki_flag = seal_metadata.get("is_test_pki") if verified_seal and seal_metadata else None
    if not isinstance(test_pki_flag, bool):
        test_pki_flag = None
    seal_scope = "organizational_seal" if verified_seal else "unknown"

    inspection_indeterminate = not sig_present and pyhanko_res.reason != "no_embedded_signature"
    if inspection_indeterminate:
        final_rev_status = crypto_status = trust_status = time_status = "indeterminate"
        revocation_status = tsa_status = "indeterminate"
        cert_identity: dict[str, Any] | None = None
    elif not sig_present:
        final_rev_status = "not_applicable"
        crypto_status = "not_present"
        trust_status = "not_present"
        time_status = "not_present"
        revocation_status = "not_applicable"
        tsa_status = "not_present"
        cert_identity = None
    else:
        assert primary is not None
        final_rev_status = (
            "covers_final_revision"
            if primary.covers_whole_document and primary.intact
            else "modified_or_partial_coverage"
        )
        crypto_status = (
            "valid"
            if (primary.intact and primary.valid)
            else ("tampered_after_signing" if not primary.intact else "invalid")
        )
        trust_status = primary.trust_chain_status
        time_status = primary.time_validity_status
        revocation_status = primary.revocation_status
        tsa_status = (
            "valid"
            if (primary.tsa_present and primary.tsa_valid)
            else ("invalid" if primary.tsa_present else "not_present")
        )
        cert_identity = _serialize_signature_detail(
            primary, is_test_pki=test_pki_flag, seal_scope=seal_scope
        )["certificate_identity"]

    disclaimers = [
        (
            "La validité cryptographique et l'intégrité d'un PDF ne valent pas à elles seules "
            "reconnaissance juridique ou qualification légale (QES) au sens de la loi malgache "
            "n° 2014-025 et du décret n° 2025-1602."
        ),
        (
            "Un scellement cryptographique organisationnel Ergon atteste l'origine serveur Ergon "
            "et l'intégrité du PDF ; il ne constitue jamais un certificat personnel du signataire "
            "client."
        ),
        (
            "La vérification embarquée fonctionne strictement hors ligne : les listes de "
            "révocation (OCSP/CRL) ne sont pas interrogées en direct."
        ),
    ]
    if test_pki_flag and sig_present:
        disclaimers.insert(
            0,
            (
                "CERTIFICAT DE TEST / LABORATOIRE : ce PDF est scellé avec une PKI synthétique "
                "de démonstration uniquement — aucune valeur de certificat qualifié ou commercial."
            ),
        )

    evidence_entries = participants_evidence or []
    identification_levels = sorted(
        {
            str(p.get("identification_level"))
            for p in evidence_entries
            if p.get("identification_level")
        }
    )

    return {
        "report_version": "titansign-verification-report-v1",
        "verified_at_utc": datetime.now(UTC).isoformat(),
        "request_id": str(request_id),
        "revision_id": str(revision_id),
        "verifier_engine": "pyHanko (offline)",
        "pdf_integrity": {
            "status": "pass" if pdf_integrity_ok else "fail",
            "pdf_envelope_valid": pdf_envelope_ok,
            "original_pdf_sha256": original_pdf_sha256,
            "expected_signed_pdf_sha256": expected_signed_pdf_sha256,
            "actual_signed_pdf_sha256": actual_sha256,
            "matches_immutable_receipt": digest_matches_receipt,
        },
        "digital_signature_presence": {
            "present": sig_present,
            "inspection_indeterminate": inspection_indeterminate,
            "signature_count": pyhanko_res.signature_count,
            "profile": ("PAdES-B-B" if verified_seal else "unknown") if sig_present else "none",
            "overall_offline_pades_status": "verified"
            if pyhanko_res.verified
            else pyhanko_res.reason,
        },
        "final_revision_coverage": {
            "status": final_rev_status,
            "covers_whole_document": bool(primary.covers_whole_document) if primary else False,
            "modification_level": primary.modification_level if primary else "not_applicable",
        },
        "certificate_identity": cert_identity,
        "cryptographic_validity": {
            "status": crypto_status,
            "intact": bool(primary.intact) if primary else False,
            "valid": bool(primary.valid) if primary else False,
        },
        "trust_chain": {
            "status": trust_status,
            "trust_roots_configured": bool(trust_roots_pem),
            "assessment": "current_configured_roots",
            "trusted_by_configured_root": bool(primary.trusted) if primary else False,
            "is_test_or_lab_pki": test_pki_flag,
        },
        "time_validity": {
            "status": time_status,
            "signer_reported_time_utc": _iso_or_none(primary.signing_time_utc) if primary else None,
            "cert_not_before_utc": _iso_or_none(primary.cert_not_before_utc) if primary else None,
            "cert_not_after_utc": _iso_or_none(primary.cert_not_after_utc) if primary else None,
        },
        "revocation": {
            "status": revocation_status,
            "checked_online": False,
        },
        "tsa": {
            "status": tsa_status,
            "present": bool(primary.tsa_present) if primary else False,
            "time_utc": _iso_or_none(primary.tsa_time_utc) if primary else None,
        },
        "titansign_electronic_evidence": {
            "present": bool(manifest_sha256 or evidence_entries),
            "signature_mode": signature_mode,
            "manifest_sha256": manifest_sha256,
            "projection_status": projection_status,
            "participants_count": len(evidence_entries),
            "identification_levels": identification_levels,
        },
        "signatures": [
            _serialize_signature_detail(s, is_test_pki=test_pki_flag, seal_scope=seal_scope)
            for s in pyhanko_res.signatures
        ],
        "identification_limits": (
            "Signature électronique interne / scellement organisationnel : l'identité du "
            "signataire client repose sur la vérification enregistrée par TitanSign (comptoir "
            "assisté ou invitation vérifiée), non sur un certificat personnel qualifié."
        ),
        "disclaimers": disclaimers,
        "legal_qualification_claimed": False,
    }
