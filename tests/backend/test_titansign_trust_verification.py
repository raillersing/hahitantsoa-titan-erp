"""Synthetic contract tests; no real PDF signature or certificate validation."""

import json
from dataclasses import replace
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from apps.documents.revision_integrity import ArtifactFingerprint
from apps.signatures.trust.public_verify import (
    issue_lookup,
    lookup_digest,
    matches_lookup,
    public_result,
)
from apps.signatures.trust.verification_report import (
    MAX_MANIFEST_BYTES,
    MAX_PDF_BYTES,
    Check,
    Outcome,
    PDFChecks,
    TrustInputError,
    TrustRecord,
    TrustScope,
    verify_document,
)


def fingerprint(content):
    return ArtifactFingerprint(sha256(content).hexdigest(), len(content))


def encode(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")


@pytest.fixture
def case(monkeypatch):
    monkeypatch.delenv("TITANSIGN_MAX_PDF_BYTES", raising=False)
    scope = TrustScope(uuid4(), uuid4(), uuid4())
    original = b"%PDF-1.7\noriginal synthetic fixture\n%%EOF\n"
    final = b"%PDF-1.7\nfinal synthetic fixture\n%%EOF\n"
    payload = [
        "titansign-finalization-binding-v1",
        str(scope.tenant_id),
        str(scope.request_id),
        str(scope.revision_id),
        fingerprint(original).sha256_hex,
        "b" * 64,
        fingerprint(final).sha256_hex,
        [
            [str(uuid4()), "operator", str(uuid4()), "c" * 64],
            [str(uuid4()), "client", str(uuid4()), "d" * 64],
        ],
    ]
    manifest = encode(payload)
    record = TrustRecord(
        scope,
        fingerprint(original),
        fingerprint(final),
        "b" * 64,
        sha256(manifest).hexdigest(),
        True,
    )
    return dict(
        expected_scope=scope,
        record=record,
        original_pdf=original,
        final_pdf=final,
        manifest_bytes=manifest,
    )


@pytest.fixture
def passing(case):
    return dict(
        **case,
        verify_evidence=Mock(return_value=Check.PASS),
        verify_pdf=Mock(return_value=PDFChecks(*([Check.PASS] * 5))),
    )


def test_integrity_only_is_not_trust(case):
    report = verify_document(**case)
    assert (
        report.original_integrity is report.final_integrity is report.manifest_binding is Check.PASS
    )
    assert report.evidence_authenticity is Check.NOT_CHECKED
    assert report.outcome is Outcome.INCOMPLETE
    assert public_result(report) == {"status": "not_confirmed"}


def test_success_requires_independent_verifiers(passing):
    report = verify_document(**passing)
    assert report.outcome is Outcome.ALL_CHECKS_PASSED
    assert public_result(report) == {"status": "checks_passed"}
    args = passing["verify_evidence"].call_args.args
    assert args[0] is passing["record"]
    assert [role.role for role in args[1]] == ["operator", "client"]
    passing["verify_pdf"].assert_called_once_with(
        passing["record"], passing["original_pdf"], passing["final_pdf"]
    )


@pytest.mark.parametrize("side", ["original", "final"])
@pytest.mark.parametrize(
    "value", [None, b"", b"%PDF-1.7\nchanged\n%%EOF", b"not pdf", bytearray(b"x"), "pdf"]
)
def test_modified_or_missing_pdf(passing, side, value):
    passing[f"{side}_pdf"] = value
    report = verify_document(**passing)
    assert getattr(report, f"{side}_integrity") is (
        Check.UNAVAILABLE if value is None else Check.FAIL
    )
    assert report.outcome is (Outcome.INCOMPLETE if value is None else Outcome.FAILED)
    passing["verify_pdf"].assert_not_called()
    passing["verify_evidence"].assert_not_called()


@pytest.mark.parametrize("side", ["original", "final"])
def test_envelope_is_checked_even_if_digest_matches(passing, side):
    bad = b"%PDF-9.9\nnot supported\n%%EOF"
    passing[f"{side}_pdf"] = bad
    passing["record"] = replace(passing["record"], **{side: fingerprint(bad)})
    assert getattr(verify_document(**passing), f"{side}_integrity") is Check.FAIL


@pytest.mark.parametrize("field", ["tenant_id", "request_id", "revision_id"])
def test_foreign_record_is_refused_before_callbacks(passing, field):
    passing["expected_scope"] = replace(passing["expected_scope"], **{field: uuid4()})
    with pytest.raises(TrustInputError, match="signature_trust_record_invalid"):
        verify_document(**passing)
    passing["verify_evidence"].assert_not_called()
    passing["verify_pdf"].assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("policy_sha256", "x" * 64),
        ("manifest_sha256", "A" * 64),
        ("timestamp_required", 1),
        ("timestamp_required", None),
        ("original", ArtifactFingerprint("a" * 64, True)),
        ("final", ArtifactFingerprint("a" * 64, MAX_PDF_BYTES + 1)),
        ("final", ArtifactFingerprint("a" * 64, 0)),
        ("original", None),
        ("scope", None),
    ],
)
def test_invalid_trusted_record(passing, field, value):
    passing["record"] = replace(passing["record"], **{field: value})
    with pytest.raises(TrustInputError):
        verify_document(**passing)


