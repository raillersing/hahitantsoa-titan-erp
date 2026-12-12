"""Qualification of the shared PDF budget; synthetic envelopes, not signed PDFs."""

import json
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from sys import maxsize
from unittest.mock import Mock
from uuid import uuid4

import pytest

from apps.documents.revision_integrity import ArtifactFingerprint
from apps.signatures.final_document_readback import (
    MAX_PDF_BYTES,
    PDFArtifactRef,
    PDFReadbackScope,
    PDFReadbackSource,
    pdf_artifact_key,
    read_verified_pdf_pair,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.pdf_limits import (
    DEFAULT_MAX_PDF_BYTES,
    PDF_LIMIT_ENV,
    PDF_READ_CHUNK_BYTES,
    PDFLimitError,
    has_basic_pdf_envelope,
    resolve_pdf_limit,
)
from apps.signatures.trust.verification_report import (
    MAX_PDF_BYTES as TRUST_DEFAULT,
)
from apps.signatures.trust.verification_report import (
    Check,
    TrustInputError,
    TrustRecord,
    TrustScope,
    verify_document,
)

MIB = 1024 * 1024
ORIGINAL = b"%PDF-1.7\noriginal\n%%EOF\n"
FINAL = b"%PDF-1.7\nfinal document\n%%EOF\n"


@pytest.fixture(autouse=True)
def clean_deployment_budget(monkeypatch):
    monkeypatch.delenv(PDF_LIMIT_ENV, raising=False)


def fingerprint(content):
    return ArtifactFingerprint(sha256(content).hexdigest(), len(content))


def artifacts(final=FINAL):
    scope = TrustScope(uuid4(), uuid4(), uuid4())
    original, signed = fingerprint(ORIGINAL), fingerprint(final)
    manifest = json.dumps(
        [
            "titansign-finalization-binding-v1",
            str(scope.tenant_id),
            str(scope.request_id),
            str(scope.revision_id),
            original.sha256_hex,
            "b" * 64,
            signed.sha256_hex,
            [[str(uuid4()), "client", str(uuid4()), "c" * 64]],
        ],
        separators=(",", ":"),
    ).encode("ascii")
    record = TrustRecord(scope, original, signed, "b" * 64, sha256(manifest).hexdigest(), True)
    readback_scope = PDFReadbackScope(
        scope.tenant_id, scope.request_id, scope.revision_id, original.sha256_hex, signed.sha256_hex
    )
    refs = tuple(
        PDFArtifactRef(scope.tenant_id, scope.request_id, scope.revision_id, kind, fp)
        for kind, fp in (("original", original), ("final", signed))
    )
    objects = dict(zip(map(pdf_artifact_key, refs), (ORIGINAL, final), strict=True))
    opener = Mock(side_effect=lambda key: BytesIO(objects[key]))
    source = PDFReadbackSource(*refs, opener)
    trust_options = dict(
        expected_scope=scope,
        record=record,
        original_pdf=ORIGINAL,
        final_pdf=final,
        manifest_bytes=manifest,
    )
    return readback_scope, source, trust_options


def test_shared_default_and_units():
    assert (
        resolve_pdf_limit() == DEFAULT_MAX_PDF_BYTES == MAX_PDF_BYTES == TRUST_DEFAULT == 104857600
    )


@pytest.mark.parametrize("value", ["1", str(16 * MIB), str(100 * MIB), str(150 * MIB)])
def test_deployment_configuration(monkeypatch, value):
    monkeypatch.setenv(PDF_LIMIT_ENV, value)
    assert resolve_pdf_limit() == int(value)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "0",
        "-1",
        "+1",
        "1.5",
        "100MiB",
        " 100",
        "100 ",
        "01",
        "１２",
        "1\n",
        str(maxsize),
        "9" * 100,
    ],
)
def test_invalid_deployment_configuration_fails_closed(monkeypatch, value):
    scope, source, trust = artifacts()
    monkeypatch.setenv(PDF_LIMIT_ENV, value)
    with pytest.raises(PDFLimitError, match="signature_pdf_limit_invalid"):
        resolve_pdf_limit()
    with pytest.raises(SignatureLifecycleError, match="signature_pdf_limit_invalid"):
        read_verified_pdf_pair(scope, source)
    with pytest.raises(TrustInputError, match="signature_pdf_limit_invalid"):
        verify_document(**trust)
    source.open_immutable.assert_not_called()


