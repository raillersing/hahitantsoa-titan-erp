"""TS-023 independent verification report; not a PDF signer or legal verdict.

Only an authorized server service may construct the record from immutable
storage and the completed request/outbox. A matching hash is not authenticity.
The evidence and PDF validators must be independent trusted implementations,
never a request parameter or a client assertion. No I/O, ORM or network here.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from hmac import compare_digest
from io import BytesIO
from uuid import UUID

from apps.documents.revision_integrity import (
    ArtifactFingerprint,
    RevisionIntegrityError,
    verify_artifact,
)
from apps.signatures.pdf_limits import (
    DEFAULT_MAX_PDF_BYTES,
    PDFLimitError,
    has_basic_pdf_envelope,
    resolve_pdf_limit,
)

# Compatibility export: the default, not the configured effective budget.
MAX_PDF_BYTES = DEFAULT_MAX_PDF_BYTES
MAX_MANIFEST_BYTES = 64 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ROLE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_VERSION = "titansign-finalization-binding-v1"


class Check(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    UNAVAILABLE = "unavailable"
    NOT_CHECKED = "not_checked"


class Outcome(StrEnum):
    ALL_CHECKS_PASSED = "all_checks_passed"
    FAILED = "failed"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True, slots=True)
class TrustScope:
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID


@dataclass(frozen=True, slots=True)
class TrustRecord:
    scope: TrustScope
    original: ArtifactFingerprint
    final: ArtifactFingerprint
    policy_sha256: str
    manifest_sha256: str
    timestamp_required: bool


@dataclass(frozen=True, slots=True)
class RoleBinding:
    participant_id: UUID
    role: str
    evidence_id: UUID
    manifest_sha256: str


@dataclass(frozen=True, slots=True)
class PDFChecks:
    correspondence: Check
    cryptographic_signature: Check
    certificate_chain: Check
    revocation: Check
    timestamp: Check


@dataclass(frozen=True, slots=True)
class VerificationReport:
    original_integrity: Check
    final_integrity: Check
    manifest_binding: Check
    evidence_authenticity: Check
    pdf: PDFChecks
    timestamp_required: bool

    @property
    def outcome(self) -> Outcome:
        # A reported invalid timestamp is a failure even if optional. Only its
        # absence/unavailability may be tolerated under an explicit policy.
        required = (
            self.original_integrity,
            self.final_integrity,
            self.manifest_binding,
            self.evidence_authenticity,
            self.pdf.correspondence,
            self.pdf.cryptographic_signature,
            self.pdf.certificate_chain,
            self.pdf.revocation,
        )
        if Check.FAIL in (*required, self.pdf.timestamp):
            return Outcome.FAILED
        if any(check is not Check.PASS for check in required) or (
            self.timestamp_required and self.pdf.timestamp is not Check.PASS
        ):
            return Outcome.INCOMPLETE
        return Outcome.ALL_CHECKS_PASSED


class TrustInputError(ValueError):
    """Invalid or foreign trusted record; never expose the record to the caller."""


def _valid_uuid(value: object) -> bool:
    return type(value) is UUID and bool(value.int)


def _valid_scope(value: object) -> bool:
    return type(value) is TrustScope and all(
        _valid_uuid(v) for v in (value.tenant_id, value.request_id, value.revision_id)
    )


def _valid_digest(value: object) -> bool:
    return type(value) is str and bool(_DIGEST.fullmatch(value))


def _valid_fingerprint(value: object, limit: int) -> bool:
    return (
        type(value) is ArtifactFingerprint
        and _valid_digest(value.sha256_hex)
        and type(value.size_bytes) is int
        and 0 < value.size_bytes <= limit
    )


def _require_record(expected: TrustScope, record: TrustRecord, limit: int) -> None:
    if (
        not _valid_scope(expected)
        or type(record) is not TrustRecord
        or not _valid_scope(record.scope)
        or record.scope != expected
        or not _valid_fingerprint(record.original, limit)
        or not _valid_fingerprint(record.final, limit)
        or record.original.sha256_hex == record.final.sha256_hex
        or not _valid_digest(record.policy_sha256)
        or not _valid_digest(record.manifest_sha256)
        or type(record.timestamp_required) is not bool
    ):
        raise TrustInputError("signature_trust_record_invalid")


def _pdf_integrity(content: bytes | None, expected: ArtifactFingerprint, limit: int) -> Check:
    if content is None:
        return Check.UNAVAILABLE
    if type(content) is not bytes or not 0 < len(content) <= limit:
        return Check.FAIL
    if not has_basic_pdf_envelope(content):
        return Check.FAIL
    try:
        verify_artifact(BytesIO(content), expected=expected, max_bytes=limit)
    except RevisionIntegrityError:
        return Check.FAIL
    return Check.PASS


def _canonical_uuid(value: object) -> UUID:
    if type(value) is not str or len(value) != 36:
        raise ValueError
    parsed = UUID(value)
    if not parsed.int or str(parsed) != value:
        raise ValueError
    return parsed


def _parse_manifest(record: TrustRecord, content: bytes) -> tuple[RoleBinding, ...]:
    """Read exactly the existing Core finalization_manifest v1 payload.

    This checks the digest and scope, not that the referenced evidence exists.
    No new manifest format or independent issuance mechanism is introduced.
    """
    if (
        type(content) is not bytes
        or not 0 < len(content) <= MAX_MANIFEST_BYTES
        or not compare_digest(sha256(content).hexdigest(), record.manifest_sha256)
    ):
        raise ValueError
    value = json.loads(content.decode("ascii"))
    expected = [
        _VERSION,
        str(record.scope.tenant_id),
        str(record.scope.request_id),
        str(record.scope.revision_id),
        record.original.sha256_hex,
        record.policy_sha256,
        record.final.sha256_hex,
    ]
    if (
        type(value) is not list
        or len(value) != 8
        or value[:7] != expected
        or json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii") != content
        or type(value[7]) is not list
        or not 1 <= len(value[7]) <= 32
    ):
        raise ValueError
    roles = []
    for row in value[7]:
        if (
            type(row) is not list
            or len(row) != 4
            or type(row[1]) is not str
            or not _ROLE.fullmatch(row[1])
            or not _valid_digest(row[3])
        ):
            raise ValueError
        roles.append(RoleBinding(_canonical_uuid(row[0]), row[1], _canonical_uuid(row[2]), row[3]))
    if any(
        len({getattr(role, key) for role in roles}) != len(roles)
        for key in ("participant_id", "role", "evidence_id")
    ):
        raise ValueError
    return tuple(roles)


def _pdf_checks(check: Check) -> PDFChecks:
    return PDFChecks(check, check, check, check, check)


def verify_document(
    *,
    expected_scope: TrustScope,
    record: TrustRecord,
    original_pdf: bytes | None,
    final_pdf: bytes | None,
    manifest_bytes: bytes | None,
    verify_evidence: Callable[[TrustRecord, tuple[RoleBinding, ...]], Check] | None = None,
    verify_pdf: Callable[[TrustRecord, bytes, bytes], PDFChecks] | None = None,
    tenant_max_pdf_bytes: int | None = None,
) -> VerificationReport:
    """Return explicit independent dimensions without a legal-signature claim.

    The manifest must be persisted or reconstructed from immutable verified
    finalization inputs; never construct it from caller-provided metadata.
    A PDF validator must check the actual final signature coverage, revision
    correspondence, pinned trust policy, revocation and trusted timestamp.
    No validator configured => incomplete, never success. Exceptions are not
    returned or logged because they may contain secrets or personal data.
    """
    try:
        limit = resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
    except PDFLimitError:
        raise TrustInputError("signature_pdf_limit_invalid") from None
    _require_record(expected_scope, record, limit)
    original = _pdf_integrity(original_pdf, record.original, limit)
    final = _pdf_integrity(final_pdf, record.final, limit)
    roles = ()
    if manifest_bytes is None:
        manifest = Check.UNAVAILABLE
    else:
        try:
            roles = _parse_manifest(record, manifest_bytes)
            manifest = Check.PASS
        except (ValueError, TypeError, RecursionError, OverflowError):
            manifest = Check.FAIL
    evidence = Check.NOT_CHECKED
    pdf = _pdf_checks(Check.NOT_CHECKED)
    if original is final is manifest is Check.PASS:
        if verify_evidence is not None:
            try:
                result = verify_evidence(record, roles)
                evidence = result if type(result) is Check else Check.UNAVAILABLE
            except Exception:
                evidence = Check.UNAVAILABLE
        if verify_pdf is not None:
            try:
                result = verify_pdf(record, original_pdf, final_pdf)
                if type(result) is not PDFChecks or any(
                    type(check) is not Check
                    for check in (
                        result.correspondence,
                        result.cryptographic_signature,
                        result.certificate_chain,
                        result.revocation,
                        result.timestamp,
                    )
                ):
                    raise ValueError
                pdf = result
            except Exception:
                pdf = _pdf_checks(Check.UNAVAILABLE)
    return VerificationReport(original, final, manifest, evidence, pdf, record.timestamp_required)