def test_same_original_and_final_is_not_a_finalization(case):
    case["record"] = replace(case["record"], final=case["record"].original)
    with pytest.raises(TrustInputError):
        verify_document(**case)


@pytest.mark.parametrize("index", range(7))
def test_manifest_scope_substitution_even_with_matching_digest(passing, index):
    payload = json.loads(passing["manifest_bytes"])
    payload[index] = "foreign"
    passing["manifest_bytes"] = encode(payload)
    passing["record"] = replace(
        passing["record"], manifest_sha256=sha256(passing["manifest_bytes"]).hexdigest()
    )
    report = verify_document(**passing)
    assert report.manifest_binding is Check.FAIL
    assert report.outcome is Outcome.FAILED
    passing["verify_evidence"].assert_not_called()


@pytest.mark.parametrize(
    "mutation",
    [
        "empty",
        "duplicate_role",
        "duplicate_participant",
        "duplicate_evidence",
        "null_uuid",
        "uppercase_uuid",
        "unknown_field",
        "bad_digest",
        "bad_role",
        "too_many",
    ],
)
def test_invalid_manifest_roles(passing, mutation):
    payload = json.loads(passing["manifest_bytes"])
    roles = payload[7]
    if mutation == "empty":
        roles.clear()
    elif mutation == "duplicate_role":
        roles[1][1] = roles[0][1]
    elif mutation == "duplicate_participant":
        roles[1][0] = roles[0][0]
    elif mutation == "duplicate_evidence":
        roles[1][2] = roles[0][2]
    elif mutation == "null_uuid":
        roles[0][0] = str(UUID(int=0))
    elif mutation == "uppercase_uuid":
        roles[0][0] = "AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA"
    elif mutation == "unknown_field":
        roles[0].append("extra")
    elif mutation == "bad_digest":
        roles[0][3] = "x" * 64
    elif mutation == "bad_role":
        roles[0][1] = "invalid role"
    elif mutation == "too_many":
        roles.extend([roles[0]] * 31)
    passing["manifest_bytes"] = encode(payload)
    passing["record"] = replace(
        passing["record"], manifest_sha256=sha256(passing["manifest_bytes"]).hexdigest()
    )
    assert verify_document(**passing).manifest_binding is Check.FAIL


@pytest.mark.parametrize(
    "content",
    [b"", b"null", b'{"x":1}', b"\xff", b"[" * 1200 + b"]" * 1200, b"x" * (MAX_MANIFEST_BYTES + 1)],
)
def test_malformed_manifest_even_if_digest_matches(passing, content):
    passing["manifest_bytes"] = content
    passing["record"] = replace(passing["record"], manifest_sha256=sha256(content).hexdigest())
    assert verify_document(**passing).manifest_binding is Check.FAIL


def test_noncanonical_manifest_is_not_accepted(passing):
    content = passing["manifest_bytes"] + b"\n"
    passing["manifest_bytes"] = content
    passing["record"] = replace(passing["record"], manifest_sha256=sha256(content).hexdigest())
    assert verify_document(**passing).manifest_binding is Check.FAIL


def test_missing_manifest(case):
    case["manifest_bytes"] = None
    report = verify_document(**case)
    assert report.manifest_binding is Check.UNAVAILABLE
    assert report.outcome is Outcome.INCOMPLETE


@pytest.mark.parametrize(
    "field",
    ["correspondence", "cryptographic_signature", "certificate_chain", "revocation", "timestamp"],
)
@pytest.mark.parametrize("verdict", [Check.FAIL, Check.UNAVAILABLE, Check.NOT_CHECKED])
def test_independent_pdf_verdicts(passing, field, verdict):
    passing["verify_pdf"].return_value = replace(
        passing["verify_pdf"].return_value, **{field: verdict}
    )
    result = verify_document(**passing)
    assert getattr(result.pdf, field) is verdict
    assert result.outcome is (Outcome.FAILED if verdict is Check.FAIL else Outcome.INCOMPLETE)
    assert public_result(result) == {"status": "not_confirmed"}