@pytest.mark.parametrize("value", [0, -1, True, False, 1.2, "100", maxsize, [], {}])
def test_invalid_tenant_config_fails_closed(value):
    scope, source, trust = artifacts()
    with pytest.raises(PDFLimitError):
        resolve_pdf_limit(tenant_max_pdf_bytes=value)
    with pytest.raises(SignatureLifecycleError, match="signature_pdf_limit_invalid"):
        read_verified_pdf_pair(scope, replace(source, tenant_max_pdf_bytes=value))
    with pytest.raises(TrustInputError, match="signature_pdf_limit_invalid"):
        verify_document(**trust, tenant_max_pdf_bytes=value)
    source.open_immutable.assert_not_called()


def test_tenant_can_restrict_but_not_exceed_deployment(monkeypatch):
    monkeypatch.setenv(PDF_LIMIT_ENV, str(120 * MIB))
    assert resolve_pdf_limit(tenant_max_pdf_bytes=200 * MIB) == 120 * MIB
    assert resolve_pdf_limit(tenant_max_pdf_bytes=80 * MIB) == 80 * MIB
    assert resolve_pdf_limit(tenant_max_pdf_bytes=None) == 120 * MIB


@pytest.mark.parametrize("tenant", [False, True])
def test_both_readback_and_trust_accept_exact_cap_and_refuse_one_extra_byte(monkeypatch, tenant):
    scope, source, trust = artifacts()
    cap = len(FINAL)
    if tenant:
        source = replace(source, tenant_max_pdf_bytes=cap)
        trust["tenant_max_pdf_bytes"] = cap
    else:
        monkeypatch.setenv(PDF_LIMIT_ENV, str(cap))
    assert read_verified_pdf_pair(scope, source) == (ORIGINAL, FINAL)
    assert verify_document(**trust).final_integrity is Check.PASS
    source.open_immutable.reset_mock()
    if tenant:
        source = replace(source, tenant_max_pdf_bytes=cap - 1)
        trust["tenant_max_pdf_bytes"] = cap - 1
    else:
        monkeypatch.setenv(PDF_LIMIT_ENV, str(cap - 1))
    with pytest.raises(SignatureLifecycleError):
        read_verified_pdf_pair(scope, source)
    with pytest.raises(TrustInputError):
        verify_document(**trust)
    source.open_immutable.assert_not_called()


def test_tenant_does_not_override_deployment_bound(monkeypatch):
    scope, source, trust = artifacts()
    monkeypatch.setenv(PDF_LIMIT_ENV, str(len(FINAL) - 1))
    source = replace(source, tenant_max_pdf_bytes=DEFAULT_MAX_PDF_BYTES)
    with pytest.raises(SignatureLifecycleError):
        read_verified_pdf_pair(scope, source)
    with pytest.raises(TrustInputError):
        verify_document(**trust, tenant_max_pdf_bytes=DEFAULT_MAX_PDF_BYTES)
    source.open_immutable.assert_not_called()


def test_17_mib_no_longer_rejected_and_sha256_matches():
    content = b"%PDF-1.7\n" + b"x" * (17 * MIB) + b"\n%%EOF\n"
    scope, source, trust = artifacts(content)
    original, final = read_verified_pdf_pair(scope, source)
    assert original == ORIGINAL and final == content
    assert verify_document(**trust).final_integrity is Check.PASS


def test_exact_100_mib_readback_from_real_file(tmp_path):
    path = tmp_path / "synthetic.pdf"
    header, trailer = b"%PDF-1.7\n", b"\n%%EOF\n"
    digest = sha256()
    remaining = DEFAULT_MAX_PDF_BYTES - len(header) - len(trailer)
    with path.open("wb") as file:
        file.write(header)
        digest.update(header)
        while remaining:
            block = b"x" * min(PDF_READ_CHUNK_BYTES, remaining)
            file.write(block)
            digest.update(block)
            remaining -= len(block)
        file.write(trailer)
        digest.update(trailer)
    assert path.stat().st_size == DEFAULT_MAX_PDF_BYTES
    scope, source, _ = artifacts()
    ref = replace(
        source.final, fingerprint=ArtifactFingerprint(digest.hexdigest(), path.stat().st_size)
    )
    final_key = pdf_artifact_key(ref)
    original_key = pdf_artifact_key(source.original)
    read_sizes = []

    class TrackedFile:
        def __enter__(self):
            self.file = path.open("rb")
            return self

        def __exit__(self, *args):
            self.file.close()

        def read(self, size):
            read_sizes.append(size)
            return self.file.read(size)

    def open_immutable(key):
        if key == final_key:
            return TrackedFile()
        assert key == original_key
        return BytesIO(ORIGINAL)

    source = replace(source, final=ref, open_immutable=open_immutable)
    scope = replace(scope, final_sha256=ref.fingerprint.sha256_hex)
    original, final = read_verified_pdf_pair(scope, source)
    assert original == ORIGINAL
    assert len(final) == DEFAULT_MAX_PDF_BYTES
    assert sha256(final).hexdigest() == digest.hexdigest()
    assert max(read_sizes) <= PDF_READ_CHUNK_BYTES
    assert read_sizes[-1] == 1  # bounded overflow probe after declared EOF


def test_budget_snapshot_not_reread_mid_operation(monkeypatch):
    scope, source, _ = artifacts()
    original_opener = source.open_immutable

    def change_config(key):
        monkeypatch.setenv(PDF_LIMIT_ENV, "1")
        return original_opener(key)

    assert read_verified_pdf_pair(scope, replace(source, open_immutable=change_config)) == (
        ORIGINAL,
        FINAL,
    )
    with pytest.raises(SignatureLifecycleError):
        read_verified_pdf_pair(scope, source)


@pytest.mark.parametrize(
    "tail", [b"", b"\n", b"\x00\t\r\n\f ", b" " * (2 * PDF_READ_CHUNK_BYTES + 1)]
)
def test_bounded_envelope_matches_previous_whitespace_rules(tail):
    assert has_basic_pdf_envelope(b"%PDF-2.0\n%%EOF" + tail)
    assert not has_basic_pdf_envelope(b"%PDF-2.0\n%%EOX" + tail)


def test_eof_marker_crosses_chunk_boundary():
    assert has_basic_pdf_envelope(b"%PDF-1.7\n%%EOF" + b" " * (PDF_READ_CHUNK_BYTES - 2))


@pytest.mark.parametrize(
    "content", [b"", b"%PDF-1.8\n%%EOF", b"%PDF-1.7\n", b"%PDF-1.7\n%%EOFx", bytearray(FINAL)]
)
def test_invalid_envelopes(content):
    assert not has_basic_pdf_envelope(content)


def test_deployment_can_raise_default_for_metadata_without_allocating(monkeypatch):
    scope, source, trust = artifacts()
    large = ArtifactFingerprint(source.final.fingerprint.sha256_hex, 125 * MIB)
    ref = replace(source.final, fingerprint=large)
    trust["record"] = replace(trust["record"], final=large)
    trust["final_pdf"] = None
    with pytest.raises(SignatureLifecycleError):
        pdf_artifact_key(ref)
    with pytest.raises(TrustInputError):
        verify_document(**trust)
    monkeypatch.setenv(PDF_LIMIT_ENV, str(150 * MIB))
    assert pdf_artifact_key(ref) == pdf_artifact_key(source.final)
    assert verify_document(**trust).final_integrity is Check.UNAVAILABLE
    with pytest.raises(SignatureLifecycleError):
        pdf_artifact_key(ref, tenant_max_pdf_bytes=100 * MIB)
    with pytest.raises(TrustInputError):
        verify_document(**trust, tenant_max_pdf_bytes=100 * MIB)