@pytest.mark.parametrize("verdict", [Check.NOT_CHECKED, Check.UNAVAILABLE, Check.FAIL])
def test_optional_timestamp_policy(passing, verdict):
    passing["record"] = replace(passing["record"], timestamp_required=False)
    passing["verify_pdf"].return_value = replace(
        passing["verify_pdf"].return_value, timestamp=verdict
    )
    result = verify_document(**passing)
    assert result.outcome is (
        Outcome.FAILED if verdict is Check.FAIL else Outcome.ALL_CHECKS_PASSED
    )


@pytest.mark.parametrize("value", [None, True, "pass", {"status": "pass"}])
@pytest.mark.parametrize("callback", ["verify_evidence", "verify_pdf"])
def test_invalid_validator_result(passing, callback, value):
    passing[callback].return_value = value
    assert verify_document(**passing).outcome is Outcome.INCOMPLETE


def test_pdf_checks_reject_string_status(passing):
    passing["verify_pdf"].return_value = replace(
        passing["verify_pdf"].return_value, correspondence="pass"
    )
    assert verify_document(**passing).outcome is Outcome.INCOMPLETE


@pytest.mark.parametrize("callback", ["verify_evidence", "verify_pdf"])
def test_validator_failure_does_not_leak_exception(passing, callback):
    passing[callback].side_effect = RuntimeError("SECRET_TEST_VALUE")
    result = verify_document(**passing)
    assert result.outcome is Outcome.INCOMPLETE
    assert "SECRET_TEST_VALUE" not in repr(result)
    assert public_result(result) == {"status": "not_confirmed"}


def test_evidence_rejection_cannot_be_overridden_by_pdf(passing):
    passing["verify_evidence"].return_value = Check.FAIL
    assert verify_document(**passing).outcome is Outcome.FAILED


def test_lookup_tokens_are_opaque_and_redacted():
    tokens = [issue_lookup() for _ in range(32)]
    assert len({x.token for x in tokens}) == 32
    for x in tokens:
        assert len(x.token) == len(x.digest) == 64
        assert x.token not in repr(x)
        assert lookup_digest(x.token) == x.digest
        assert matches_lookup(x.token, x.digest)
        assert not matches_lookup(x.token, "0" * 64)
    assert public_result(None) == {"status": "not_confirmed"}


@pytest.mark.parametrize(
    "value", [None, True, "", "a" * 63, "a" * 65, "A" * 64, "g" * 64, b"a" * 64]
)
def test_malformed_token_is_refused(value):
    with pytest.raises(ValueError):
        lookup_digest(value)
    assert not matches_lookup(value, "a" * 64)
    assert not matches_lookup("a" * 64, value)


def test_manifest_tampering_without_rehash(passing):
    payload = json.loads(passing["manifest_bytes"])
    payload[7][0][3] = "e" * 64
    passing["manifest_bytes"] = encode(payload)
    assert verify_document(**passing).manifest_binding is Check.FAIL


@pytest.mark.parametrize("side", ["original", "final"])
def test_matching_digest_wrong_size(passing, side):
    ref = getattr(passing["record"], side)
    passing["record"] = replace(
        passing["record"], **{side: replace(ref, size_bytes=ref.size_bytes + 1)}
    )
    assert getattr(verify_document(**passing), f"{side}_integrity") is Check.FAIL


def test_pdf_above_limit_is_rejected_before_validator(passing):
    passing["final_pdf"] = b"x" * (MAX_PDF_BYTES + 1)
    assert verify_document(**passing).final_integrity is Check.FAIL
    passing["verify_pdf"].assert_not_called()


def test_pdf_at_limit_can_pass_integrity(case):
    header = b"%PDF-1.7\n"
    trailer = b"\n%%EOF"
    original = header + b"x" * (MAX_PDF_BYTES - len(header) - len(trailer)) + trailer
    case["original_pdf"] = original
    case["record"] = replace(case["record"], original=fingerprint(original))
    result = verify_document(**case)
    assert result.original_integrity is Check.PASS
    assert result.manifest_binding is Check.FAIL  # Original manifest must not be reinterpreted.


def test_null_scope_uuid_is_refused(case):
    scope = replace(case["expected_scope"], request_id=UUID(int=0))
    case["expected_scope"] = scope
    case["record"] = replace(case["record"], scope=scope)
    with pytest.raises(TrustInputError):
        verify_document(**case)


def test_missing_evidence_verifier_cannot_pass(passing):
    passing["verify_evidence"] = None
    assert verify_document(**passing).outcome is Outcome.INCOMPLETE


def test_missing_pdf_verifier_cannot_pass(passing):
    passing["verify_pdf"] = None
    assert verify_document(**passing).outcome is Outcome.INCOMPLETE
